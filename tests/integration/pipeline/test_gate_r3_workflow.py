"""Gate R3: the PART XIV pipeline workflow on the compose Temporal and PostgreSQL.

Controlled mock phase steps (:class:`~plm_platform.pipeline.mock.MockPhaseSteps`) run in
an in-process worker; everything else is real: the Temporal server, the workflow, the
platform activities, the exception queue and the ``ops`` tables. Since R5 the paid mock
steps decide their writes through a real ``ExternalWriteGuard``, standing in for the
phase's guard. These tests prove the runtime (durability, persistence, holds), not the
phases: a mock step is never evidence that a phase works (AGENTS.md).
"""

from __future__ import annotations

import asyncio
import itertools
import uuid
from collections.abc import Awaitable
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from plm_platform.exceptions import ExceptionQueue
from plm_platform.pipeline.activities import PlatformOperations
from plm_platform.pipeline.mock import MockPhaseSteps, ScriptedStep, default_scripts
from plm_platform.pipeline.states import PipelineState, Step
from plm_platform.pipeline.store import PipelineStore
from plm_platform.pipeline.types import (
    ExternalResolutionSignal,
    PipelineOutcome,
    ResumeSignal,
)
from plm_platform.pipeline.workflow import PipelineWorkflow
from plm_platform.temporal import (
    CreativeRejection,
    NonRetryableError,
    PlatformFault,
    PolicyRejection,
    ValidationFailure,
    idempotency_key,
)
from sqlalchemy.orm import Session, sessionmaker
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.exceptions import WorkflowAlreadyStartedError

