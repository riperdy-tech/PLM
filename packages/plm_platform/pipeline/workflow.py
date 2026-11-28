"""The PART XIV pipeline as one durable Temporal workflow per P2 directive (R3–R5).

Workflow id: ``business_workflow_id("pipeline", directive_id)``. The workflow walks the
P27 lifecycle through the activities in :mod:`.activities` and records every transition
in ``ops`` through the ``record_transition`` activity (sequence numbers are assigned
here, deterministically; the store makes each write idempotent).

* **Steps.** One activity per phase step, each called with
  ``idempotency_key(workflow_id, step)`` (a playlist top-up round ``n`` uses
  ``<step>.r<n>``). Retries come from the Temporal retry policy; a non-retryable failure
  ends the step. ``CapabilityUnavailable`` (the runtime cannot do the step) becomes a
  ``CAPABILITY_UNAVAILABLE`` hold. Only a decision about the content
  (``CreativeRejection``, ``PolicyRejection``) moves the run to ``FAILED`` with the error
  recorded. Retries exhausted on a retryable failure (a phase bug or outage, not a
  business outcome) hold the run as ``STEP_RETRIES_EXHAUSTED``: once the cause is fixed,
  the platform owner's resume retries the step with the same key, so work the run
  already holds (the owner's songs, a paid result) is not lost. Any other permanent
  failure is the platform's (a ``PlatformFault`` such as a P4 plan that failed without a
  policy refusal, or a ``ValidationFailure`` such as a P6 render its own QA blocked) and
  holds the same way as ``STEP_PLATFORM_FAULT``.
* **Budget (R5).** The pipeline reserves nothing. The phase's external-write guard is
  the single reservation at the write boundary (P4 generation, P7 upload, P8
  submission). A guard refusal (a ``409`` with the guard's reason) raises a reviewable
  hold: ``BUDGET_RESERVATION_REFUSED`` for a budget reason, ``EXTERNAL_WRITE_NOT_AUTHORIZED``
  for a missing authorization or a non-live policy. A resume retries the step with the
  same key, so the guard reserves again against the new headroom and a write is never
  reserved twice. The cost a step records is what the phase reports; the run's spend is
  read from the ledger entries of the writes the guards report (``write_costs``).
* **Playlist supply (R5, owner decision 2026-10-15).** A playlist is accepted anywhere in
  its declared duration range and is never published short. When P6 reports a package's
  cleared supply short of the minimum, the run tops it up inside ``ASSEMBLING``: P3
  ``extend`` adds ``ceil(missing / shortest track) + spare`` track specs, then
  ``generate``, ``qa`` and ``assemble`` run again. At most
  ``PipelineOptions.max_topup_rounds`` rounds; then (or when P3's own extension bound is
  reached) the run holds with ``PLAYLIST_SUPPLY_SHORT``, which a production owner
  resumes with evidence, allowing the same number of rounds again.
* **Holds.** A QA quarantine raises the case's holds and enters ``HELD``. The run leaves
  ``HELD`` only when every hold of the episode is cleared: ``resume(actor, role,
  evidence)`` runs ``authorize_resume`` in an activity (a refusal is recorded, the run
  stays ``HELD``); ``external_resolution(...)`` records a hard stop's external evidence.
  A case closed without clearance ends the run (``REJECTED`` from QA, else
  ``CANCELLED``).
* **Outcome.** ``ANALYZING`` waits on a durable timer until the directive's outcome
  horizon has elapsed after publication (``published_at + outcome_horizon``); a
  ``lifetime`` horizon waits for ``outcome_window_closed``. ``LEARNING`` then evaluates
  the outcome from measured facts, dispatches the reward through P9's outbox, and has P2
  update its posterior and run the next allocation cycle.

Deterministic: time is ``workflow.now()`` (every instant a step sends to a phase is the
request's ``requested_at``), there is no randomness, and only the sandbox-safe
vocabulary modules are imported (passed through). Nothing assumes wall-clock time
elapsed between two steps, so a time-skipping test server runs the same code.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Final

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, RetryState
from temporalio.workflow import ActivityCancellationType

with workflow.unsafe.imports_passed_through():
    from plm_contracts.enums import ObservationWindow
    from plm_contracts.measurement import window_end

    from ..temporal import NON_RETRYABLE_ERROR_TYPES, idempotency_key
    from .states import (
        STEP_ORIGIN_PHASE,
        PipelineState,
        PlatformActivity,
        Step,
        step_activity_name,
    )
    from .types import (
        CancelSignal,
        ExternalResolutionRequest,
        ExternalResolutionSignal,
        HoldInfo,
        HoldRequest,
        OutcomeWindowClosedSignal,
        PipelineInput,
        PipelineOutcome,
        PipelineStatus,
        ResumeRequest,
        ResumeSignal,
        ResumeVerdict,
        StepRequest,
        StepResult,
        TransitionAck,
        TransitionRecord,
        WithdrawHoldsRequest,
        WriteCost,
        WriteCostsRequest,
    )

__all__ = [
    "BUDGET_HOLD_REASON",
    "CAPABILITY_HOLD_REASON",
    "PLATFORM_FAULT_HOLD_REASON",
    "PUBLISH_APPROVAL_HOLD_REASON",
    "RETRIES_HOLD_REASON",
    "SUPPLY_HOLD_REASON",
    "WORKFLOW_NAME",
    "PipelineWorkflow",
    "topup_count",
]

WORKFLOW_NAME: Final[str] = "PipelineWorkflow"
BUDGET_HOLD_REASON: Final[str] = "BUDGET_RESERVATION_REFUSED"
CAPABILITY_HOLD_REASON: Final[str] = "CAPABILITY_UNAVAILABLE"
"""Classified HARD_STOP in the hold policy: no approval can produce the missing work."""
SUPPLY_HOLD_REASON: Final[str] = "PLAYLIST_SUPPLY_SHORT"
RETRIES_HOLD_REASON: Final[str] = "STEP_RETRIES_EXHAUSTED"
PLATFORM_FAULT_HOLD_REASON: Final[str] = "STEP_PLATFORM_FAULT"
PUBLISH_APPROVAL_HOLD_REASON: Final[str] = "PUBLISH_APPROVAL_AWAITED"
"""The owner watches the finished package and approves its upload (hold-classes-v12)."""
THUMBNAIL_ART_HOLD_REASON: Final[str] = "THUMBNAIL_ART_AWAITED"
UNCLASSIFIED_WRITE_HOLD_REASON: Final[str] = "EXTERNAL_WRITE_REFUSED"
SUPPLY_SHORT_FAILURE: Final[str] = "PlaylistSupplyShort"
EXTENSION_LIMIT_CODE: Final[str] = "package_extension_limit_exceeded"
DECIDED_FAILURES: Final[frozenset[str]] = frozenset({"CreativeRejection", "PolicyRejection"})
"""Failures that decide the content: they end the run. Any other permanent failure of a
step is the platform's and holds it."""
STEP_CANCELLED: Final[str] = "StepCancelled"
"""The workflow cancelled a running step because the run was cancelled (#12)."""
WAITING_STEPS: Final[frozenset[Step]] = frozenset({Step.AWAIT_PROCESSING, Step.DISPATCH_REWARD})
"""Steps that poll another system until it is ready (#10)."""

