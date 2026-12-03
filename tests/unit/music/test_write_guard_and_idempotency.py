"""P4 paid generation goes through the write guard, and P4 mutations replay by key (R5).

In-process: the engine and the FastAPI routes over SQLite, with counting provider fakes.
Proves that a real (non-mock) provider is never called unless the guard answers
``EXECUTE`` (live policy and a valid authorization), that the mock provider simulates,
that re-executing a plan never pays twice, and that ``Idempotency-Key`` replays plan /
execute / export. It does not prove a real provider's behaviour (R6).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from music_factory.api.app import create_app
from music_factory.config import default_provider_for, load_music_factory_settings
from music_factory.domain.enums import AttemptStatus, CandidateStatus, PlanStatus
from music_factory.domain.models import (
    GeneratedCandidate,
    GenerationAttempt,
    GenerationRequest,
    GenerationResponse,
)
from music_factory.generation.engine import (
    GENERATE_CAPABILITY,
    GenerationEngine,
    GenerationPlanSpecMismatch,
)
from music_factory.generation.planner import plan_generation
from music_factory.ingestion.p3_adapter import adapt_track_spec
from music_factory.providers.adapters import ElevenLabsAdapter
from music_factory.providers.mock_provider import MockMusicProvider
from music_factory.storage.artifacts import InMemoryArtifactStorage
from music_factory.storage.repositories import (
    get_generation_plan,
    insert_candidate,
    insert_creative_variant,
    insert_generation_attempt,
    insert_generation_plan,
    list_generation_attempts,
)
from plm_contracts import ExecutionPolicy, ProviderMode
from plm_contracts.seams.c3 import TrackSpecPayload
from plm_platform.clock import FixedClock
from plm_platform.config import SERVICE_TOKEN_HEADER, load_settings
from plm_platform.execution import (
    ExecutionSettings,
    ExternalWriteGuard,
    WriteAuthorization,
)

from tests.support.music_db import create_music_engine, music_db_session, music_session
from tests.support.seams import lineage_fields, track_spec_fields

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
TOKEN = "music-seam-token"
HEADERS = {SERVICE_TOKEN_HEADER: TOKEN}
ENV = {
    "DATABASE_URL": "postgresql://plm:x@127.0.0.1:9/plm",
    "POSTGRES_PASSWORD": "x",
    "MINIO_ENDPOINT": "127.0.0.1:9",
    "MINIO_ROOT_USER": "plm",
    "MINIO_ROOT_PASSWORD": "x",
    "MINIO_BUCKET": "plm-media",
    "TEMPORAL_HOST": "127.0.0.1:9",
    "PLM_SERVICE_TOKEN": TOKEN,
}


def _spec(track_spec_id: str = "trk_guard_01", **overrides: Any) -> dict[str, Any]:
    fields = track_spec_fields(
        track_spec_id=track_spec_id, requested_duration=20,
        duration_range={"min_seconds": 10, "max_seconds": 30}, candidate_target=2,
        lineage=lineage_fields(experiment_id="exp_guard_01"), **overrides,
    )
    if "provider_policy" not in overrides:
        # CountingRealProvider and the paid ElevenLabs stub are explicitly authorized
        # by this fixture so the tests can isolate guard refusals.
        fields["provider_policy"] = {
            "allowed_providers": ["mock", "real_fake", "elevenlabs"],
        }
    return TrackSpecPayload.build(**fields).to_wire()


class CountingRealProvider(MockMusicProvider):
    """A provider that declares itself REAL (a paid external call) and counts calls."""

    provider_mode = ProviderMode.REAL

    def __init__(self, *, fail_before_job: bool = False) -> None:
        super().__init__(provider_id="real_fake", model_id="real-fake-1")
        self.calls = 0
        self.fail_before_job = fail_before_job

    def generate(self, request: GenerationRequest) -> GenerationResponse:
        self.calls += 1
        if self.fail_before_job:
            return GenerationResponse(
                provider_job_id="", status=AttemptStatus.FAILED,
                error_message="quota_exceeded",
                confirmed_unsubmitted=True,  # Fixture explicitly rejected before a job.
            )
        result = super().generate(request)
        if result.status is AttemptStatus.SUCCEEDED:
            # Test-only fake receipt: real adapters must return their own
            # observed billing reference; the engine never invents one.
            return result.model_copy(update={
                "credit_receipt_ref": f"fixture-credit-receipt-{self.calls}",
            })
        return result


class CountingMockProvider(MockMusicProvider):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def generate(self, request: GenerationRequest) -> GenerationResponse:
        self.calls += 1
        return super().generate(request)


def _live_guard() -> ExternalWriteGuard:
    return ExternalWriteGuard(
        ExecutionSettings(policies={GENERATE_CAPABILITY: ExecutionPolicy.LIVE}),
        authorizations=[WriteAuthorization(GENERATE_CAPABILITY, granted_by="op", granted_at=NOW)],
    )


def _run(guard: ExternalWriteGuard, provider: Any) -> tuple[Any, list[Any], Any]:
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                              write_guard=guard)
    with music_db_session() as session:
        result = engine.execute_plan(session, plan=plan, variants=variants, spec=spec,
                                     provider_adapter=provider)
        attempts = list_generation_attempts(session, plan.plan_id)
        stored = get_generation_plan(session, plan.plan_id)
    return result, attempts, stored


# -- the guard ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider_kind", ["real", "mock"])
def test_real_provider_allowlist_and_mock_simulation_are_separate(
    provider_kind: str,
) -> None:
    """P3 may restrict providers independently of global execution permission."""
    provider = CountingRealProvider() if provider_kind == "real" else CountingMockProvider()
    guard = _live_guard()
    spec = adapt_track_spec(_spec(provider_policy={"allowed_providers": ["other_provider"]}))
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(
        clock=FixedClock(NOW), storage=InMemoryArtifactStorage(), write_guard=guard,
    )
    with music_db_session() as session:
        result = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec, provider_adapter=provider,
        )
        attempts = list_generation_attempts(session, plan.plan_id)
        persisted = get_generation_plan(session, plan.plan_id)
        assert persisted is not None
    if provider_kind == "real":
        assert attempts == [] and persisted.status is PlanStatus.FAILED
        assert result.status is PlanStatus.FAILED
        assert result.stopped_reason == "plan_provider_not_allowed"
        assert [d.reason for d in guard.decisions] == ["plan_provider_not_allowed"]
        assert provider.calls == 0
    else:
        # A mock is an explicit SIMULATE decision, not a paid write under
        # a real provider's P3 entitlement, and retains mock provenance.
        assert result.status is PlanStatus.COMPLETED
        assert len(attempts) == len(result.candidates) == provider.calls == 2
        assert {attempt.provider_id for attempt in attempts} == {"mock"}
        assert {d.reason for d in guard.decisions} == {"mock_provider"}


@pytest.mark.parametrize(("field", "reason"), [
    ("budget_limit", "plan_money_budget_exhausted"),
    ("credit_limit", "plan_credit_budget_exhausted"),
])
def test_zero_plan_limits_restrict_real_provider(field: str, reason: str) -> None:
    guard = _live_guard()
    provider = CountingRealProvider()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    plan = plan.model_copy(update={field: 0.0})
    engine = GenerationEngine(
        clock=FixedClock(NOW), storage=InMemoryArtifactStorage(), write_guard=guard,
    )
    with music_db_session() as session:
        result = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec, provider_adapter=provider,
        )
        assert list_generation_attempts(session, plan.plan_id) == []
    assert provider.calls == 0
    assert result.stopped_reason == reason and result.status is PlanStatus.FAILED
    assert [decision.reason for decision in guard.decisions] == [reason]


@pytest.mark.parametrize(
    ("receipt_present", "credit_limit", "reason"),
    [
        (True, 1.0, "plan_credit_budget_exhausted"),
        (False, 100.0, "plan_credit_usage_reconciliation_required"),
    ],
)
def test_prior_real_credit_exhaustion_or_unknown_usage_blocks_next_paid_call(
    receipt_present: bool, credit_limit: float, reason: str,
) -> None:
    """Previously accepted work keeps its plan's credit headroom unavailable.

    A resumed plan must apply the same rule without paying again. This is
    an in-process safety brake, not concurrent/estimated credit reservation.
    """
    class OptionalReceiptProvider(CountingRealProvider):
        def generate(self, request: GenerationRequest) -> GenerationResponse:
            result = super().generate(request)
            if not receipt_present and result.status is AttemptStatus.SUCCEEDED:
                return result.model_copy(update={"credit_receipt_ref": None})
            return result

    provider = OptionalReceiptProvider()
    guard = _live_guard()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    plan = plan.model_copy(update={"credit_limit": credit_limit})
    engine = GenerationEngine(
        clock=FixedClock(NOW), storage=InMemoryArtifactStorage(), write_guard=guard,
    )
    with music_db_session() as session:
        first = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec, provider_adapter=provider,
        )
        attempts = list_generation_attempts(session, plan.plan_id)
        assert len(attempts) == 1
        assert attempts[0].credit_basis == (
            "provider_reported" if receipt_present else "unknown"
        )
        assert attempts[0].actual_credits == (1.0 if receipt_present else None)
        assert first.status is PlanStatus.FAILED
        assert first.stopped_reason == reason
        assert len(first.candidates) == 1

        replay = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec, provider_adapter=provider,
        )
        assert replay.status is PlanStatus.FAILED
        assert replay.stopped_reason == reason
        assert len(list_generation_attempts(session, plan.plan_id)) == 1
    assert provider.calls == 1
    assert [d.reason for d in guard.decisions] == ["authorized", reason, reason]


@pytest.mark.parametrize(("guard", "reason"), [
    (ExternalWriteGuard(), "policy_dry_run"),
    (ExternalWriteGuard(ExecutionSettings(policies={GENERATE_CAPABILITY: ExecutionPolicy.LIVE})),
     "no_authorization"),
])
def test_every_other_refusal_also_stops_before_the_call(guard: ExternalWriteGuard,
                                                        reason: str) -> None:
    """Proves dry-run and a missing authorization each stop the plan before a real
    provider is called, with the guard's reason code."""
    provider = CountingRealProvider()
    result, attempts, _ = _run(guard, provider)
    assert provider.calls == 0
    assert result.stopped_reason == reason
    assert attempts == []