from tests.integration.pipeline.support import (
    OPTIONS,
    guarded_steps,
    new_run,
    running,
    signal_and_wait,
    start_run,
    transitions,
    wait_until,
    worker_for,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

RESULT_TIMEOUT = 120.0
HAPPY_PATH = [
    "IDEA", "RESEARCHED", "POLICY_CHECKED", "GENERATING", "GENERATED", "QA", "PASSED",
    "ASSEMBLING", "PACKAGED", "UPLOADING", "UPLOADING", "PROCESSING", "PUBLISHED",
    "ANALYZING", "LEARNING", "LEARNING", "LEARNING", "LEARNING",
]
SIDE_EFFECT_STEPS = (Step.RESEARCH, Step.POLICY_CHECK, Step.GENERATE, Step.QA, Step.ASSEMBLE,
                     Step.UPLOAD, Step.SUBMIT_DISTRIBUTION, Step.AWAIT_PROCESSING,
                     Step.EVALUATE_OUTCOME, Step.DISPATCH_REWARD, Step.LEARN)
MATURES_AFTER = timedelta(seconds=3)


def _scripts(**overrides: ScriptedStep) -> dict[Step, ScriptedStep]:
    """The happy path with a 24h horizon published 24h minus 3s ago, so the durable
    timer has ~3s left to wait when the run reaches ANALYZING."""
    scripts = default_scripts(outcome_horizon="24h",
                              published_offset=-(timedelta(hours=24) - MATURES_AFTER))
    scripts.update({Step(name): script for name, script in overrides.items()})
    return scripts


def _assert_contiguous(factory: sessionmaker[Session], workflow_id: str) -> None:
    rows = transitions(factory, workflow_id)
    assert [t.sequence for t in rows] == list(range(1, len(rows) + 1))
    for previous, current in itertools.pairwise(rows):
        assert current.from_state == previous.to_state


async def test_happy_path_reaches_learning_and_persists_every_transition(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: one run walks IDEA -> ... -> LEARNING on Temporal; every transition is in
    ``ops`` in order with its step, attempt, timestamps, provider ids, and the paid steps'
    costs as Money with a basis as the phase reported them; the outcome step reads one
    committed, free write per paid step (each decided by the guard); LEARNING starts only
    after the declared
    outcome horizon elapsed after publication (durable timer); a second run for the same
    directive is refused at start."""
    steps = guarded_steps(_scripts())
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        outcome: PipelineOutcome = await asyncio.wait_for(handle.result(), RESULT_TIMEOUT)
        # One run per directive: its keys, effects and history belong to that run.
        with pytest.raises(WorkflowAlreadyStartedError):
            await start_run(client, directive_id, workflow_id)

    assert outcome.completed and outcome.final_state == "LEARNING"
    rows = transitions(factory, workflow_id)
    assert [t.to_state.value for t in rows] == HAPPY_PATH
    _assert_contiguous(factory, workflow_id)
    assert rows[-1].final and rows[-1].step == Step.LEARN.value

    by_step = {t.step: t for t in rows if t.step is not None and t.attempt > 0}
    for step in SIDE_EFFECT_STEPS:
        recorded = by_step[step.value]
        assert recorded.provider_ids, f"{step.value} recorded no provider ids"
        assert recorded.idempotency_key == idempotency_key(workflow_id, step.value)
        assert recorded.attempt == 1 and recorded.retry_count == 0
        assert recorded.started_at is not None and recorded.occurred_at is not None
        assert recorded.started_at <= recorded.occurred_at

    generated = by_step[Step.GENERATE.value]
    assert generated.to_state is PipelineState.GENERATED
    assert generated.inputs == {"policy_check": {"validated": True, "package_ids": ["pkg-mock"]}}
    assert generated.cost is not None
    assert (Decimal(generated.cost.amount), generated.cost.currency) == (Decimal("2.5"), "USD")
    assert generated.cost_basis == "provider_reported"
    uploaded = by_step[Step.UPLOAD.value]
    assert uploaded.cost is None  # the mock reported no upload cost
    submitted = by_step[Step.SUBMIT_DISTRIBUTION.value]
    assert submitted.cost is not None and submitted.cost_basis == "provider_reported"
    for unpaid in (Step.RESEARCH, Step.QA, Step.EVALUATE_OUTCOME):
        assert by_step[unpaid.value].cost is None  # nothing reported: no invented zero

    costs = by_step[Step.EVALUATE_OUTCOME.value].inputs["costs"]
    assert sorted(c["capability"] for c in costs) == [
        "distribution.submit", "music.generate", "youtube.upload"]
    assert {(c["status"], c["basis"]) for c in costs} == {("committed", "free_external_write")}
    assert {Decimal(c["actual"]["amount"]) for c in costs} == {Decimal(0)}

    analyzing = next(t for t in rows if t.to_state is PipelineState.ANALYZING)
    learning = next(t for t in rows if t.to_state is PipelineState.LEARNING)
    matures_at = datetime.fromisoformat(analyzing.outputs["matures_at"])
    published_at = datetime.fromisoformat(analyzing.outputs["published_at"])
    assert matures_at - published_at == timedelta(hours=24)
    assert learning.occurred_at is not None and learning.occurred_at >= matures_at
    assert analyzing.occurred_at is not None and analyzing.occurred_at < matures_at

    with factory() as session:
        run = PipelineStore().run(session, workflow_id)
    assert run is not None and run.state is PipelineState.LEARNING
    assert run.completed_at is not None and run.last_sequence == len(HAPPY_PATH)


async def test_worker_killed_mid_paid_activity_never_repeats_it(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: the worker running a paid activity is shut down after the activity's
    effect but before it returned; the run stays RUNNING on the server; a new worker
    picks it up and retries the activity with the same idempotency key; the effect
    already recorded under that key is answered, not applied again, so the effect
    happened once and the run completes."""
    steps = guarded_steps(_scripts(
        generate=ScriptedStep(**{**default_scripts()[Step.GENERATE].__dict__,
                                 "block_after_effect_on_first_attempt": True})))
    directive_id, workflow_id = new_run()
    first = worker_for(client, steps, platform, identity=f"gate-a-{uuid.uuid4().hex[:6]}")
    async with running(first):
        handle = await start_run(client, directive_id, workflow_id)
        await asyncio.wait_for(steps.blocked.wait(), 60)
        generate_key = idempotency_key(workflow_id, Step.GENERATE.value)
        assert steps.effect_counts[generate_key] == 1
    # The first worker is gone mid-activity: the run is still open on the server and its
    # durable state says GENERATING (no worker is polling, so the store answers, not a query).
    description = await handle.describe()
    assert description.status == WorkflowExecutionStatus.RUNNING
    assert transitions(factory, workflow_id)[-1].to_state is PipelineState.GENERATING

    second = worker_for(client, steps, platform, identity=f"gate-b-{uuid.uuid4().hex[:6]}")
    async with running(second):
        outcome: PipelineOutcome = await asyncio.wait_for(handle.result(), RESULT_TIMEOUT)

    assert outcome.completed
    assert len(steps.calls_for(Step.GENERATE)) >= 2, "the killed attempt was never retried"
    assert steps.effect_counts[generate_key] == 1
    assert [t.to_state.value for t in transitions(factory, workflow_id)] == HAPPY_PATH
    _assert_contiguous(factory, workflow_id)


QUARANTINE = ScriptedStep(outputs={"disposition": "QUARANTINED", "holds": [
    {"reason_code": "UNKNOWN_COMMERCIAL_LICENSE", "details": {"candidate_id": "cand-mock-1"}}]},
    provider_ids={"gate_decision_id": "gate-q"})
HARD_STOP = ScriptedStep(outputs={"disposition": "QUARANTINED", "holds": [
    {"reason_code": "COPYRIGHT_DISPUTE", "details": {"dispute_id": "D-1"}}]},
    provider_ids={"gate_decision_id": "gate-h"})


async def test_reviewable_quarantine_resumes_only_for_an_authorized_reviewer_with_evidence(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: a QA quarantine raises its hold and the run is HELD from QA; a resume by an
    actor without the reviewer role, then by the reviewer without the required evidence,
    is refused, recorded (case events and HELD->HELD transitions with the refusal code)
    and leaves the run HELD; the authorized reviewer with every evidence item resumes it
    and the run completes."""
    steps = MockPhaseSteps(_scripts(qa=QUARANTINE))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        held = await wait_until(handle, lambda s: s.state == "HELD", "the quarantine")
        assert held.held_from == "QA"
        (case_id,) = held.open_case_ids

        refused = await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.resume, ResumeSignal(actor="mallory", role="rights_reviewer")))
        assert refused.state == "HELD" and refused.last_error_code == "reviewer_not_authorized"
        refused = await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.resume, ResumeSignal(actor="rita", role="rights_reviewer")))
        assert refused.state == "HELD" and refused.last_error_code == "evidence_missing"

        with factory() as session:
            case = ExceptionQueue().require(session, case_id)
        evidence = {name: f"ref-{name}" for name in case.required_evidence}
        await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.resume,
            ResumeSignal(actor="rita", role="rights_reviewer", evidence=evidence)))
        outcome: PipelineOutcome = await asyncio.wait_for(handle.result(), RESULT_TIMEOUT)

    assert outcome.completed
    with factory() as session:
        queue = ExceptionQueue()
        events = queue.history(session, case_id)
        final_case = queue.require(session, case_id)
    assert [(e.event_type.value, e.decision_code) for e in events] == [
        ("RAISED", None),
        ("RESUME_REFUSED", "reviewer_not_authorized"),
        ("RESUME_REFUSED", "evidence_missing"),
        ("RESUME_AUTHORIZED", "reviewer_authorized"),
        ("RESOLVED", "reviewer_authorized"),
    ]
    assert final_case.status.value == "RESOLVED"
    rows = transitions(factory, workflow_id)
    held_rows = [t for t in rows if t.to_state is PipelineState.HELD]
    assert [t.error_code for t in held_rows] == [
        "qa_quarantined", "reviewer_not_authorized", "evidence_missing"]
    assert [t.to_state.value for t in rows[5:10]] == ["QA", "HELD", "HELD", "HELD", "QA"]
    assert rows[10].to_state is PipelineState.PASSED


async def test_hard_stop_refuses_a_generic_approve_and_proceeds_only_on_external_evidence(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: a COPYRIGHT_DISPUTE hard stop refuses a resume from an admin (generic
    approve) and even from the case's own reviewer role with full evidence
    (hard_stop_not_overridable), and refuses an external resolution from an actor without
    the role; it proceeds only when the rights counsel records the external process's
    CLEARED outcome with its evidence."""
    steps = MockPhaseSteps(_scripts(qa=HARD_STOP))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        held = await wait_until(handle, lambda s: s.state == "HELD", "the hard stop")
        (case_id,) = held.open_case_ids
        with factory() as session:
            case = ExceptionQueue().require(session, case_id)
        assert case.hold_class.value == "HARD_STOP"
        evidence = {name: f"ref-{name}" for name in case.required_evidence}

        for actor, role in (("admin", "admin"), ("counsel", "rights_counsel")):
            def send_resume(a: str = actor, r: str = role) -> Awaitable[None]:
                return handle.signal(
                    PipelineWorkflow.resume, ResumeSignal(actor=a, role=r, evidence=evidence))

            refused = await signal_and_wait(handle, send_resume)
            assert refused.state == "HELD"
            assert refused.last_error_code == "hard_stop_not_overridable"
        refused = await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.external_resolution,
            ExternalResolutionSignal(actor="admin", role="admin", evidence=evidence)))
        assert refused.state == "HELD" and refused.last_error_code == "reviewer_role_mismatch"

        await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.external_resolution,
            ExternalResolutionSignal(actor="counsel", role="rights_counsel", evidence=evidence,
                                     outcome="CLEARED", notes="dispute D-1 withdrawn")))
        outcome: PipelineOutcome = await asyncio.wait_for(handle.result(), RESULT_TIMEOUT)

    assert outcome.completed
    with factory() as session:
        queue = ExceptionQueue()
        events = [(e.event_type.value, e.decision_code) for e in queue.history(session, case_id)]
        final_case = queue.require(session, case_id)
    assert events[:5] == [
        ("RAISED", None),
        ("RESUME_REFUSED", "hard_stop_not_overridable"),
        ("RESUME_REFUSED", "hard_stop_not_overridable"),
        ("EXTERNAL_RESOLUTION_REFUSED", "reviewer_role_mismatch"),
        ("EXTERNAL_RESOLUTION_RECORDED", "external_resolution_recorded"),
    ]
    assert final_case.resolution is not None
    assert final_case.resolution.value == "CLEARED_BY_EXTERNAL_PROCESS"
    assert all(e[0] != "RESOLVED" for e in events)  # never closed by an approve