# Review 2026-11-26: each changed behaviour is behind its own patch, so a history
# recorded before it replays the old commands (live runs exist).
PATCH_PLATFORM_FAULTS: Final[str] = "platform-faults-hold"
"""#9: platform activities retry without an attempt limit; a business refusal of
write_costs holds the run, and one of a resume check is a recorded refusal."""
PATCH_WAITING_RETRY: Final[str] = "waiting-step-retry"
PATCH_EVALUATE_WAITS: Final[str] = "evaluate-waits-for-final-analytics"
"""#35: YouTube Analytics is final ~3 days after a window's last (Pacific) day; P7 answers
``analytics_not_final`` (StepNotReady) until then, so evaluate_outcome polls that long."""
PATCH_QA_RESOLVE: Final[str] = "qa-hold-resolves-p5"
PATCH_CANCEL_STEP: Final[str] = "cancel-running-step"
PATCH_SIGNALS_FORMING: Final[str] = "signals-while-hold-forms"
PATCH_CANCEL_WITHDRAWS: Final[str] = "cancel-withdraws-holds"
PATCH_EXCLUSIONS_IGNORED: Final[str] = "record-ignored-exclusions"
PATCH_RESET_CONTINUATION: Final[str] = "transition-reset-continuation"
"""Only its marker is kept now: every record names its Temporal run and every run numbers
on from the sequence the store assigned, without a patch decision (see ``_move``), so a
reset continues runs started before the deploy too."""
PATCH_SONG_REPLACEMENT: Final[str] = "topup-replaces-rejected-songs"
"""#47: a short playlist's extend step is told which songs P5 rejected and the run's song
tool, so it replaces the owner-made ones (P4) before asking P3 for new specs."""
PATCH_REFUSAL_RECORDED: Final[str] = "platform-refusal-recorded"
"""#9 remainder: a permanent refusal of record_transition or raise_hold (a platform bug
no retry fixes) ends the run with a FAILED transition that says what was refused."""
PATCH_VIDEO_DIRECTION: Final[str] = "research-sends-video-direction"
"""Variety plan 2026-11-28 §2.1: a run started with the owner's video brief sends it to P3
with the research step (a run without one asks P3 exactly as before)."""
TRANSITION_REFUSED: Final[str] = "transition_refused"
HOLD_NOT_RAISED: Final[str] = "hold_not_raised"


def topup_count(missing_seconds: int, shortest_track_seconds: int, spare: int) -> int:
    """Track specs a top-up asks for: enough of the shortest declared track to cover the
    missing seconds, plus the declared spare for P5 rejections."""
    if missing_seconds <= 0 or shortest_track_seconds <= 0 or spare < 0:
        raise ValueError("a top-up needs positive missing and track seconds, spare >= 0")
    return math.ceil(missing_seconds / shortest_track_seconds) + spare


@dataclass(frozen=True, slots=True)
class _Failure:
    type: str
    message: str
    attempt: int
    non_retryable: bool
    details: dict[str, Any] = field(default_factory=dict)
    started_at: datetime | None = None
    key_name: str | None = None
    retries_exhausted: bool = False

    @property
    def code(self) -> str | None:
        code = self.details.get("code")
        return code if isinstance(code, str) else None


@dataclass(frozen=True, slots=True)
class _Done:
    result: StepResult
    started_at: datetime
    inputs: dict[str, Any] = field(default_factory=dict)
    """What the step was given (references to earlier steps' outputs)."""
    key_name: str | None = None
    """The idempotency-key name when it is not the step name (a top-up round)."""


def _failure(error: ActivityError) -> _Failure:
    cause = error.cause
    # Out of attempts, or out of the retry policy's time: either way retries ran out.
    exhausted = error.retry_state in {RetryState.MAXIMUM_ATTEMPTS_REACHED, RetryState.TIMEOUT}
    if isinstance(cause, ApplicationError):
        details = cause.details[0] if cause.details and isinstance(cause.details[0], dict) else {}
        attempt = details.get("attempt")
        return _Failure(
            type=cause.type or "ApplicationError", message=cause.message,
            attempt=attempt if isinstance(attempt, int) else 0,
            non_retryable=cause.non_retryable, details=dict(details),
            retries_exhausted=exhausted,
        )
    name = type(cause).__name__ if cause is not None else "ActivityError"
    message = str(cause) if cause is not None else str(error)
    return _Failure(type=name, message=message, attempt=0, non_retryable=False,
                    details={"retry_state": str(error.retry_state)},
                    retries_exhausted=exhausted)


def _cost_dict(cost: WriteCost) -> dict[str, Any]:
    return {"capability": cost.capability, "idempotency_key": cost.idempotency_key,
            "decision": cost.decision, "status": cost.status,
            "actual": None if cost.actual is None
            else {"amount": cost.actual.amount, "currency": cost.actual.currency},
            "basis": cost.basis,
            "settled_at": None if cost.settled_at is None else cost.settled_at.isoformat(),
            "context": dict(cost.context)}


class _RewindToAssemble(Exception):
    """A cleared upload hold asked to assemble again (``ResumeSignal.rewind_to``)."""