def test_an_authorized_live_call_executes_under_the_attempt_id() -> None:
    """Proves live policy plus a valid authorization is EXECUTE, keyed per attempt id."""
    provider = CountingRealProvider()
    guard = _live_guard()
    result, attempts, _ = _run(guard, provider)
    assert result.stopped_reason is None and len(result.candidates) == 2
    assert provider.calls == 2
    assert [(d.decision.value, d.reason, d.idempotency_key) for d in guard.decisions] == \
        [("execute", "authorized", a.attempt_id) for a in attempts]


def test_live_failure_without_job_id_or_no_charge_proof_blocks_replay() -> None:
    """A missing job ID after submission is not a confirmed free refusal."""
    class AmbiguousNoJob(CountingRealProvider):
        def generate(self, request: GenerationRequest) -> GenerationResponse:
            self.calls += 1
            return GenerationResponse(
                provider_job_id="", status=AttemptStatus.FAILED,
                error_message="response timed out after submission",
            )

    provider = AmbiguousNoJob()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = create_music_engine(static_pool=True)
    try:
        guard = _live_guard()
        with music_session(engine) as session:
            first = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=guard,
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            attempts = list_generation_attempts(session, plan.plan_id)
            assert len(attempts) == 1
            assert attempts[0].failure_code == "PROVIDER_OUTCOME_UNKNOWN"
            session.commit()
        assert first.status is PlanStatus.FAILED
        assert "provider_job_reconciliation_required" in first.errors
        assert provider.calls == 1

        fresh_guard = _live_guard()
        with music_session(engine) as session:
            replay = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=fresh_guard,
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            assert len(list_generation_attempts(session, plan.plan_id)) == 1
            session.rollback()
        assert "provider_job_reconciliation_required" in replay.errors
        assert provider.calls == 1
        assert fresh_guard.decisions == []
    finally:
        engine.dispose()