async def test_a_step_that_exhausts_its_retries_holds_and_resumes_after_the_fix(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: a step whose retryable failure outlasts every retry (a phase bug) holds the
    run as STEP_RETRIES_EXHAUSTED instead of failing it; a production owner cannot clear
    it; the platform owner citing the fix resumes it, and the step is retried under the
    same idempotency key and the run completes. Before this, run 1d4447ac was lost."""
    steps = MockPhaseSteps(_scripts(generate=ScriptedStep(
        outputs={"candidate_ids": ["cand-mock-1"]},
        transient_failures=OPTIONS.step_maximum_attempts)))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        held = await wait_until(handle, lambda s: s.state == "HELD", "the retries hold")
        assert held.held_from == "GENERATING"
        assert held.last_error_code == "STEP_RETRIES_EXHAUSTED"
        (case_id,) = held.open_case_ids
        with factory() as session:
            case = ExceptionQueue().require(session, case_id)
        assert case.reason_code == "STEP_RETRIES_EXHAUSTED"
        assert case.reviewer_role == "platform_owner"

        refused = await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.resume, ResumeSignal(actor="pia", role="production_owner",
                                                  evidence={"platform_fix_ref": "abc123"})))
        assert refused.state == "HELD"
        await signal_and_wait(handle, lambda: handle.signal(
            PipelineWorkflow.resume, ResumeSignal(actor="otto", role="platform_owner",
                                                  evidence={"platform_fix_ref": "abc123"})))
        outcome: PipelineOutcome = await asyncio.wait_for(handle.result(), RESULT_TIMEOUT)

    assert outcome.completed
    key = idempotency_key(workflow_id, Step.GENERATE.value)
    assert steps.calls_for(Step.GENERATE) == [key] * (OPTIONS.step_maximum_attempts + 1)
    _assert_contiguous(factory, workflow_id)


@pytest.mark.parametrize("fault", [
    PlatformFault("P4 plan p-1 failed its candidate target"),
    ValidationFailure("generate outputs: 'candidate_ids' is not a list"),
], ids=["platform_fault", "validation_failure"])
async def test_a_platform_fault_holds_the_run_instead_of_ending_it(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
    fault: NonRetryableError,
) -> None:
    """Proves: a permanent failure that is the platform's (P4 failed a plan without a
    policy refusal, or a phase answer another phase refuses) holds the run as
    STEP_PLATFORM_FAULT for the platform owner instead of ending it; the resume retries
    the step under the same key, and while the fault persists the run holds again
    rather than failing."""
    steps = MockPhaseSteps(_scripts(generate=ScriptedStep(raises=fault)))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        held = await wait_until(handle, lambda s: s.state == "HELD", "the fault hold")
        assert held.held_from == "GENERATING"
        assert held.last_error_code == "STEP_PLATFORM_FAULT"
        (case_id,) = held.open_case_ids
        with factory() as session:
            case = ExceptionQueue().require(session, case_id)
        assert (case.reason_code, case.reviewer_role) == ("STEP_PLATFORM_FAULT",
                                                          "platform_owner")
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="otto", role="platform_owner", evidence={"platform_fix_ref": "abc123"}))
        again = await wait_until(handle, lambda s: s.state == "HELD" and bool(
            s.open_case_ids) and case_id not in s.open_case_ids, "the second fault hold")
        assert again.last_error_code == "STEP_PLATFORM_FAULT"
        await handle.terminate(reason="R6 test: the fault persists")

    key = idempotency_key(workflow_id, Step.GENERATE.value)
    assert steps.calls_for(Step.GENERATE) == [key, key]


@pytest.mark.parametrize("decision", [
    CreativeRejection("P4 refused the plan: protected artist reference"),
    PolicyRejection("P2 did not queue the directive"),
], ids=["creative", "policy"])
async def test_a_decided_rejection_still_ends_the_run(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
    decision: NonRetryableError,
) -> None:
    """Proves: a creative or policy rejection decides the content, so it ends the run
    (FAILED, recorded) and is never held for the platform owner."""
    steps = MockPhaseSteps(_scripts(generate=ScriptedStep(raises=decision)))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        outcome = await asyncio.wait_for(handle.result(), 60)

    assert (outcome.final_state, outcome.completed) == ("FAILED", False)
    assert outcome.error_code == type(decision).__name__
    assert steps.calls_for(Step.GENERATE) == [idempotency_key(workflow_id,
                                                              Step.GENERATE.value)]


async def test_the_approval_hold_rewinds_to_assemble_and_re_renders(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: a cleared approval hold whose resume asks ``rewind_to="assemble"``
    assembles again under new keys (so P6 re-renders a package whose presentation
    changed) and holds for approval again; the approval then uploads under its own key."""
    import dataclasses

    from plm_platform.pipeline.client import start_pipeline

    from tests.integration.pipeline.support import QUEUE

    steps = MockPhaseSteps(_scripts())
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_pipeline(
            client, directive_id=directive_id, brand_id="gate_brand", task_queue=QUEUE,
            options=dataclasses.replace(OPTIONS, require_publish_approval=True))
        first = await wait_until(handle, lambda s: s.state == "HELD", "the approval hold")
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="pia", role="production_owner",
            evidence={"publish_approval_ref": "Studio: render again"}, rewind_to="assemble"))
        await wait_until(handle, lambda s: s.state == "HELD" and bool(s.open_case_ids)
                         and s.open_case_ids != first.open_case_ids,
                         "the approval hold after the rewind")
        assert steps.calls_for(Step.UPLOAD) == []
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="pia", role="production_owner",
            evidence={"publish_approval_ref": "dashboard studio approval"}))
        await wait_until(handle, lambda s: s.state in ("ANALYZING", "LEARNING"),
                         "the publish after the rewind")
        await handle.terminate(reason="R6 test: rewind proven")

    assert steps.calls_for(Step.ASSEMBLE) == [
        idempotency_key(workflow_id, "assemble"), idempotency_key(workflow_id, "assemble.rr1")]
    assert len(steps.calls_for(Step.UPLOAD)) == 1