@workflow.defn(name=WORKFLOW_NAME)
class PipelineWorkflow:
    def __init__(self) -> None:
        self._input: PipelineInput | None = None
        self._state: PipelineState | None = None
        self._sequence = 0
        self._held_from: PipelineState | None = None
        self._open_cases: tuple[str, ...] = ()
        self._signals: list[ResumeSignal | ExternalResolutionSignal] = []
        self._cancel: CancelSignal | None = None
        self._window_closed: OutcomeWindowClosedSignal | None = None
        self._last_error: str | None = None
        self._hold_episodes: dict[str, int] = {}
        self._rewind = False
        self._candidates: list[str] | None = None
        """Every candidate assembly was offered, top-ups included, for a rewind."""
        self._last_packages: list[dict[str, Any]] = []
        """The packages the approval hold showed the owner (P3 package -> candidates)."""
        self._swap: dict[str, list[str]] = {}
        """P3 package -> songs the owner took out at the approval hold, to replace."""
        self._p3_packages: list[str] = []
        """The run's P3 packages (policy check), for a swap at an assembly hold."""
        self._receipts: list[dict[str, Any]] = []
        """Every external write the phases reported, for the cost read at the outcome."""
        self._hold_forming = False
        """A hold's cases are being raised: a resume sent now is kept for it (#13)."""
        self._cleared_by: ResumeSignal | ExternalResolutionSignal | None = None
        """The signal that cleared the last hold (a QA hold resolves P5's cases, #11)."""
        self._refusal_recorded = False
        self._rejected: list[str] = []
        """Every candidate a QA step of this run rejected, in order (#47)."""
        """A refused transition is being recorded as the run's failure (once only)."""

    # -- signals and query -----------------------------------------------------------------

    @workflow.signal
    def resume(self, signal: ResumeSignal) -> None:
        """Ask to continue past the open holds. Ignored unless the run is HELD (or, since
        review 2026-11-26 #13, its hold is being raised: the cases are already OPEN)."""
        if self._state is PipelineState.HELD or self._hold_forming:
            self._signals.append(signal)
        else:
            workflow.logger.warning("resume ignored: run is %s, not HELD", self._state)

    @workflow.signal
    def external_resolution(self, signal: ExternalResolutionSignal) -> None:
        """Record a hard stop's external evidence. Ignored unless the run is HELD (or its
        hold is being raised)."""
        if self._state is PipelineState.HELD or self._hold_forming:
            self._signals.append(signal)
        else:
            workflow.logger.warning("external_resolution ignored: run is %s", self._state)

    @workflow.signal
    def cancel(self, signal: CancelSignal) -> None:
        self._cancel = signal

    @workflow.signal
    def outcome_window_closed(self, signal: OutcomeWindowClosedSignal) -> None:
        self._window_closed = signal

    @workflow.query
    def status(self) -> PipelineStatus:
        return PipelineStatus(
            state=None if self._state is None else self._state.value,
            sequence=self._sequence,
            held_from=None if self._held_from is None else self._held_from.value,
            open_case_ids=self._open_cases,
            last_error_code=self._last_error,
        )

    # -- the run ---------------------------------------------------------------------------

    @workflow.run
    async def run(self, pipeline_input: PipelineInput) -> PipelineOutcome:
        self._input = pipeline_input
        await self._move(PipelineState.IDEA, inputs={
            "directive_id": pipeline_input.directive_id, "brand_id": pipeline_input.brand_id})

        directed = self._direction()
        research = await self._step(Step.RESEARCH, {
            "directive_id": pipeline_input.directive_id, "brand_id": pipeline_input.brand_id,
            **(directed if directed and workflow.patched(PATCH_VIDEO_DIRECTION) else {})})
        if research is None:
            return self._outcome()
        horizon = self._horizon(research.result.outputs.get("outcome_horizon"))
        if horizon is None:
            return await self._fail_fact(Step.RESEARCH, research, "outcome_horizon_missing",
                                         "the directive's outcome_horizon is missing or unknown")
        await self._move(PipelineState.RESEARCHED, step=Step.RESEARCH, done=research)

        policy = await self._step(Step.POLICY_CHECK, {"research": research.result.outputs})
        if policy is None:
            return self._outcome()
        await self._move(PipelineState.POLICY_CHECKED, step=Step.POLICY_CHECK, done=policy)

        generated = await self._step(Step.GENERATE, {**self._music(), "policy_check": policy.result.outputs},
                                     enter=PipelineState.GENERATING)
        if generated is None:
            return self._outcome()
        self._collect_receipts(generated)
        await self._move(PipelineState.GENERATED, step=Step.GENERATE, done=generated)

        if not await self._qa(generated):
            return self._outcome()

        rerenders = 0
        while True:
            try:
                assembled = await self._assemble(policy, generated, rerenders)
            except _RewindToAssemble:
                # The owner replaced songs while assembly was held (the thumbnail step):
                # assemble again under the next rewind's keys.
                rerenders += 1
                continue
            if assembled is None:
                return self._outcome()
            await self._move(PipelineState.PACKAGED, step=Step.ASSEMBLE, done=assembled)
            if (pipeline_input.options.require_publish_approval
                    and not await self._approval_hold(assembled)):
                return self._outcome()
            try:
                uploaded = await self._step(
                    Step.UPLOAD, {"assemble": assembled.result.outputs},
                    enter=PipelineState.UPLOADING,
                    key_name=None if rerenders == 0 else f"{Step.UPLOAD.value}.rr{rerenders}")
            except _RewindToAssemble:
                rerenders += 1
                continue
            break
        if uploaded is None:
            return self._outcome()
        self._collect_receipts(uploaded)
        await self._move(PipelineState.UPLOADING, step=Step.UPLOAD, done=uploaded)

        submitted = await self._step(
            Step.SUBMIT_DISTRIBUTION,
            {"assemble": assembled.result.outputs, "upload": uploaded.result.outputs},
            enter=PipelineState.UPLOADING)
        if submitted is None:
            return self._outcome()
        self._collect_receipts(submitted)
        await self._move(PipelineState.PROCESSING, step=Step.SUBMIT_DISTRIBUTION, done=submitted)

        processed = await self._step(
            Step.AWAIT_PROCESSING,
            {"upload": uploaded.result.outputs,
             "submit_distribution": submitted.result.outputs})
        if processed is None:
            return self._outcome()
        published_at = self._instant(processed.result.outputs.get("published_at"))
        if published_at is None:
            return await self._fail_fact(Step.AWAIT_PROCESSING, processed, "published_at_missing",
                                         "the platform reported no timezone-aware published_at")
        await self._move(PipelineState.PUBLISHED, step=Step.AWAIT_PROCESSING, done=processed)

        if not await self._analyze(published_at, horizon):
            return self._outcome()

        costs = await self._write_costs()
        if costs is None:
            return self._outcome()
        outcome_inputs = {
            "research": research.result.outputs, "assemble": assembled.result.outputs,
            "upload": uploaded.result.outputs, "submit_distribution": submitted.result.outputs,
            "await_processing": processed.result.outputs,
            "published_at": published_at.isoformat(), "outcome_horizon": horizon.value,
            "costs": [_cost_dict(c) for c in costs],
        }
        evaluated = await self._step(Step.EVALUATE_OUTCOME, outcome_inputs)
        if evaluated is None:
            return self._outcome()
        await self._move(PipelineState.LEARNING, step=Step.EVALUATE_OUTCOME, done=evaluated)

        dispatched = await self._step(Step.DISPATCH_REWARD,
                                      {"evaluate_outcome": evaluated.result.outputs})
        if dispatched is None:
            return self._outcome()
        # Review 2026-11-26: dispatch_reward returns only once every reward is DELIVERED
        # (anything else is StepNotReady or a refusal), and learn checks it again, so the
        # "reward_not_delivered" branch here could never run. Removing a branch no
        # history can have taken changes no replay.
        await self._move(PipelineState.LEARNING, step=Step.DISPATCH_REWARD, done=dispatched)

        learned = await self._step(Step.LEARN, {"dispatch_reward": dispatched.result.outputs,
                                                "evaluate_outcome": evaluated.result.outputs})
        if learned is None:
            return self._outcome()
        await self._move(PipelineState.LEARNING, step=Step.LEARN, done=learned, final=True)
        return self._outcome(completed=True)

    # -- QA, the playlist supply and the outcome horizon -----------------------------------

    async def _qa(self, generated: _Done) -> bool:
        await self._move(PipelineState.QA)
        checked = await self._step(Step.QA, {"generate": generated.result.outputs})
        if checked is None:
            return False
        self._note_rejected(checked)
        disposition = checked.result.outputs.get("disposition")
        if disposition == "PASSED":
            await self._move(PipelineState.PASSED, step=Step.QA, done=checked)
            return True
        if disposition == "REJECTED":
            await self._move(PipelineState.REJECTED, step=Step.QA, done=checked, final=True,
                             error_code="qa_rejected", error_detail="P5 rejected the candidate")
            return False
        holds = checked.result.outputs.get("holds")
        if disposition != "QUARANTINED" or not isinstance(holds, list) or not holds or not all(
            isinstance(h, dict) and isinstance(h.get("reason_code"), str) and h["reason_code"]
            for h in holds
        ):
            # A missing or unknown disposition is never a pass (AGENTS.md).
            await self._fail_fact(Step.QA, checked, "qa_disposition_invalid",
                                  f"disposition {disposition!r} with holds {holds!r}")
            return False
        specs = [(STEP_ORIGIN_PHASE[Step.QA], str(h["reason_code"]), dict(h.get("details") or {}))
                 for h in holds]
        if not await self._hold(Step.QA, specs, error_code="qa_quarantined", done=checked):
            return False
        # Review 2026-11-26 #11: clearing the hold alone left P5's quarantine cases open,
        # so the cleared songs had no release manifest and assembly ran short. A
        # reviewer's resume resolves them in P5 with the same role and evidence. (A hard
        # stop cleared by external evidence is not an override P5 can grant.)
        signal = self._cleared_by
        case_ids = sorted({str(h["details"]["quarantine_case_id"]) for h in holds
                           if isinstance(h.get("details"), dict)
                           and h["details"].get("quarantine_case_id")})
        if (isinstance(signal, ResumeSignal) and case_ids
                and workflow.patched(PATCH_QA_RESOLVE)):
            resolved = await self._step(Step.QA_RESOLVE, {
                "quarantine_case_ids": case_ids, "actor": signal.actor, "role": signal.role,
                "evidence": dict(signal.evidence)})
            if resolved is None:
                return False
            await self._move(PipelineState.QA, step=Step.QA_RESOLVE, done=resolved)
        await self._move(PipelineState.PASSED, step=Step.QA,
                         outputs={"cleared_by_hold_resolution": True,
                                  "disposition": "QUARANTINED"})
        return True

    async def _assemble(self, policy: _Done, generated: _Done,
                        rerender: int = 0) -> _Done | None:
        """Assemble every package; top a short playlist up, bounded, then hold.

        ``rerender`` counts rewinds: each assembles again under its own keys, from every
        candidate offered before (top-ups included), so nothing is generated twice."""
        assert self._input is not None
        options = self._input.options
        if self._candidates is None:
            self._candidates = [str(c) for c in
                                generated.result.outputs.get("candidate_ids") or []]
        candidates = self._candidates
        rounds = 0
        allowance = options.max_topup_rounds
        base = Step.ASSEMBLE.value if rerender == 0 else f"{Step.ASSEMBLE.value}.rr{rerender}"
        self._p3_packages = [str(p) for p in policy.result.outputs.get("package_ids") or []]
        await self._move(PipelineState.ASSEMBLING)
        if self._swap:
            # The owner took songs out at the approval hold: drop them for good and ask
            # P3 for as many new ones per package, under this rewind's own keys.
            swap, self._swap = self._swap, {}
            removed = {c for songs in swap.values() for c in songs}
            candidates[:] = [c for c in candidates if c not in removed]
            added = await self._top_up(f"rr{rerender}s", [{"p3_package_id": p} for p in swap],
                                       counts={p: len(songs) for p, songs in swap.items()})
            if added is None:
                return None
            if isinstance(added, list):
                candidates.extend(c for c in added if c not in candidates)
            # "extension_limit": assemble without replacements; a short playlist then
            # takes the normal top-up and supply-hold path.
        while True:
            key_name = base if rounds == 0 else f"{base}.r{rounds}"
            inputs = {"policy_check": policy.result.outputs,
                      "generate": {"candidate_ids": list(candidates)}}
            outcome = await self._attempt(Step.ASSEMBLE, inputs, key_name=key_name)
            if outcome is None:
                return None
            if isinstance(outcome, _Done):
                return outcome
            if outcome.type != SUPPLY_SHORT_FAILURE:
                await self._fail(Step.ASSEMBLE, outcome)
                return None
            shortages = [s for s in outcome.details.get("short_packages") or []
                         if isinstance(s, dict)]
            await self._move(PipelineState.ASSEMBLING, step=Step.ASSEMBLE, key_name=key_name,
                             started_at=outcome.started_at, attempt=outcome.attempt,
                             inputs=inputs, error_code="playlist_supply_short",
                             error_detail=outcome.message,
                             outputs={"short_packages": shortages,
                                      "topup_rounds_done": rounds,
                                      "topup_rounds_left": allowance})
            if not shortages:
                await self._fail(Step.ASSEMBLE, outcome)
                return None
            while True:
                if allowance <= 0:
                    if not await self._supply_hold(shortages, rounds, "topup_rounds_exhausted"):
                        return None
                    allowance = options.max_topup_rounds
                rounds += 1
                allowance -= 1
                # A rewind's top-ups get their own keys: under the first assembly's keys
                # P3, P4 and P5 would replay the earlier answers instead of new work.
                added = await self._top_up(
                    rounds if rerender == 0 else f"rr{rerender}.{rounds}", shortages)
                if isinstance(added, list):
                    candidates.extend(c for c in added if c not in candidates)
                    break
                if added is None:
                    return None
                # P3 refused to extend further: hold now, whatever rounds were left.
                allowance = 0

    async def _top_up(self, round_no: int | str, shortages: list[dict[str, Any]], *,
                      counts: dict[str, int] | None = None) -> list[str] | str | None:
        """One round: extend each short package, generate the new specs, QA them.

        Returns the new candidate ids; ``"extension_limit"`` when P3 refused to add more
        specs (its declared bound); ``None`` when the run ended."""
        assert self._input is not None
        spare = self._input.options.topup_spare_tracks
        spec_ids: list[str] = []
        packages: list[str] = []
        for index, shortage in enumerate(shortages):
            package_id = str(shortage.get("p3_package_id"))
            if counts is not None:
                count = counts[package_id]
            else:
                count = None
            missing = shortage.get("missing_seconds")
            shortest = shortage.get("shortest_track_seconds")
            if count is None and (not isinstance(missing, int) or not isinstance(shortest, int)
                                  or missing <= 0 or shortest <= 0):
                failure = _Failure(type="ValidationFailure", attempt=0, non_retryable=True,
                                   message=f"short package {package_id}: missing {missing!r} "
                                           f"or shortest track {shortest!r} is unusable")
                await self._fail(Step.ASSEMBLE, failure)
                return None
            if count is None:
                assert isinstance(missing, int) and isinstance(shortest, int)
                count = topup_count(missing, shortest, spare)
            inputs: dict[str, Any] = {"p3_package_id": package_id, "count": count}
            if (counts is None and self._rejected
                    and workflow.patched(PATCH_SONG_REPLACEMENT)):
                # Review 2026-11-26 #47: the step replaces the owner-made songs P5
                # rejected (a new file for the same track) before P3 adds new specs.
                inputs["rejected_candidate_ids"] = list(self._rejected)
                inputs.update(self._music())
            extended = await self._attempt(Step.EXTEND, inputs,
                                           key_name=f"{Step.EXTEND.value}.r{round_no}.{index}")
            if extended is None:
                return None
            if isinstance(extended, _Failure):
                if extended.code == EXTENSION_LIMIT_CODE:
                    await self._move(PipelineState.ASSEMBLING, step=Step.EXTEND,
                                     key_name=extended.key_name, inputs=inputs,
                                     started_at=extended.started_at, attempt=extended.attempt,
                                     error_code=EXTENSION_LIMIT_CODE,
                                     error_detail=extended.message)
                    return "extension_limit"
                await self._fail(Step.EXTEND, extended)
                return None
            await self._move(PipelineState.ASSEMBLING, step=Step.EXTEND, done=extended)
            spec_ids.extend(str(s) for s in extended.result.outputs.get("track_spec_ids") or [])
            packages.append(package_id)
        generated = await self._step(
            Step.GENERATE, {**self._music(), "policy_check": {"package_ids": packages},
                            "track_spec_ids": spec_ids},
            key_name=f"{Step.GENERATE.value}.r{round_no}")
        if generated is None:
            return None
        self._collect_receipts(generated)
        await self._move(PipelineState.ASSEMBLING, step=Step.GENERATE, done=generated)
        checked = await self._step(Step.QA, {"generate": generated.result.outputs},
                                   key_name=f"{Step.QA.value}.r{round_no}")
        if checked is None:
            return None
        self._note_rejected(checked)
        # A top-up candidate P5 quarantines or rejects simply adds no supply; its case
        # stays open in P5 and the next assemble offers P6 only cleared recordings.
        await self._move(PipelineState.ASSEMBLING, step=Step.QA, done=checked)
        return [str(c) for c in generated.result.outputs.get("candidate_ids") or []]

    async def _supply_hold(self, shortages: list[dict[str, Any]], rounds: int,
                           why: str) -> bool:
        details = {"short_packages": shortages, "topup_rounds_done": rounds, "why": why,
                   "rule": "a playlist is never published short of its declared minimum"}
        return await self._hold(
            Step.ASSEMBLE, [(STEP_ORIGIN_PHASE[Step.ASSEMBLE], SUPPLY_HOLD_REASON, details)],
            error_code="playlist_supply_short",
            error_detail=f"cleared supply still short after {rounds} top-up round(s) ({why})")

    def _note_rejected(self, checked: _Done) -> None:
        for evaluation in checked.result.outputs.get("evaluations") or []:
            if (isinstance(evaluation, dict) and evaluation.get("disposition") == "REJECTED"
                    and evaluation.get("candidate_id")
                    and str(evaluation["candidate_id"]) not in self._rejected):
                self._rejected.append(str(evaluation["candidate_id"]))

    def _music(self) -> dict[str, Any]:
        """The owner's song tool for this run, passed to every generate step."""
        assert self._input is not None
        provider = self._input.options.music_provider
        return {} if provider is None else {"music_provider": provider}

    def _direction(self) -> dict[str, Any]:
        """The owner's video brief for P3 (plan §2.1), passed to the research step only."""
        assert self._input is not None
        direction = self._input.options.video_direction
        return {} if not direction else {"video_direction": dict(direction)}

    async def _approval_hold(self, assembled: _Done) -> bool:
        """Wait for the owner's approval of the packages before uploading them. A resume
        with ``rewind_to=assemble`` re-renders instead (the next upload attempt rewinds)."""
        outputs = assembled.result.outputs
        self._last_packages = [p for p in outputs.get("packages") or [] if isinstance(p, dict)]
        details = {"media_package_ids": list(outputs.get("media_package_ids") or []),
                   "packages": list(outputs.get("packages") or []),
                   "rule": "nothing is uploaded until the owner has watched it and approved"}
        return await self._hold(
            Step.UPLOAD,
            [(STEP_ORIGIN_PHASE[Step.UPLOAD], PUBLISH_APPROVAL_HOLD_REASON, details)],
            error_code="publish_approval_awaited",
            error_detail="the package waits for the owner's approval before upload")

    async def _analyze(self, published_at: datetime, horizon: ObservationWindow) -> bool:
        matures_at = window_end(published_at, horizon)
        await self._move(PipelineState.ANALYZING, outputs={
            "published_at": published_at.isoformat(), "outcome_horizon": horizon.value,
            "matures_at": None if matures_at is None else matures_at.isoformat()})
        if matures_at is None:
            await workflow.wait_condition(
                lambda: self._window_closed is not None or self._cancel is not None)
        else:
            delay = matures_at - workflow.now()
            if delay > timedelta(0):
                try:
                    # A durable timer: survives worker restarts; cancel wakes it early.
                    await workflow.wait_condition(lambda: self._cancel is not None,
                                                  timeout=delay)
                except TimeoutError:
                    pass
        if self._cancel is not None:
            await self._cancelled()
            return False
        closed = self._window_closed
        await self._move(PipelineState.LEARNING, outputs={
            "matured_at": workflow.now().isoformat(),
            "matures_at": None if matures_at is None else matures_at.isoformat(),
            "window_closed_by": None if closed is None else closed.actor})
        return True

    # -- steps -----------------------------------------------------------------------------

    def _request(self, step: Step, inputs: dict[str, Any], key_name: str) -> StepRequest:
        assert self._input is not None
        workflow_id = workflow.info().workflow_id
        return StepRequest(
            workflow_id=workflow_id, directive_id=self._input.directive_id,
            brand_id=self._input.brand_id, step=step.value,
            idempotency_key=idempotency_key(workflow_id, key_name),
            requested_at=workflow.now(), inputs=inputs,
        )

    async def _call(self, step: Step, inputs: dict[str, Any],
                    key_name: str) -> StepResult | _Failure:
        assert self._input is not None
        options = self._input.options
        retry = RetryPolicy(
            initial_interval=timedelta(seconds=1), backoff_coefficient=2.0,
            maximum_interval=timedelta(seconds=60),
            maximum_attempts=options.step_maximum_attempts,
            non_retryable_error_types=list(NON_RETRYABLE_ERROR_TYPES),
        )
        schedule_to_close: timedelta | None = None
        if step in WAITING_STEPS and workflow.patched(PATCH_WAITING_RETRY):
            # Review 2026-11-26 #10: 5 attempts at 1-8 s (~15 s) ended slow YouTube
            # processing in a hold that needed a manual resume. Poll with a long
            # backoff, bounded by time instead of attempts.
            retry = RetryPolicy(
                initial_interval=timedelta(
                    seconds=options.waiting_step_initial_interval_seconds),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(
                    seconds=options.waiting_step_maximum_interval_seconds),
                maximum_attempts=0,
                non_retryable_error_types=list(NON_RETRYABLE_ERROR_TYPES),
            )
            schedule_to_close = timedelta(
                seconds=options.waiting_step_schedule_to_close_seconds)
        elif step is Step.EVALUATE_OUTCOME and workflow.patched(PATCH_EVALUATE_WAITS):
            retry = RetryPolicy(
                initial_interval=timedelta(
                    seconds=options.waiting_step_initial_interval_seconds),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=options.evaluate_poll_maximum_seconds),
                maximum_attempts=0,
                non_retryable_error_types=list(NON_RETRYABLE_ERROR_TYPES),
            )
            schedule_to_close = timedelta(seconds=options.evaluate_wait_seconds)
        request = self._request(step, inputs, key_name)
        if not workflow.patched(PATCH_CANCEL_STEP):
            try:
                result: StepResult = await workflow.execute_activity(
                    step_activity_name(step), request, result_type=StepResult,
                    start_to_close_timeout=timedelta(
                        seconds=options.step_start_to_close_seconds),
                    heartbeat_timeout=timedelta(seconds=options.step_heartbeat_seconds),
                    schedule_to_close_timeout=schedule_to_close, retry_policy=retry,
                )
            except ActivityError as error:
                return _failure(error)
            return result
        # Review 2026-11-26 #12: Cancel used to wait for the running step, so an upload
        # in progress still published. Race the step against the cancel signal and
        # cancel it (the step's HTTP client checks the cancellation before every request).
        handle = workflow.start_activity(
            step_activity_name(step), request, result_type=StepResult,
            start_to_close_timeout=timedelta(seconds=options.step_start_to_close_seconds),
            heartbeat_timeout=timedelta(seconds=options.step_heartbeat_seconds),
            schedule_to_close_timeout=schedule_to_close, retry_policy=retry,
            cancellation_type=ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
        )
        await workflow.wait_condition(lambda: handle.done() or self._cancel is not None)
        if not handle.done():
            handle.cancel()
            try:
                await handle
            except (ActivityError, asyncio.CancelledError):
                pass
            return _Failure(type=STEP_CANCELLED, message="the run was cancelled mid-step",
                            attempt=0, non_retryable=True)
        try:
            done: StepResult = await handle
        except ActivityError as error:
            return _failure(error)
        return done

    async def _attempt(self, step: Step, inputs: dict[str, Any], *,
                       enter: PipelineState | None = None,
                       key_name: str | None = None) -> _Done | _Failure | None:
        """Run a step until it returns, or fails with a failure no hold resolves.

        A capability gap or a write-guard refusal holds the run and, once every hold is
        cleared, retries the step with the same key. ``None``: the run ended (cancelled
        or a hold closed without clearance)."""
        name = step.value if key_name is None else key_name
        while True:
            if self._rewind:
                self._rewind = False
                raise _RewindToAssemble
            if await self._cancelled():
                return None
            if enter is not None and self._state is not enter:
                await self._move(enter)
            started = workflow.now()
            outcome = await self._call(step, inputs, name)
            if isinstance(outcome, StepResult):
                return _Done(result=outcome, started_at=started, inputs=inputs,
                             key_name=None if name == step.value else name)
            failure = replace(outcome, started_at=started, key_name=name)
            if failure.type == STEP_CANCELLED:
                await self._cancelled()
                return None
            if failure.type == "CapabilityUnavailable":
                if await self._capability_hold(step, failure):
                    continue
                return None
            if failure.type == "ExternalWriteRefused":
                if await self._write_hold(step, failure):
                    continue
                return None
            # The caller decides a short playlist supply and P3's extension bound.
            handled = (failure.type == SUPPLY_SHORT_FAILURE
                       or failure.code == EXTENSION_LIMIT_CODE)
            if failure.retries_exhausted or not (handled
                                                 or failure.type in DECIDED_FAILURES):
                reason = (RETRIES_HOLD_REASON if failure.retries_exhausted
                          else PLATFORM_FAULT_HOLD_REASON)
                if await self._platform_hold(step, failure, reason):
                    continue
                return None
            return failure

    async def _step(self, step: Step, inputs: dict[str, Any], *,
                    enter: PipelineState | None = None,
                    key_name: str | None = None) -> _Done | None:
        """Run a step; ``None`` means the run ended (failed, cancelled, closed)."""
        outcome = await self._attempt(step, inputs, enter=enter, key_name=key_name)
        if isinstance(outcome, _Failure):
            await self._fail(step, outcome)
            return None
        return outcome

    def _collect_receipts(self, done: _Done) -> None:
        writes = done.result.outputs.get("external_writes")
        if isinstance(writes, list):
            self._receipts.extend(w for w in writes if isinstance(w, dict))

    async def _capability_hold(self, step: Step, failure: _Failure) -> bool:
        details = {"step": step.value, "error": failure.message,
                   "owning_stage": failure.details.get("owning_stage"),
                   "capability": failure.details.get("capability")}
        return await self._hold(step, [(STEP_ORIGIN_PHASE[step], CAPABILITY_HOLD_REASON, details)],
                                error_code=CAPABILITY_HOLD_REASON, error_detail=failure.message,
                                attempt=failure.attempt, key_name=failure.key_name)

    async def _platform_hold(self, step: Step, failure: _Failure, reason_code: str) -> bool:
        """The platform failed (retries ran out, or a permanent failure that decided
        nothing about the content): hold until the cause is fixed."""
        details = {"step": step.value, "error": failure.message, "error_type": failure.type,
                   "idempotency_key": idempotency_key(workflow.info().workflow_id,
                                                      failure.key_name or step.value)}
        return await self._hold(step, [(STEP_ORIGIN_PHASE[step], reason_code, details)],
                                error_code=reason_code, error_detail=failure.message,
                                attempt=failure.attempt, key_name=failure.key_name)

    async def _write_hold(self, step: Step, failure: _Failure) -> bool:
        """A phase's write guard refused: hold for the reviewer its reason calls for."""
        reason_code = failure.details.get("hold_reason_code")
        if not isinstance(reason_code, str) or not reason_code:
            reason_code = UNCLASSIFIED_WRITE_HOLD_REASON
        details: dict[str, Any] = {"step": step.value, "error": failure.message,
                                   "idempotency_key": idempotency_key(
                                       workflow.info().workflow_id,
                                       failure.key_name or step.value)}
        for name in ("capability", "guard_decision", "guard_reason", "ledger_reason",
                     "refusing_phase"):
            if failure.details.get(name) is not None:
                details[name] = failure.details[name]
        if reason_code == THUMBNAIL_ART_HOLD_REASON:
            package_ids = failure.details.get("media_package_ids")
            if isinstance(package_ids, list) and package_ids:
                details["media_package_ids"] = package_ids
        guard_reason = failure.details.get("guard_reason")
        return await self._hold(
            step, [(STEP_ORIGIN_PHASE[step], reason_code, details)],
            error_code=guard_reason if isinstance(guard_reason, str) else failure.code
            or reason_code,
            error_detail=failure.message, attempt=failure.attempt, key_name=failure.key_name)

    # -- holds -----------------------------------------------------------------------------

    async def _hold(self, step: Step, specs: list[tuple[str, str, dict[str, Any]]], *,
                    error_code: str, error_detail: str | None = None,
                    done: _Done | None = None, attempt: int = 0,
                    key_name: str | None = None) -> bool:
        """Raise the holds, enter HELD, and wait until all are cleared (``True``) or the
        run ends (``False``)."""
        workflow_id = workflow.info().workflow_id
        episode = self._hold_episodes.get(step.value, 0) + 1
        self._hold_episodes[step.value] = episode
        # The run id keeps a hold from ever matching a case raised by an earlier run of the
        # same directive (a closed case must never answer a new hold's resume).
        subject = f"{workflow_id}:{workflow.info().run_id}:{step.value}:{episode}"
        self._signals.clear()  # nothing sent before this hold existed may decide it
        # Review 2026-11-26 #13: the cases are OPEN in the queue (and shown in the Studio)
        # as soon as raise_hold commits, before the run records HELD; a resume sent in
        # between was dropped although the Studio said "sent".
        self._hold_forming = workflow.patched(PATCH_SIGNALS_FORMING)
        cases: list[HoldInfo] = []
        for origin, reason_code, details in specs:
            try:
                cases.append(await self._platform(
                    PlatformActivity.RAISE_HOLD,
                    HoldRequest(origin_phase=origin, subject_ref=subject,
                                reason_code=reason_code, raised_by=f"pipeline:{workflow_id}",
                                raised_at=workflow.now(), details=details),
                    HoldInfo))
            except ActivityError as error:
                if not workflow.patched(PATCH_REFUSAL_RECORDED):
                    raise
                # Review 2026-11-26 #9: the queue refused the hold for good (a platform
                # bug); without a hold the run cannot wait, so it ends, saying why.
                failure = _failure(error)
                workflow.logger.error("hold %s for %s not raised: %s: %s", reason_code,
                                      step.value, failure.type, failure.message)
                self._hold_forming = False
                await self._move(
                    PipelineState.FAILED, step=step, final=True, error_code=HOLD_NOT_RAISED,
                    error_detail=f"the {reason_code} hold was refused: {failure.type}: "
                                 f"{failure.message}",
                    hold_case_ids=tuple(c.case_id for c in cases),
                    outputs={"refused_hold": {"origin_phase": origin,
                                              "reason_code": reason_code,
                                              "details": details},
                             "error_code": error_code, "error_detail": error_detail,
                             "failure": {"type": failure.type, "details": failure.details}})
                return False
        held_from = self._state
        assert held_from is not None
        hold_outputs: dict[str, Any] = {"holds": [
            {"case_id": c.case_id, "reason_code": c.reason_code, "hold_class": c.hold_class,
             "reviewer_role": c.reviewer_role, "required_evidence": list(c.required_evidence),
             "policy_mapped": c.policy_mapped} for c in cases]}
        if done is not None:
            hold_outputs["step_outputs"] = done.result.outputs
        await self._move(PipelineState.HELD, step=step, done=done, outputs=hold_outputs,
                         error_code=error_code, error_detail=error_detail,
                         hold_case_ids=tuple(c.case_id for c in cases), held_from=held_from,
                         attempt=attempt, key_name=key_name)
        self._hold_forming = False
        self._open_cases = tuple(c.case_id for c in cases)
        cleared: set[str] = set()
        while True:
            await workflow.wait_condition(
                lambda: bool(self._signals) or self._cancel is not None)
            if self._cancel is not None:
                pending = tuple(c for c in self._open_cases if c not in cleared)
                if pending and workflow.patched(PATCH_CANCEL_WITHDRAWS):
                    # Review 2026-11-26: a cancelled held run left its cases OPEN.
                    await self._platform(
                        PlatformActivity.WITHDRAW_HOLDS,
                        WithdrawHoldsRequest(case_ids=pending, actor=self._cancel.actor,
                                             reason=self._cancel.reason,
                                             requested_at=workflow.now()),
                        list[str])
                await self._cancelled()
                return False
            signal = self._signals.pop(0)
            pending = tuple(c for c in self._open_cases if c not in cleared)
            verdicts = await self._decide(signal, pending)
            cleared.update(v.case_id for v in verdicts if v.allowed)
            summary = {"signal": type(signal).__name__, "actor": signal.actor,
                       "role": signal.role, "evidence_keys": sorted(signal.evidence),
                       "verdicts": [{"case_id": v.case_id, "allowed": v.allowed, "code": v.code,
                                     "case_status": v.case_status,
                                     "missing_evidence": list(v.missing_evidence)}
                                    for v in verdicts]}
            closed = [v for v in verdicts if not v.allowed
                      and v.case_status in ("REJECTED", "WITHDRAWN")]
            if closed:
                target = (PipelineState.REJECTED if held_from is PipelineState.QA
                          else PipelineState.CANCELLED)
                await self._move(target, outputs=summary, final=True,
                                 error_code="hold_closed_without_clearance",
                                 error_detail=closed[0].message,
                                 hold_case_ids=tuple(v.case_id for v in closed))
                self._open_cases = ()
                return False
            if all(case in cleared for case in self._open_cases):
                rewind = getattr(signal, "rewind_to", None)
                excluded = set(getattr(signal, "exclude_candidates", ()) or ())
                # Owner 2026-11-10: songs may be replaced while assembly is held (the
                # thumbnail step), not only at the approval hold. A run with one P3
                # package gives every excluded song to it.
                at_assembly = (step is Step.ASSEMBLE and rewind == Step.ASSEMBLE.value
                               and bool(excluded) and len(self._p3_packages) == 1
                               and workflow.patched("swap-at-assembly-hold"))
                # Review 2026-11-26: on the upload step only the approval hold may rewind.
                # A fault hold after the upload call may already have a public video;
                # assembling again there would upload a second one.
                at_approval = (step is Step.UPLOAD and rewind == Step.ASSEMBLE.value and (
                    not workflow.patched("rewind-only-at-approval")
                    or all(code == PUBLISH_APPROVAL_HOLD_REASON for _, code, _ in specs)))
                if rewind is not None:
                    self._rewind = at_assembly or at_approval
                    summary["rewind_to"] = rewind if self._rewind else None
                    if not self._rewind:
                        workflow.logger.warning("rewind to %r ignored on a %s hold",
                                                rewind, step.value)
                    if self._rewind and excluded and at_assembly:
                        self._swap = {self._p3_packages[0]: sorted(excluded)}
                    elif self._rewind and excluded:
                        self._swap = {
                            str(p.get("p3_package_id")): songs
                            for p in self._last_packages
                            if (songs := sorted(excluded & {str(c) for c in
                                                            p.get("candidate_ids") or []}))}
                    if self._swap:
                        summary["exclude_candidates"] = sorted(
                            c for songs in self._swap.values() for c in songs)
                ignored = sorted(excluded - {c for songs in self._swap.values()
                                             for c in songs})
                if ignored and workflow.patched(PATCH_EXCLUSIONS_IGNORED):
                    # Review 2026-11-26: songs taken out where no swap happens (a hold
                    # that may not rewind, a song in no package) were dropped without a
                    # trace; the record names the ones not acted on.
                    summary["exclude_candidates_ignored"] = ignored
                    workflow.logger.warning("exclusions %s ignored on a %s hold",
                                            ignored, step.value)
                self._cleared_by = signal
                await self._move(held_from, outputs=summary, hold_case_ids=self._open_cases)
                self._open_cases = ()
                if self._signals:
                    workflow.logger.warning("%d signal(s) after the hold cleared ignored",
                                            len(self._signals))
                    self._signals.clear()
                return True
            refusals = [v for v in verdicts if not v.allowed]
            await self._move(PipelineState.HELD, outputs=summary, held_from=held_from,
                             hold_case_ids=tuple(v.case_id for v in refusals),
                             error_code=refusals[0].code if refusals else None,
                             error_detail=refusals[0].message if refusals else None)

    async def _decide(self, signal: ResumeSignal | ExternalResolutionSignal,
                      case_ids: tuple[str, ...]) -> list[ResumeVerdict]:
        if not workflow.patched(PATCH_PLATFORM_FAULTS):
            return await self._decide_once(signal, case_ids)
        try:
            return await self._decide_once(signal, case_ids)
        except ActivityError as error:
            # Review 2026-11-26 #9: a non-retryable refusal of the check (an unknown
            # external outcome) used to fail the run; it is a refusal, the run stays HELD.
            failure = _failure(error)
            return [ResumeVerdict(case_id=c, allowed=False, code="resume_check_failed",
                                  message=f"{failure.type}: {failure.message}",
                                  case_status="OPEN") for c in case_ids]

    async def _decide_once(self, signal: ResumeSignal | ExternalResolutionSignal,
                           case_ids: tuple[str, ...]) -> list[ResumeVerdict]:
        if isinstance(signal, ExternalResolutionSignal):
            return await self._platform(
                PlatformActivity.RECORD_EXTERNAL_RESOLUTION,
                ExternalResolutionRequest(case_ids=case_ids, actor=signal.actor,
                                          role=signal.role, outcome=signal.outcome,
                                          evidence=dict(signal.evidence), notes=signal.notes,
                                          requested_at=workflow.now()),
                list[ResumeVerdict])
        return await self._platform(
            PlatformActivity.AUTHORIZE_RESUME,
            ResumeRequest(case_ids=case_ids, actor=signal.actor, role=signal.role,
                          evidence=dict(signal.evidence), requested_at=workflow.now()),
            list[ResumeVerdict])

    # -- endings ---------------------------------------------------------------------------

    async def _cancelled(self) -> bool:
        if self._cancel is None:
            return False
        if self._state is not PipelineState.CANCELLED:
            await self._move(PipelineState.CANCELLED, final=True, error_code="cancelled",
                             error_detail=self._cancel.reason,
                             outputs={"actor": self._cancel.actor})
            self._open_cases = ()
        return True

    async def _fail(self, step: Step, failure: _Failure) -> None:
        if self._state in (PipelineState.FAILED, PipelineState.CANCELLED,
                           PipelineState.REJECTED):
            return
        await self._move(PipelineState.FAILED, step=step, final=True,
                         started_at=failure.started_at, key_name=failure.key_name,
                         error_code=str(failure.details.get("code") or failure.type),
                         error_detail=failure.message, attempt=failure.attempt,
                         outputs={"failure": {"type": failure.type,
                                              "non_retryable": failure.non_retryable,
                                              "details": failure.details}})

    async def _fail_fact(self, step: Step, done: _Done, code: str,
                         detail: str) -> PipelineOutcome:
        await self._move(PipelineState.FAILED, step=step, done=done, final=True,
                         error_code=code, error_detail=detail)
        return self._outcome()

    def _outcome(self, *, completed: bool = False) -> PipelineOutcome:
        return PipelineOutcome(
            workflow_id=workflow.info().workflow_id,
            final_state=PipelineState.IDEA.value if self._state is None else self._state.value,
            completed=completed, sequence=self._sequence, error_code=self._last_error,
        )

    # -- persistence -----------------------------------------------------------------------

    async def _move(self, target: PipelineState, *, step: Step | None = None,
                    done: _Done | None = None, outputs: dict[str, Any] | None = None,
                    inputs: dict[str, Any] | None = None, error_code: str | None = None,
                    error_detail: str | None = None, hold_case_ids: tuple[str, ...] = (),
                    held_from: PipelineState | None = None, started_at: datetime | None = None,
                    attempt: int = 0, final: bool = False,
                    key_name: str | None = None) -> None:
        assert self._input is not None
        workflow_id = workflow.info().workflow_id
        result = None if done is None else done.result
        if result is not None and result.cost is not None:
            cost, basis = result.cost, result.cost_basis or "provider_reported"
        else:
            cost, basis = None, None
        if done is not None and done.key_name is not None:
            key_name = done.key_name
        sequence = self._sequence + 1
        record = TransitionRecord(
            workflow_id=workflow_id, sequence=sequence,
            from_state=None if self._state is None else self._state.value,
            to_state=target.value, occurred_at=workflow.now(),
            directive_id=self._input.directive_id, brand_id=self._input.brand_id,
            step=None if step is None else step.value,
            idempotency_key=None if step is None
            else idempotency_key(workflow_id, key_name or step.value),
            attempt=result.attempt if result is not None else attempt,
            error_code=error_code, error_detail=error_detail,
            started_at=done.started_at if done is not None else started_at,
            provider_ids={} if result is None else dict(result.provider_ids),
            cost=cost, cost_basis=basis,
            inputs=dict(inputs) if inputs is not None
            else ({} if done is None else dict(done.inputs)),
            outputs=dict(outputs) if outputs is not None
            else ({} if result is None else dict(result.outputs)),
            hold_case_ids=hold_case_ids,
            held_from=None if held_from is None else held_from.value, final=final,
        )
        # Review 2026-11-26: after a Temporal reset the store appends this run's records
        # after the old run's and says where; the run numbers on from there. This needs
        # no patch decision, and must not take one: patched() is latched for a whole
        # execution, so a reset of a run started before the deploy (no marker in its
        # history) would stay on the old path even after its replay. It is replay-safe
        # by data instead: the run id only changes the activity's input (replay does
        # not compare inputs), and every ack in an existing history is the offered
        # sequence, so numbering from the ack replays the same numbers. The patched()
        # call stays so histories that already carry its marker replay unchanged.
        workflow.patched(PATCH_RESET_CONTINUATION)
        record = replace(record, run_id=workflow.info().run_id)
        try:
            ack = await self._platform(PlatformActivity.RECORD_TRANSITION, record,
                                       TransitionAck)
        except ActivityError as error:
            if self._refusal_recorded or not workflow.patched(PATCH_REFUSAL_RECORDED):
                raise
            await self._refused(record, error)
            raise  # unreachable: _refused always raises
        self._sequence = ack.sequence
        self._state = target
        self._held_from = held_from if target is PipelineState.HELD else None
        if error_code is not None:
            self._last_error = error_code

    async def _refused(self, record: TransitionRecord, error: ActivityError) -> None:
        """Review 2026-11-26 #9: the store refused a transition for good (a platform bug
        no retry fixes). Record the run's failure from the state it is really in, saying
        what was refused, then fail the workflow with the same message."""
        self._refusal_recorded = True
        failure = _failure(error)
        detail = (f"transition {record.from_state} -> {record.to_state} (sequence "
                  f"{record.sequence}, step {record.step}) refused: {failure.type}: "
                  f"{failure.message}")
        workflow.logger.error("%s", detail)
        await self._move(PipelineState.FAILED, final=True, error_code=TRANSITION_REFUSED,
                         error_detail=detail,
                         outputs={"refused_transition": {
                             "to_state": record.to_state, "step": record.step,
                             "sequence": record.sequence, "error_code": record.error_code},
                             "failure": {"type": failure.type, "details": failure.details}})
        raise ApplicationError(detail, type="TransitionRefused", non_retryable=True)

    async def _platform[R](self, name: PlatformActivity, request: Any,
                           result_type: type[R]) -> R:
        assert self._input is not None
        options = self._input.options
        if workflow.patched(PATCH_PLATFORM_FAULTS):
            # Review 2026-11-26 #9: 10 attempts at <= 30 s meant a ~3 min database or
            # Docker restart failed the whole run (and REJECT_DUPLICATE means its directive
            # can never run again). Every platform operation is idempotent: retry until
            # the platform is back, backing off to 5 minutes.
            retry = RetryPolicy(
                initial_interval=timedelta(seconds=1), backoff_coefficient=2.0,
                maximum_interval=timedelta(minutes=5), maximum_attempts=0,
                non_retryable_error_types=list(NON_RETRYABLE_ERROR_TYPES))
        else:
            retry = RetryPolicy(
                initial_interval=timedelta(seconds=1), backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=30),
                maximum_attempts=options.platform_maximum_attempts,
                non_retryable_error_types=list(NON_RETRYABLE_ERROR_TYPES))
        result: R = await workflow.execute_activity(
            name.value, request, result_type=result_type,
            start_to_close_timeout=timedelta(seconds=options.platform_start_to_close_seconds),
            retry_policy=retry,
        )
        return result

    async def _write_costs(self) -> list[WriteCost] | None:
        """The run's write costs from the ledger; ``None`` when the run ended.

        Review 2026-11-26 #9: a business refusal here (no ledger currency configured)
        came after the video was public and failed the run. It holds the run as a
        platform fault instead; the platform owner's resume reads the costs again."""
        if not workflow.patched(PATCH_PLATFORM_FAULTS):
            return await self._platform(
                PlatformActivity.WRITE_COSTS,
                WriteCostsRequest(receipts=tuple(self._receipts), requested_at=workflow.now()),
                list[WriteCost])
        while True:
            if await self._cancelled():
                return None
            started = workflow.now()
            try:
                return await self._platform(
                    PlatformActivity.WRITE_COSTS,
                    WriteCostsRequest(receipts=tuple(self._receipts),
                                      requested_at=workflow.now()),
                    list[WriteCost])
            except ActivityError as error:
                failure = replace(_failure(error), started_at=started,
                                  key_name="write_costs")
                if not await self._platform_hold(Step.EVALUATE_OUTCOME, failure,
                                                 PLATFORM_FAULT_HOLD_REASON):
                    return None

    # -- facts -----------------------------------------------------------------------------

    @staticmethod
    def _horizon(value: Any) -> ObservationWindow | None:
        try:
            return ObservationWindow(value)
        except ValueError:
            return None

    @staticmethod
    def _instant(value: Any) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
        return moment if moment.tzinfo is not None and moment.utcoffset() is not None else None