@pytest.mark.parametrize("change", [
    {"status": AttemptStatus.SUCCEEDED},
    {"provider_job_id": "some-job"},
    {"audio_data": b"RIFF"},
    {"cost_credits": 1.0},
    {"credit_receipt_ref": "receipt"},
])
def test_no_charge_confirmation_rejects_contradictory_provider_evidence(
    change: dict[str, object],
) -> None:
    """A confirmed pre-submission refusal cannot have a job or charge."""
    with pytest.raises(ValueError, match="confirmed_unsubmitted"):
        GenerationResponse.model_validate({
            "provider_job_id": "", "status": AttemptStatus.FAILED,
            "confirmed_unsubmitted": True, **change,
        })


def test_failed_live_job_refuses_automatic_retry() -> None:
    """A provider job ID on a failed call requires reconciliation."""
    class FailedWithJob(CountingRealProvider):
        def generate(self, request: GenerationRequest) -> GenerationResponse:
            self.calls += 1
            return GenerationResponse(
                provider_job_id="job-accepted",
                status=AttemptStatus.FAILED,
                error_message="outcome uncertain",
            )

    provider = FailedWithJob()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(
        clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
        write_guard=_live_guard(),
    )
    with music_db_session() as session:
        first = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec,
            provider_adapter=provider,
        )
        replay = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec,
            provider_adapter=provider,
        )
        assert len(list_generation_attempts(session, plan.plan_id)) == 1
    assert first.status is PlanStatus.FAILED
    assert replay.status is PlanStatus.FAILED
    assert "provider_job_reconciliation_required" in first.errors
    assert "provider_job_reconciliation_required" in replay.errors
    assert first.stopped_reason is None
    assert provider.calls == 1