async def test_a_rewind_on_an_upload_fault_hold_is_ignored(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves (review 2026-11-26): a fault hold of the upload step never rewinds, since
    the failed upload may already have made a public video and assembling again would
    upload a second one; the resume retries the upload under the same key."""
    steps = MockPhaseSteps(_scripts(upload=ScriptedStep(
        outputs=default_scripts()[Step.UPLOAD].outputs,
        provider_ids=default_scripts()[Step.UPLOAD].provider_ids,
        cost=default_scripts()[Step.UPLOAD].cost,
        raises_first=ValidationFailure("P7 refused the package"), raises_for_first_keys=1)))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        held = await wait_until(handle, lambda s: s.state == "HELD", "the upload hold")
        assert held.held_from == "UPLOADING"
        (case_id,) = held.open_case_ids
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="otto", role="platform_owner", evidence={"platform_fix_ref": "abc123"},
            rewind_to="assemble"))
        await wait_until(handle, lambda s: s.state in ("ANALYZING", "LEARNING") or (
            s.state == "HELD" and bool(s.open_case_ids) and case_id not in s.open_case_ids),
            "the upload retry")
        await handle.terminate(reason="R6 test: upload-fault rewind ignored")

    key = idempotency_key(workflow_id, Step.UPLOAD.value)
    assert steps.calls_for(Step.UPLOAD) == [key, key]
    assert steps.calls_for(Step.ASSEMBLE) == [idempotency_key(workflow_id, "assemble")]


async def test_a_rewind_on_any_other_hold_is_ignored(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: ``rewind_to`` only rewinds the approval hold; on another step's hold the
    resume retries that step under the same key, as any resume does (the fault
    persists, so the run holds there again and never reaches assembly)."""
    steps = MockPhaseSteps(_scripts(generate=ScriptedStep(
        outputs=default_scripts()[Step.GENERATE].outputs,
        provider_ids=default_scripts()[Step.GENERATE].provider_ids,
        cost=default_scripts()[Step.GENERATE].cost,
        raises_first=ValidationFailure("bad outputs"), raises_for_first_keys=1)))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_run(client, directive_id, workflow_id)
        held = await wait_until(handle, lambda s: s.state == "HELD", "the generate hold")
        (case_id,) = held.open_case_ids
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="otto", role="platform_owner", evidence={"platform_fix_ref": "abc123"},
            rewind_to="assemble"))
        await wait_until(handle, lambda s: s.state == "HELD" and bool(
            s.open_case_ids) and case_id not in s.open_case_ids, "the second generate hold")
        await handle.terminate(reason="R6 test: rewind ignored")

    key = idempotency_key(workflow_id, Step.GENERATE.value)
    assert steps.calls_for(Step.GENERATE) == [key, key]
    assert steps.calls_for(Step.ASSEMBLE) == []