@pytest.mark.parametrize("missing_job_id", ["", "   "])
def test_paid_success_with_audio_but_no_job_receipt_cannot_export_or_rebill(
    missing_job_id: str,
) -> None:
    """Usable audio is not a verified paid-provider origin without its job ID."""
    class AcceptedWithoutReceipt(CountingRealProvider):
        def generate(self, request: GenerationRequest) -> GenerationResponse:
            result = super().generate(request)
            return result.model_copy(update={"provider_job_id": missing_job_id})

    provider = AcceptedWithoutReceipt()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    db = create_music_engine(static_pool=True)
    try:
        with music_session(db) as session:
            first = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=_live_guard(),
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            attempts = list_generation_attempts(session, plan.plan_id)
            assert len(attempts) == 1
            assert attempts[0].status is AttemptStatus.FAILED
            assert attempts[0].provider_job_id == ""
            assert attempts[0].failure_code == "PROVIDER_ACCEPTED_JOB_ID_MISSING"
            session.commit()
        assert first.status is PlanStatus.FAILED
        assert first.candidates == [] and first.artifacts == []
        assert first.rights_snapshots == []
        assert "provider_job_reconciliation_required" in first.errors
        assert provider.calls == 1

        with music_session(db) as session:
            later_guard = _live_guard()
            replay = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=later_guard,
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            assert len(list_generation_attempts(session, plan.plan_id)) == 1
            session.rollback()
        assert replay.status is PlanStatus.FAILED
        assert "provider_job_reconciliation_required" in replay.errors
        assert provider.calls == 1
        assert later_guard.decisions == []
    finally:
        db.dispose()


@pytest.mark.parametrize("provider_job_id", ["", "accepted-but-output-missing"])
def test_paid_success_without_audio_cannot_be_rebilled_after_restart(
    provider_job_id: str,
) -> None:
    """Accepted paid output without audio stays unresolved even with no provider job ID."""
    class AcceptedWithoutAudio(CountingRealProvider):
        def generate(self, request: GenerationRequest) -> GenerationResponse:
            self.calls += 1
            return GenerationResponse(
                provider_job_id=provider_job_id,
                status=AttemptStatus.SUCCEEDED,
                audio_data=None,
            )

    provider = AcceptedWithoutAudio()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = create_music_engine(static_pool=True)
    try:
        with music_session(engine) as session:
            first = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=_live_guard(),
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            previous = list_generation_attempts(session, plan.plan_id)
            assert len(previous) == 1
            assert previous[0].status is AttemptStatus.FAILED
            assert previous[0].failure_code == "PROVIDER_ACCEPTED_OUTPUT_MISSING"
            assert previous[0].provider_job_id == provider_job_id
            session.commit()
        assert first.status is PlanStatus.FAILED
        assert "provider_job_reconciliation_required" in first.errors
        assert provider.calls == 1

        # Fresh guard and fresh session: persisted attempt evidence stops replay.
        with music_session(engine) as session:
            replay_guard = _live_guard()
            replay = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=replay_guard,
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            assert len(list_generation_attempts(session, plan.plan_id)) == 1
            session.rollback()
        assert replay.status is PlanStatus.FAILED
        assert "provider_job_reconciliation_required" in replay.errors
        assert provider.calls == 1
        assert replay_guard.decisions == []
    finally:
        engine.dispose()