async def test_the_upload_waits_for_the_owner_approval_of_the_package(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves (hold-classes-v12, owner decision 2026-11-05): with the default options a
    packaged run holds as PUBLISH_APPROVAL_AWAITED before any upload call; a resume
    without the approval evidence is refused; the production owner's approval uploads
    once and the run goes on to publish."""
    import dataclasses

    from plm_platform.pipeline.client import start_pipeline
    from plm_platform.pipeline.workflow import PUBLISH_APPROVAL_HOLD_REASON

    from tests.integration.pipeline.support import QUEUE

    steps = MockPhaseSteps(_scripts())
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_pipeline(
            client, directive_id=directive_id, brand_id="gate_brand", task_queue=QUEUE,
            options=dataclasses.replace(OPTIONS, require_publish_approval=True))
        held = await wait_until(handle, lambda s: s.state == "HELD", "the approval hold")
        assert held.held_from == "PACKAGED"
        assert steps.calls_for(Step.UPLOAD) == []
        with factory() as session:
            case = ExceptionQueue().require(session, held.open_case_ids[0])
        assert case.reason_code == PUBLISH_APPROVAL_HOLD_REASON
        assert case.reviewer_role == "production_owner"

        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="pia", role="production_owner", evidence={}))
        await asyncio.sleep(2)
        assert (await handle.query(PipelineWorkflow.status)).state == "HELD"
        assert steps.calls_for(Step.UPLOAD) == []

        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="pia", role="production_owner",
            evidence={"publish_approval_ref": "dashboard studio approval"}))
        await wait_until(handle, lambda s: s.state in ("ANALYZING", "LEARNING"),
                         "the publish after the approval")
        await handle.terminate(reason="R6 test: approval proven")

    assert steps.calls_for(Step.UPLOAD) == [idempotency_key(workflow_id, "upload")]


async def test_a_song_taken_out_at_approval_is_replaced_before_the_new_package(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves (Studio "Replace song"): a resume of the approval hold with
    ``rewind_to="assemble"`` and ``exclude_candidates`` asks P3 for one new song per song
    taken out (its own extend/generate/QA keys), assembles again without the removed song
    and with the new one, and holds for approval again before any upload."""
    import dataclasses

    from plm_platform.pipeline.client import start_pipeline
    from plm_platform.pipeline.types import StepRequest, StepResult

    from tests.integration.pipeline.support import QUEUE

    class SwapSteps(MockPhaseSteps):
        def __init__(self, scripts: dict[Step, ScriptedStep]) -> None:
            super().__init__(scripts)
            self.assemble_inputs: list[list[str]] = []

        async def generate(self, request: StepRequest) -> StepResult:
            if "rrr1s" in request.idempotency_key:
                self.calls.append((Step.GENERATE.value, request.idempotency_key))
                return StepResult(outputs={"candidate_ids": ["cand-new"]})
            return await super().generate(request)

        async def assemble(self, request: StepRequest) -> StepResult:
            self.assemble_inputs.append(list(request.inputs["generate"]["candidate_ids"]))
            return await super().assemble(request)

    steps = SwapSteps(_scripts(
        generate=ScriptedStep(outputs={"candidate_ids": ["cand-a", "cand-b"]}),
        assemble=ScriptedStep(outputs={
            "media_package_ids": ["media-mock"],
            "packages": [{"media_package_id": "media-mock", "p3_package_id": "p3-1",
                          "candidate_ids": ["cand-a", "cand-b"]}]})))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_pipeline(
            client, directive_id=directive_id, brand_id="gate_brand", task_queue=QUEUE,
            options=dataclasses.replace(OPTIONS, require_publish_approval=True))
        await wait_until(handle, lambda s: s.state == "HELD", "the first approval hold")
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="pia", role="production_owner",
            evidence={"publish_approval_ref": "Studio: replace cand-b"},
            rewind_to="assemble", exclude_candidates=("cand-b", "not-in-package")))
        second = await wait_until(
            handle, lambda s: s.state == "HELD" and len(steps.assemble_inputs) == 2,
            "the second approval hold")
        assert second.held_from == "PACKAGED"
        await handle.terminate(reason="R6 test: song swap proven")

    assert steps.assemble_inputs == [["cand-a", "cand-b"], ["cand-a", "cand-new"]]
    assert steps.calls_for(Step.EXTEND) == [idempotency_key(workflow_id, "extend.rrr1s.0")]
    assert idempotency_key(workflow_id, "generate.rrr1s") in steps.calls_for(Step.GENERATE)
    assert steps.calls_for(Step.QA)[-1] == idempotency_key(workflow_id, "qa.rrr1s")
    assert steps.calls_for(Step.ASSEMBLE)[-1] == idempotency_key(workflow_id, "assemble.rr1")
    assert steps.calls_for(Step.UPLOAD) == []