@pytest.mark.parametrize("charge_evidence", [
    {
        "credit_basis": "provider_reported", "actual_credits": 1.0,
        "credit_receipt_ref": "bill-credit-1",
    },
    {
        "money_basis": "provider_reported", "actual_cost": 1.0,
        "cost_currency": "USD", "cost_receipt_ref": "invoice-1",
    },
    {"credit_basis": "legacy_unverified", "actual_credits": 0.5},
    {"money_basis": "legacy_unverified", "actual_cost": 0.5},
])
def test_failed_attempt_with_charge_evidence_and_no_job_id_blocks_paid_replay(
    charge_evidence: dict[str, Any],
) -> None:
    """An empty provider ID cannot erase a recorded charge or legacy uncertainty."""
    provider = CountingRealProvider()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    with music_db_session() as session:
        insert_generation_plan(session, plan)
        for variant in variants:
            insert_creative_variant(session, variant)
        insert_generation_attempt(session, GenerationAttempt(
            attempt_id="failed-but-billing-recorded",
            generation_plan_id=plan.plan_id,
            creative_variant_id=variants[0].variant_id,
            provider_id=provider.provider_id,
            model_id=provider.model_id,
            provider_job_id="",
            status=AttemptStatus.FAILED,
            request_hash="request", request_payload_hash="request",
            started_at=NOW, submitted_at=NOW, completed_at=NOW,
            **charge_evidence,
        ))
        guard = _live_guard()
        result = GenerationEngine(
            clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
            write_guard=guard,
        ).execute_plan(
            session, plan=plan, variants=variants, spec=spec,
            provider_adapter=provider,
        )
        assert len(list_generation_attempts(session, plan.plan_id)) == 1
    assert result.status is PlanStatus.FAILED
    assert "provider_job_reconciliation_required" in result.errors
    assert provider.calls == 0 and guard.decisions == []


@pytest.mark.parametrize("legacy_job_id", ["", "   "])
def test_historical_success_candidate_without_provider_job_id_requires_reconciliation(
    legacy_job_id: str,
) -> None:
    """An old candidate is not evidence that a REAL provider job ID existed.

    The historical successful attempt and candidate are committed in a prior
    session. Even a fresh permissive guard cannot purchase another variant
    while that provenance is unresolved.
    """
    provider = CountingRealProvider()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    db = create_music_engine(static_pool=True)
    try:
        with music_session(db) as session:
            insert_generation_plan(session, plan)
            for variant in variants:
                insert_creative_variant(session, variant)
            old_id = "legacy_paid_success"
            insert_generation_attempt(session, GenerationAttempt(
                attempt_id=old_id,
                generation_plan_id=plan.plan_id,
                creative_variant_id=variants[0].variant_id,
                provider_id=provider.provider_id,
                model_id=provider.model_id,
                provider_job_id=legacy_job_id,
                status=AttemptStatus.SUCCEEDED,
                request_hash="historical", request_payload_hash="historical",
                started_at=NOW, submitted_at=NOW, completed_at=NOW,
                actual_credits=1.0, credit_basis="provider_reported",
                credit_receipt_ref="historical-credit-receipt",
            ))
            insert_candidate(session, GeneratedCandidate(
                candidate_id="legacy_candidate",
                source_attempt_id=old_id,
                track_spec_id=plan.track_spec_id,
                experiment_id=plan.experiment_id,
                generation_plan_id=plan.plan_id,
                status=CandidateStatus.GENERATED,
                provider_id=provider.provider_id,
                model_id=provider.model_id,
                created_at=NOW, updated_at=NOW,
            ))
            session.commit()

        guard = _live_guard()
        with music_session(db) as session:
            replay = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=guard,
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            assert len(list_generation_attempts(session, plan.plan_id)) == 1
            session.rollback()

        assert replay.status is PlanStatus.FAILED
        assert "provider_job_reconciliation_required" in replay.errors
        assert provider.calls == 0
        assert guard.decisions == []
    finally:
        db.dispose()


@pytest.mark.parametrize(("status", "provider_job_id"), [
    (AttemptStatus.SUBMITTED, ""),
    (AttemptStatus.PROCESSING, ""),
    (AttemptStatus.CANCELLED, ""),
    (AttemptStatus.SUCCEEDED, ""),
    (AttemptStatus.SUCCEEDED, "job-from-provider"),
    (AttemptStatus.FAILED, "job-from-provider"),
])
def test_live_attempt_with_unreconciled_outcome_needs_reconciliation(
    status: AttemptStatus, provider_job_id: str,
) -> None:
    """No persisted job ID is not proof that a paid submission was never accepted."""
    provider = CountingRealProvider()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(
        clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
        write_guard=_live_guard(),
    )
    with music_db_session() as session:
        insert_generation_plan(session, plan)
        for variant in variants:
            insert_creative_variant(session, variant)
        insert_generation_attempt(session, GenerationAttempt(
            attempt_id="att-accepted-incomplete",
            generation_plan_id=plan.plan_id,
            creative_variant_id=variants[0].variant_id,
            provider_id=provider.provider_id, model_id=provider.model_id,
            provider_job_id=provider_job_id,
            status=status,
            request_hash="request", request_payload_hash="request",
            started_at=NOW, submitted_at=NOW,
            completed_at=NOW if status in {
                AttemptStatus.SUCCEEDED, AttemptStatus.FAILED, AttemptStatus.CANCELLED,
            } else None,
        ))
        result = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec,
            provider_adapter=provider,
        )
        assert len(list_generation_attempts(session, plan.plan_id)) == 1
        replay = engine.execute_plan(
            session, plan=plan, variants=variants, spec=spec,
            provider_adapter=provider,
        )
        assert len(list_generation_attempts(session, plan.plan_id)) == 1

    assert result.status is PlanStatus.FAILED
    assert replay.status is PlanStatus.FAILED
    assert "provider_job_reconciliation_required" in result.errors
    assert "provider_job_reconciliation_required" in replay.errors
    assert provider.calls == 0
    assert engine.write_guard.decisions == []