async def test_a_song_taken_out_while_assembly_is_held_is_replaced(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves (owner 2026-11-10: go back to the songs from the thumbnail step): a resume
    of a hold of the assembly step with ``rewind_to="assemble"`` and
    ``exclude_candidates`` asks P3 for a new song (its own keys) and assembles again
    without the removed one, under the next rewind's assembly key."""
    import dataclasses

    from plm_platform.pipeline.client import start_pipeline
    from plm_platform.pipeline.types import StepRequest, StepResult

    from tests.integration.pipeline.support import QUEUE

    class HeldSteps(MockPhaseSteps):
        def __init__(self, scripts: dict[Step, ScriptedStep]) -> None:
            super().__init__(scripts)
            self.assemble_inputs: list[list[str]] = []

        async def generate(self, request: StepRequest) -> StepResult:
            if "rrr1s" in request.idempotency_key:
                self.calls.append((Step.GENERATE.value, request.idempotency_key))
                return StepResult(outputs={"candidate_ids": ["cand-new"]})
            return await super().generate(request)

        async def assemble(self, request: StepRequest) -> StepResult:
            self.assemble_inputs.append(list(request.inputs["generate"]["candidate_ids"]))
            return await super().assemble(request)

    steps = HeldSteps(_scripts(
        generate=ScriptedStep(outputs={"candidate_ids": ["cand-a", "cand-b"]}),
        assemble=ScriptedStep(outputs={
            "media_package_ids": ["media-mock"],
            "packages": [{"media_package_id": "media-mock", "p3_package_id": "pkg-mock",
                          "candidate_ids": ["cand-a", "cand-new"]}]},
            raises_first=ValidationFailure("held at assembly"), raises_for_first_keys=1)))
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_pipeline(
            client, directive_id=directive_id, brand_id="gate_brand", task_queue=QUEUE,
            options=dataclasses.replace(OPTIONS, require_publish_approval=True))
        held = await wait_until(handle, lambda s: s.state == "HELD", "the assembly hold")
        assert held.held_from == "ASSEMBLING"
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="otto", role="platform_owner", evidence={"platform_fix_ref": "studio"},
            rewind_to="assemble", exclude_candidates=("cand-b",)))
        approval = await wait_until(
            handle, lambda s: s.state == "HELD" and s.held_from == "PACKAGED",
            "the approval hold after the swap")
        assert approval.held_from == "PACKAGED"
        await handle.terminate(reason="R6 test: swap at assembly proven")

    assert steps.assemble_inputs[-1] == ["cand-a", "cand-new"]
    assert steps.calls_for(Step.EXTEND) == [idempotency_key(workflow_id, "extend.rrr1s.0")]
    assert steps.calls_for(Step.ASSEMBLE)[-1] == idempotency_key(workflow_id, "assemble.rr1")
    assert steps.calls_for(Step.UPLOAD) == []


async def test_a_rewind_that_runs_short_tops_up_under_its_own_keys(
    client: Client, factory: sessionmaker[Session], platform: PlatformOperations,
) -> None:
    """Proves: when the first assembly and a rewound assembly both run short, the
    rewind's top-up uses new extend/generate/QA keys (``rr1.1``), so P3, P4 and P5 do new
    work instead of replaying the first top-up's answers under ``r1``."""
    import dataclasses

    from plm_platform.pipeline.client import start_pipeline
    from plm_platform.pipeline.http import PlaylistSupplyShort
    from plm_platform.pipeline.types import StepRequest, StepResult

    from tests.integration.pipeline.support import QUEUE

    shortage = {"p3_package_id": "pkg-mock", "missing_seconds": 301,
                "shortest_track_seconds": 150, "track_spec_ids": ["ts-1"], "cleared_count": 2}

    class ShortSteps(MockPhaseSteps):
        async def assemble(self, request: StepRequest) -> StepResult:
            key = request.idempotency_key
            if key.endswith((":assemble", ":assemble.rr1")):
                self.calls.append((Step.ASSEMBLE.value, key))
                raise PlaylistSupplyShort([shortage], [])
            return await super().assemble(request)

    steps = ShortSteps(_scripts())
    directive_id, workflow_id = new_run()
    async with running(worker_for(client, steps, platform)):
        handle = await start_pipeline(
            client, directive_id=directive_id, brand_id="gate_brand", task_queue=QUEUE,
            options=dataclasses.replace(OPTIONS, require_publish_approval=True))
        await wait_until(handle, lambda s: s.state == "HELD", "the first approval hold")
        await handle.signal(PipelineWorkflow.resume, ResumeSignal(
            actor="pia", role="production_owner",
            evidence={"publish_approval_ref": "Studio: render again"}, rewind_to="assemble"))
        await wait_until(
            handle, lambda s: s.state == "HELD" and len(steps.calls_for(Step.EXTEND)) == 2,
            "the second approval hold")
        await handle.terminate(reason="R6 test: rewind top-up keys proven")

    def key(name: str) -> str:
        return idempotency_key(workflow_id, name)

    assert steps.calls_for(Step.EXTEND) == [key("extend.r1.0"), key("extend.rrr1.1.0")]
    assert key("generate.r1") in steps.calls_for(Step.GENERATE)
    assert key("generate.rrr1.1") in steps.calls_for(Step.GENERATE)
    assert key("qa.rrr1.1") in steps.calls_for(Step.QA)
    assert steps.calls_for(Step.ASSEMBLE) == [
        key("assemble"), key("assemble.r1"), key("assemble.rr1"), key("assemble.rr1.r1")]
    assert steps.calls_for(Step.UPLOAD) == []