def test_committed_submitted_attempt_without_job_id_blocks_new_paid_call() -> None:
    """A new session/guard cannot interpret a persisted SUBMITTED row as no charge."""
    engine = create_music_engine(static_pool=True)
    try:
        spec = adapt_track_spec(_spec())
        plan, variants = plan_generation(spec, created_at=NOW)
        provider = CountingRealProvider()
        with music_session(engine) as session:
            insert_generation_plan(session, plan)
            for variant in variants:
                insert_creative_variant(session, variant)
            insert_generation_attempt(session, GenerationAttempt(
                attempt_id="submitted-without-provider-receipt",
                generation_plan_id=plan.plan_id,
                creative_variant_id=variants[0].variant_id,
                provider_id=provider.provider_id, model_id=provider.model_id,
                provider_job_id="", status=AttemptStatus.SUBMITTED,
                request_hash="submitted", request_payload_hash="submitted",
                started_at=NOW, submitted_at=NOW,
            ))
            session.commit()

        # Simulate another process loading the durable music data with a
        # newly constructed guard that otherwise authorizes all paid calls.
        guard = _live_guard()
        with music_session(engine) as session:
            result = GenerationEngine(
                clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                write_guard=guard,
            ).execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )
            assert len(list_generation_attempts(session, plan.plan_id)) == 1
            session.rollback()

        assert result.status is PlanStatus.FAILED
        assert "provider_job_reconciliation_required" in result.errors
        assert provider.calls == 0
        assert guard.decisions == []
    finally:
        engine.dispose()


def test_the_mock_provider_simulates_even_under_live_policy() -> None:
    """Proves a ``ProviderMode.MOCK`` provider is never a paid write: the guard answers
    SIMULATE."""
    guard = _live_guard()
    provider = CountingMockProvider()
    result, _, _ = _run(guard, provider)
    assert provider.calls == 2 and len(result.candidates) == 2
    assert {d.decision.value for d in guard.decisions} == {"simulate"}


def test_re_executing_a_plan_never_pays_twice() -> None:
    """Proves a second run of a completed plan reuses its candidates and calls nothing."""
    provider = CountingRealProvider()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                              write_guard=_live_guard())
    with music_db_session() as session:
        first = engine.execute_plan(session, plan=plan, variants=variants, spec=spec,
                                    provider_adapter=provider)
        second = engine.execute_plan(session, plan=plan, variants=variants, spec=spec,
                                     provider_adapter=provider)
    assert provider.calls == 2
    assert [c.candidate_id for c in second.candidates] == \
        [c.candidate_id for c in first.candidates]


def test_engine_refuses_stale_plan_budget_and_variant_before_real_write() -> None:
    """A direct engine caller cannot swap a persisted budget or creative treatment."""
    provider = CountingRealProvider()
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(
        clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
        write_guard=_live_guard(),
    )
    with music_db_session() as session:
        insert_generation_plan(session, plan)
        for original_variant in variants:
            insert_creative_variant(session, original_variant)

        altered_plan = plan.model_copy(update={"credit_limit": plan.credit_limit + 100.0})
        with pytest.raises(GenerationPlanSpecMismatch, match="persisted generation plan"):
            engine.execute_plan(
                session, plan=altered_plan, variants=variants, spec=spec,
                provider_adapter=provider,
            )

        with pytest.raises(GenerationPlanSpecMismatch, match="creative variant set"):
            engine.execute_plan(
                session, plan=plan, variants=variants[:1], spec=spec,
                provider_adapter=provider,
            )

        modified = variants[0].model_copy(update={"prompt_delta": {"extra_instruction": "swap"}})
        with pytest.raises(GenerationPlanSpecMismatch, match="creative variant"):
            engine.execute_plan(
                session, plan=plan, variants=[modified, *variants[1:]], spec=spec,
                provider_adapter=provider,
            )

        changed_wire = {
            **spec.raw_spec,
            "bounded_preferences": {**spec.raw_spec["bounded_preferences"], "bpm": 91},
        }
        changed_spec = adapt_track_spec(changed_wire)
        with pytest.raises(GenerationPlanSpecMismatch, match="C3 track spec"):
            engine.execute_plan(
                session, plan=plan, variants=variants, spec=changed_spec,
                provider_adapter=provider,
            )

        stored_plan = get_generation_plan(session, plan.plan_id)
        assert stored_plan is not None
        assert stored_plan.status is PlanStatus.PLANNED
        assert list_generation_attempts(session, plan.plan_id) == []
    assert provider.calls == 0


# -- the HTTP surface --------------------------------------------------------------------


def _client(*, default_provider: str = "mock",
            guard: ExternalWriteGuard | None = None) -> TestClient:
    from music_factory.storage.artifacts import MinioArtifactStorage

    from tests.support.fake_minio import FakeMinio

    platform = load_settings(env=dict(ENV))
    settings = load_music_factory_settings(platform=platform, default_provider=default_provider)
    engine = create_music_engine(static_pool=True)
    storage = MinioArtifactStorage(platform, client=FakeMinio())  # type: ignore[arg-type]
    app = create_app(session_factory=lambda: music_session(engine), settings=settings,
                     storage=storage, write_guard=guard or ExternalWriteGuard(),
                     clock=FixedClock(NOW))
    return TestClient(app)


def test_api_rejects_disallowed_real_provider_with_guard_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P4 cannot spend under a real provider excluded by P3's C3 brief."""
    def unreachable(self: ElevenLabsAdapter, request: GenerationRequest) -> GenerationResponse:
        raise AssertionError("disallowed real provider must never be called")

    monkeypatch.setattr(ElevenLabsAdapter, "generate", unreachable)
    client = _client(default_provider="elevenlabs", guard=_live_guard())
    spec = _spec(provider_policy={"allowed_providers": ["mock"]})
    plan = client.post("/music/plans", json=spec, headers=HEADERS)
    assert plan.status_code == 200
    plan_id = plan.json()["plan_id"]
    refused = client.post(
        f"/music/plans/{plan_id}/execute", json=spec, headers=HEADERS,
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "external_write_deny"
    assert refused.json()["detail"]["reason"] == "plan_provider_not_allowed"
    persisted = client.get(f"/music/plans/{plan_id}", headers=HEADERS)
    assert persisted.status_code == 200
    assert persisted.json()["plan"]["status"] == "failed"


def test_api_refuses_an_unauthorized_real_call_with_409_and_never_calls(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Proves the API maps a guard refusal to 409 in the platform convention shared with
    P7/P8 (``external_write_<decision>``, "music.generate not performed: <reason>"), and
    that the real adapter's ``generate`` is never reached."""
    def unreachable(self: ElevenLabsAdapter, request: GenerationRequest) -> GenerationResponse:
        raise AssertionError("the real provider must not be called")

    monkeypatch.setattr(ElevenLabsAdapter, "generate", unreachable)
    unauthorized = ExternalWriteGuard(
        ExecutionSettings(policies={GENERATE_CAPABILITY: ExecutionPolicy.LIVE}))
    client = _client(default_provider="elevenlabs", guard=unauthorized)
    plan = client.post("/music/plans", json=_spec(), headers=HEADERS).json()
    resp = client.post(f"/music/plans/{plan['plan_id']}/execute", json=_spec(), headers=HEADERS)
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "external_write_deny"
    assert detail["message"] == "music.generate not performed: no_authorization"
    assert detail["reason"] == "no_authorization"
    assert detail["decision"] == "deny"
    assert [w["reason"] for w in detail["external_writes"]] == ["no_authorization"]
    stored =client.get(f"/music/plans/{plan['plan_id']}", headers=HEADERS).json()
    assert stored["plan"]["status"] == "failed"

    dry = _client(default_provider="elevenlabs")  # no configured policy: dry-run
    plan = dry.post("/music/plans", json=_spec(), headers=HEADERS).json()
    resp = dry.post(f"/music/plans/{plan['plan_id']}/execute", json=_spec(), headers=HEADERS)
    assert resp.status_code == 409
    assert resp.json()["detail"]["reason"] == "policy_dry_run"



def test_real_music_mode_needs_an_owner_inbox_and_never_automated_suno() -> None:
    assert default_provider_for(ExecutionSettings()) == "mock"
    with pytest.raises(ValueError, match="needs an owner inbox"):
        default_provider_for(ExecutionSettings(provider_modes={"music": ProviderMode.REAL}))
    assert default_provider_for(
        ExecutionSettings(provider_modes={"youtube": ProviderMode.REAL})) == "mock"


@pytest.mark.parametrize(("granted", "reason"), [
    (False, "no_authorization"),
    (True, "authorization_expired"),
])
def test_service_guard_reads_the_owner_grants_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, granted: bool, reason: str,
) -> None:
    """Without an injected guard the service loads ``PLM_WRITE_AUTHORIZATIONS_FILE``: a grant
    in the file (here already expired) moves the refusal from the missing authorization on
    to its expiry."""
    def unreachable(self: ElevenLabsAdapter, request: GenerationRequest) -> GenerationResponse:
        raise AssertionError("the real provider must not be called")

    monkeypatch.setattr(ElevenLabsAdapter, "generate", unreachable)
    grants = tmp_path / "grants.json"
    grants.write_text(json.dumps([{
        "capability": "music.generate", "granted_by": "owner",
        "granted_at": "2026-10-15T00:00:00+00:00", "expires_at": "2026-10-15T06:00:00+00:00",
    }] if granted else []), encoding="utf-8")
    monkeypatch.setenv("PLM_WRITE_AUTHORIZATIONS_FILE", str(grants))

    from music_factory.storage.artifacts import MinioArtifactStorage

    from tests.support.fake_minio import FakeMinio

    platform = load_settings(env=dict(ENV))
    engine = create_music_engine(static_pool=True)
    app = create_app(
        session_factory=lambda: music_session(engine),
        settings=load_music_factory_settings(platform=platform, default_provider="elevenlabs"),
        storage=MinioArtifactStorage(platform, client=FakeMinio()),  # type: ignore[arg-type]
        execution=ExecutionSettings(provider_modes={"music": ProviderMode.REAL},
                                    policies={"music.generate": ExecutionPolicy.LIVE}),
        clock=FixedClock(NOW),
    )
    client = TestClient(app)
    plan = client.post("/music/plans", json=_spec(), headers=HEADERS).json()
    resp = client.post(f"/music/plans/{plan['plan_id']}/execute", json=_spec(), headers=HEADERS)
    assert resp.status_code == 409
    assert resp.json()["detail"]["reason"] == reason

def test_api_replays_plan_execute_and_export_by_idempotency_key() -> None:
    """Proves a retried plan / execute / export with the same key returns the first answer
    (no duplicate insert, no second generation), and the same key with another body is
    409 ``idempotency_key_reused``."""
    client = _client()
    spec = _spec()

    def keyed(key: str) -> dict[str, str]:
        return {**HEADERS, "Idempotency-Key": key}

    plan = client.post("/music/plans", json=spec, headers=keyed("plan-1"))
    plan_again = client.post("/music/plans", json=spec, headers=keyed("plan-1"))
    assert plan.status_code == plan_again.status_code == 200
    assert plan.json() == plan_again.json()

    reused = client.post("/music/plans", json=_spec("trk_guard_02"), headers=keyed("plan-1"))
    assert reused.status_code == 409
    assert reused.json()["detail"]["code"] == "idempotency_key_reused"

    url = f"/music/plans/{plan.json()['plan_id']}/execute"
    run = client.post(url, json=spec, headers=keyed("exec-1"))
    run_again = client.post(url, json=spec, headers=keyed("exec-1"))
    assert run.status_code == run_again.status_code == 200
    assert run.json() == run_again.json()
    receipts = run.json()["external_writes"]
    assert [(w["capability"], w["decision"], w["reason"]) for w in receipts] == \
        [("music.generate", "simulate", "mock_provider")] * 2
    attempts = client.get(
        f"/music/candidates/{run.json()['candidates'][0]['candidate_id']}/attempts",
        headers=HEADERS).json()
    assert len(attempts) == run.json()["attempts_count"] == 2

    candidate_id = run.json()["candidates"][0]["candidate_id"]
    export_url = f"/music/candidates/{candidate_id}/export-to-p5"
    exported = client.post(export_url, headers=keyed("export-1"))
    exported_again = client.post(export_url, headers=keyed("export-1"))
    assert exported.status_code == exported_again.status_code == 200
    assert exported.json() == exported_again.json()
