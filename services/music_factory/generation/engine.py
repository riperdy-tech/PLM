"""Durable music generation engine coordinating attempts, variants, and candidates (§4.4, §65, §111).

**Paid calls go through the write guard (R5).** Every provider ``generate`` call is an
external write: before it, :meth:`ExternalWriteGuard.authorize_external_write` decides it
under capability ``music.generate`` with the attempt id as the idempotency key and no
caller price (the ledger's rate card prices it, or refuses it as unpriced). Only
``SIMULATE`` (a ``ProviderMode.MOCK`` provider, no budget needed) and ``EXECUTE`` (live,
authorized, budget reserved) call the provider. Anything else stops the plan before the
call, with the guard's reason code in :attr:`GenerationEngineResult.stopped_reason`. After
an ``EXECUTE`` call the reservation is settled: committed at the reserved estimate when
the provider accepted a job (it reports credits, not money), released only on an
explicitly confirmed pre-submission refusal. A call that raises or has an ambiguous
outcome is left reserved until independently reconciled. Accepted audio without a
verified REAL-provider job ID cannot become an exportable candidate.

**Re-execution is resumable.** Running a plan again never pays twice for a variant that
already succeeded: its stored candidate is reused, attempt numbering continues after the
stored attempts, and the plan's attempt budget counts them.

**An adapter can wait for input (D10).** An adapter with ``awaiting_audio`` (the owner's
Suno imports) is asked first what every variant still to run is missing; while anything is,
no attempt is made, no guard is asked, and the result lists it in ``awaiting_audio``. Its
``write_capability`` replaces ``music.generate`` in the guard. One that declares
``costs_nothing`` is not braked by prior credit use, is not journaled as a paid call, and
runs in one transaction (see :meth:`GenerationEngine.execute_plan`).

**A paid call stays on record (B03/B04).** With a ``checkpoint`` (the API and CLI pass the
session's commit), a REAL call's SUBMITTED attempt is made durable before the call and its
outcome, with the provider job ID, right after it. A later failure in the same request can
then roll back only unpaid work, never the evidence that a paid request was sent.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from plm_contracts import ProviderMode
from plm_platform.clock import Clock, stable_seed
from plm_platform.exceptions import ExceptionQueue
from plm_platform.execution import ExternalWriteGuard, GuardDecision, provider_mode_of
from sqlalchemy.orm import Session

from ..domain.enums import (
    ArtifactType,
    AttemptStatus,
    AttemptType,
    CandidateStatus,
    CostType,
    PlanStatus,
)
from ..domain.ids import candidate_id, rights_snapshot_id
from ..domain.models import (
    AudioArtifact,
    CostRecord,
    CreativeVariant,
    GeneratedCandidate,
    GenerationAttempt,
    GenerationPlan,
    GenerationRequest,
    RightsSnapshot,
)
from ..ingestion.p3_adapter import AdaptedTrackSpec
from ..providers.adapters import get_provider_adapter
from ..providers.protocol import MusicProviderProtocol
from ..storage.artifacts import (
    ArtifactStorageProtocol,
    create_audio_artifact,
    probe_audio_bytes,
)
from ..storage.repositories import (
    artifact_sha256_index,
    insert_audio_artifact,
    insert_candidate,
    insert_cost_record,
    insert_creative_variant,
    insert_generation_attempt,
    insert_generation_plan,
    insert_rights_snapshot,
    list_candidates_by_track,
    list_generation_attempts,
    settle_generation_attempt,
    update_plan_status,
)
from .prompts import ProtectedArtistPromptRefused, build_generation_prompt

__all__ = [
    "GENERATE_CAPABILITY", "GenerationEngine", "GenerationEngineResult",
    "GenerationPlanSpecMismatch", "SongFeatureRecorder",
]

GENERATE_CAPABILITY = "music.generate"
"""The write-guard capability of one paid provider generation call."""

logger = logging.getLogger(__name__)


class SongFeatureRecorder(Protocol):
    """Stores the measured features of a song P4 has just stored (see
    :func:`media_factory.storage.song_features.record_song_features`)."""

    def __call__(self, session: Session, audio: bytes, *, now: datetime) -> object: ...


_ACCEPTED_OUTPUT_MISSING_FAILURE = "PROVIDER_ACCEPTED_OUTPUT_MISSING"
_ACCEPTED_JOB_ID_MISSING_FAILURE = "PROVIDER_ACCEPTED_JOB_ID_MISSING"
_UNKNOWN_SUBMISSION_FAILURE = "PROVIDER_OUTCOME_UNKNOWN"
_CONFIRMED_NO_SUBMISSION_FAILURE = "PROVIDER_CONFIRMED_NO_SUBMISSION"


class GenerationPlanSpecMismatch(ValueError):
    """The plan, persisted plan or C3 execution brief disagree before any paid call."""


class GenerationProviderNotAllowed(GenerationPlanSpecMismatch):
    """A selected provider was not authorized by the persisted C3 provider policy."""


def _record_outcome(session: Session, attempt: GenerationAttempt,
                    checkpoint: Callable[[], None] | None) -> None:
    """Store an attempt's outcome; a journaled paid call settles its SUBMITTED row durably."""
    if checkpoint is None:
        insert_generation_attempt(session, attempt)
        return
    try:
        settle_generation_attempt(session, attempt)
        checkpoint()
    except Exception as exc:
        # The durable row still says SUBMITTED; keep the provider's job ID in
        # the error so reconciliation has something to look up.
        exc.add_note(f"paid attempt {attempt.attempt_id} left SUBMITTED; provider job "
                     f"id {attempt.provider_job_id!r} was not stored")
        raise


def _request(plan: GenerationPlan, spec: AdaptedTrackSpec, prompt_obj: Any,
             adapter: MusicProviderProtocol, *, seed: int,
             variant_code: str, replacement: int = 0) -> GenerationRequest:
    """The provider request for one variant's prompt."""
    return GenerationRequest(
        plan_id=plan.plan_id,
        variant_code=variant_code,
        replacement=replacement,
        duration_min_seconds=spec.duration_range.min_seconds,
        duration_max_seconds=spec.duration_range.max_seconds,
        experiment_id=plan.experiment_id,
        track_spec_id=plan.track_spec_id,
        prompt=prompt_obj.prompt,
        negative_prompt=prompt_obj.negative_prompt,
        duration_seconds=spec.requested_duration,
        bpm=prompt_obj.effective_bpm,
        vocal_mode=spec.vocal_mode,
        language=spec.language,
        genre=prompt_obj.effective_genre,
        style_tags=prompt_obj.style_tags,
        seed=seed,
        provider_id=adapter.provider_id,
        model_id=adapter.model_id,
    )


def _prior_paid_credit_refusal(
    attempts: list[GenerationAttempt], credit_limit: float,
) -> str | None:
    """Conservatively inspect paid-plan usage before another real provider call.

    A completed paid attempt without a referenced usage amount is not zero.
    Known usage at or above the plan ceiling cannot buy more. This is only
    a safety brake: it does NOT reserve estimated credits for the next job,
    serialize concurrent plan executions, or enforce the money ceiling.
    """
    used = Decimal(0)
    for attempt in attempts:
        if attempt.status is not AttemptStatus.SUCCEEDED:
            continue
        if attempt.credit_basis == "mock_simulated":
            continue
        if (attempt.credit_basis != "provider_reported"
                or attempt.actual_credits is None
                or not attempt.credit_receipt_ref):
            return "plan_credit_usage_reconciliation_required"
        used += Decimal(str(attempt.actual_credits))
    if used >= Decimal(str(credit_limit)):
        return "plan_credit_budget_exhausted"
    return None


@dataclass
class GenerationEngineResult:
    """Outcome of running a generation plan."""

    plan_id: str
    status: PlanStatus
    candidates: list[GeneratedCandidate] = field(default_factory=list)
    attempts: list[GenerationAttempt] = field(default_factory=list)
    artifacts: list[AudioArtifact] = field(default_factory=list)
    rights_snapshots: list[RightsSnapshot] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stopped_reason: str | None = None
    """The write guard's reason code when it stopped the plan before a provider call."""
    stopped_decision: GuardDecision | None = None
    write_decisions: list[GuardDecision] = field(default_factory=list)
    """Every write-guard decision this run made, one per provider call considered."""
    awaiting_audio: list[str] = field(default_factory=list)
    """What an input-waiting adapter still needs; non-empty means nothing was attempted."""
    refusal_codes: list[str] = field(default_factory=list)
    """The P29 reason codes when policy refused the plan; a FAILED plan without them
    failed for a platform reason (a provider job to reconcile, a target not met)."""


class GenerationEngine:
    """Executes music generation plans durably with fail-closed provenance."""

    def __init__(
        self,
        *,
        clock: Clock,
        storage: ArtifactStorageProtocol,
        default_provider_id: str = "mock",
        write_guard: ExternalWriteGuard | None = None,
        song_features: SongFeatureRecorder | None = None,
    ) -> None:
        # ``storage`` is required (R4): an engine never invents a default store, so a
        # configured service cannot silently keep artifacts in memory.
        self.clock = clock
        self.storage = storage
        self.default_provider_id = default_provider_id
        # Variety plan 1.3: measures each stored song once; never fails the import.
        self.song_features = song_features
        # Without a configured guard every capability is DRY_RUN with no budget: a mock
        # provider simulates; a real one is never called.
        self.write_guard = write_guard or ExternalWriteGuard()

    def _refused(
        self,
        session: Session,
        plan: GenerationPlan,
        refusal: ProtectedArtistPromptRefused,
        *,
        attempts: list[GenerationAttempt],
        candidates: list[GeneratedCandidate],
        artifacts: list[AudioArtifact],
        rights_snapshots: list[RightsSnapshot],
        errors: list[str],
    ) -> GenerationEngineResult:
        """P29: a protected-artist or impersonation prompt is a hard stop. Nothing reaches
        a provider; the plan ends FAILED and each reason opens a hold on the plan, which
        only the policy's external process can close."""
        now = self.clock.now()
        queue = ExceptionQueue()
        for code in refusal.reason_codes:
            queue.raise_exception(
                session, origin_phase="P4", subject_ref=f"music.generation_plan/{plan.plan_id}",
                reason_code=code, raised_by="music_factory.generation", now=now,
                details={"hits": [h.term_id for h in refusal.hits],
                         "policy_version": refusal.policy_version},
            )
        update_plan_status(session, plan.plan_id, PlanStatus.FAILED, finished_at=now)
        session.flush()
        return GenerationEngineResult(
            plan_id=plan.plan_id, status=PlanStatus.FAILED, candidates=candidates,
            attempts=attempts, artifacts=artifacts, rights_snapshots=rights_snapshots,
            errors=[*errors, str(refusal)], refusal_codes=list(refusal.reason_codes),
        )

    def execute_plan(
        self,
        session: Session,
        *,
        plan: GenerationPlan,
        variants: list[CreativeVariant],
        spec: AdaptedTrackSpec,
        provider_adapter: MusicProviderProtocol | None = None,
        max_retries_per_variant: int = 1,
        checkpoint: Callable[[], None] | None = None,
    ) -> GenerationEngineResult:
        """Run generation loop across all variants within plan constraints.

        ``checkpoint`` commits the caller's session. When given, every REAL (paid)
        call is bracketed by durable records; without it the run stays one
        all-or-nothing transaction, as for in-process callers and mock providers.

        An adapter with ``costs_nothing`` (the owner's imports) is never bracketed: its
        run is one transaction, committed once at the end, so the plan row stays locked
        and a concurrent run of the same plan waits for it instead of importing again.
        Its guard reservations are committed after that commit and released if the run
        raises, so a crashed import is imported again under the same attempt id.
        """
        pending: list[GuardDecision] = []
        try:
            return self._execute_plan(
                session, plan=plan, variants=variants, spec=spec,
                provider_adapter=provider_adapter,
                max_retries_per_variant=max_retries_per_variant,
                checkpoint=checkpoint, pending_imports=pending,
            )
        except BaseException:
            for decision in pending:
                self.write_guard.settle_external_write(
                    decision, performed=False, reason="import_not_stored",
                )
            raise

    def _execute_plan(
        self,
        session: Session,
        *,
        plan: GenerationPlan,
        variants: list[CreativeVariant],
        spec: AdaptedTrackSpec,
        provider_adapter: MusicProviderProtocol | None,
        max_retries_per_variant: int,
        checkpoint: Callable[[], None] | None,
        pending_imports: list[GuardDecision],
    ) -> GenerationEngineResult:
        now = self.clock.now()
        from ..storage.repositories import get_generation_plan, list_creative_variants

        # The caller cannot substitute a new brief under an existing plan ID:
        # the generated audio would then be mislabeled with the old C3 lineage,
        # rights and budget. Refuse before writing plan status or calling a provider.
        if (
            plan.track_spec_wire is None
            or plan.track_spec_wire != spec.raw_spec
            or plan.track_spec_id != spec.track_spec_id
            or plan.experiment_id != spec.experiment_id
            or plan.lineage != spec.lineage
        ):
            raise GenerationPlanSpecMismatch("plan and execution C3 track spec differ")
        stored_plan = get_generation_plan(session, plan.plan_id)
        if stored_plan is not None and any(
            getattr(stored_plan, name) != getattr(plan, name)
            for name in (
                "track_spec_wire", "track_spec_id", "experiment_id", "lineage",
                "candidate_target", "max_attempts", "budget_limit", "credit_limit",
                "policy_version",
            )
        ):
            raise GenerationPlanSpecMismatch("persisted generation plan differs from execution")
        existing_variants = {
            variant.variant_id: variant
            for variant in list_creative_variants(session, plan.plan_id)
        }
        if stored_plan is not None and (
            len(variants) != len(existing_variants)
            or {variant.variant_id for variant in variants} != set(existing_variants)
        ):
            raise GenerationPlanSpecMismatch("creative variant set differs from persisted plan")
        for variant in variants:
            if (
                variant.generation_plan_id != plan.plan_id
                or (stored_plan is not None and variant.variant_id not in existing_variants)
                or (
                    variant.variant_id in existing_variants
                    and existing_variants[variant.variant_id] != variant
                )
            ):
                raise GenerationPlanSpecMismatch("creative variant differs from persisted plan")
        if stored_plan is None:
            insert_generation_plan(session, plan)
        update_plan_status(session, plan.plan_id, PlanStatus.RUNNING, started_at=now)

        for variant in variants:
            if variant.variant_id not in existing_variants:
                insert_creative_variant(session, variant)

        adapter = provider_adapter or get_provider_adapter(self.default_provider_id)
        candidates: list[GeneratedCandidate] = []
        attempts: list[GenerationAttempt] = []
        artifacts: list[AudioArtifact] = []
        rights_snapshots: list[RightsSnapshot] = []
        errors: list[str] = []
        stopped: GuardDecision | None = None
        decisions: list[GuardDecision] = []

        # Resume: what a previous run of this plan already did is kept, never redone.
        stored_attempts = list_generation_attempts(session, plan.plan_id)
        stored_candidates = {
            c.source_attempt_id: c
            for c in list_candidates_by_track(session, plan.track_spec_id)
            if c.generation_plan_id == plan.plan_id
        }
        capability = getattr(adapter, "write_capability", GENERATE_CAPABILITY)
        # Only an adapter that says so is free; no capability is assumed to cost nothing.
        free = bool(getattr(adapter, "costs_nothing", False))
        # An owner-made song P5 rejected and the owner replaces (candidate REJECTED,
        # review 2026-11-26 #47) is no longer the variant's song: its attempt is set
        # aside like an abandoned import and the variant is asked for again, as the
        # variant's next replacement file. Never for a paid provider: that would re-buy.
        replaced = {aid: c for aid, c in stored_candidates.items()
                    if free and c.status is CandidateStatus.REJECTED}
        for aid in replaced:
            del stored_candidates[aid]
        replacements: dict[str, int] = {}
        for a in stored_attempts:
            if a.attempt_id in replaced:
                replacements[a.creative_variant_id] = (
                    replacements.get(a.creative_variant_id, 0) + 1)
        # An import re-reads the owner's file from the inbox and spends nothing through
        # PLM. One stored without its candidate (before 2026-11-02 an import's attempt
        # was committed ahead of it) is abandoned, not a paid job to reconcile: it is
        # imported again without using up a retry. So is a failed import of an earlier
        # run (refused before anything was stored: the file was unreadable): once the
        # owner fixes the file, the next run tries it again with fresh retries.
        abandoned = {
            a.attempt_id for a in stored_attempts
            if free and a.attempt_id not in stored_candidates
            and (a.status is not AttemptStatus.FAILED
                 or a.failure_code == _CONFIRMED_NO_SUBMISSION_FAILURE)
        }
        total_attempts = len(stored_attempts) - len(abandoned)
        candidate_count = 0
        # A live provider may have accepted/charged a job even without a
        # persisted provider_job_id (crash after submit, before the receipt).
        # SUBMITTED/PROCESSING/CANCELLED therefore remain unresolved until
        # independently reconciled; absence of a job ID does not prove
        # a no-charge outcome. A SUCCEEDED attempt without a real job ID
        # remains unverified even if an older code path created a candidate;
        # a missing candidate is also incomplete. A FAILED response is retryable
        # only without a job ID, accepted-outcome marker, or recorded charge evidence.
        # Mocks remain retryable; no account invoice is inferred here.
        unresolved_live_job = provider_mode_of(adapter) is ProviderMode.REAL and any(
            a.status in {
                AttemptStatus.SUBMITTED, AttemptStatus.PROCESSING, AttemptStatus.CANCELLED,
            }
            or (a.status is AttemptStatus.SUCCEEDED and (
                not a.provider_job_id.strip()
                or a.attempt_id not in stored_candidates
            ))
            or (a.status is AttemptStatus.FAILED and (
                a.failure_code != _CONFIRMED_NO_SUBMISSION_FAILURE
                or bool(a.provider_job_id)
                or a.credit_basis in {"provider_reported", "legacy_unverified"}
                or a.money_basis in {"provider_reported", "legacy_unverified"}
            ))
            for a in stored_attempts if a.attempt_id not in abandoned
        )
        if unresolved_live_job:
            errors.append("provider_job_reconciliation_required")

        awaiting_audio = getattr(adapter, "awaiting_audio", None)
        if awaiting_audio is not None and not unresolved_live_job:
            pending = [
                v for v in variants
                if not any(a.creative_variant_id == v.variant_id
                           and a.status is AttemptStatus.SUCCEEDED
                           and a.attempt_id in stored_candidates for a in stored_attempts)
            ][:max(plan.candidate_target - len(stored_candidates), 0)]
            try:
                requests = [
                    _request(plan, spec, build_generation_prompt(
                        spec, variant_delta=v.prompt_delta), adapter, seed=0,
                        variant_code=v.variant_code,
                        replacement=replacements.get(v.variant_id, 0))
                    for v in pending
                ]
            except ProtectedArtistPromptRefused:
                requests = []  # the loop below refuses the plan
            # Audio already stored (any plan) is not a new song: saved twice, it waits.
            missing = awaiting_audio(requests, imported=artifact_sha256_index(session))
            if missing:
                return GenerationEngineResult(
                    plan_id=plan.plan_id, status=PlanStatus.RUNNING,
                    errors=[*errors, "manual_audio_awaited"], awaiting_audio=missing,
                )

        for var_idx, variant in enumerate(variants):
            if (candidate_count >= plan.candidate_target
                    or stopped is not None or unresolved_live_job):
                break
            earlier = sorted(
                (a for a in stored_attempts if a.creative_variant_id == variant.variant_id),
                key=lambda a: (a.started_at, a.attempt_id),
            )
            done = next((stored_candidates[a.attempt_id] for a in earlier
                         if a.status == AttemptStatus.SUCCEEDED
                         and a.attempt_id in stored_candidates), None)
            if done is not None:
                candidates.append(done)
                candidate_count += 1
                continue

            try:
                prompt_obj = build_generation_prompt(spec, variant_delta=variant.prompt_delta)
            except ProtectedArtistPromptRefused as refusal:
                return self._refused(session, plan, refusal, attempts=attempts,
                                     candidates=candidates, artifacts=artifacts,
                                     rights_snapshots=rights_snapshots, errors=errors)
            retry_count = len(earlier)
            # Attempt ids keep counting past abandoned imports; the retry bound does not.
            skipped = sum(a.attempt_id in abandoned for a in earlier)
            transport_parent: str | None = earlier[-1].attempt_id if earlier else None
            base_seed = stable_seed("p4.generation", spec.track_spec_id, variant.variant_code)

            while (retry_count - skipped <= max_retries_per_variant
                   and total_attempts < plan.max_attempts):
                total_attempts += 1
                att_id = f"gen_att_{plan.plan_id}_{variant.variant_code}_{retry_count}"
                attempt_type = AttemptType.INITIAL if retry_count == 0 else AttemptType.RETRY

                current_seed = base_seed + retry_count
                req_dict: dict[str, Any] = {
                    "prompt": prompt_obj.prompt,
                    "seed": current_seed,
                    "duration_seconds": spec.requested_duration,
                }
                req_hash = hashlib.sha256(str(req_dict).encode("utf-8")).hexdigest()

                attempt = GenerationAttempt(
                    attempt_id=att_id,
                    generation_plan_id=plan.plan_id,
                    creative_variant_id=variant.variant_id,
                    provider_id=adapter.provider_id,
                    model_id=adapter.model_id,
                    provider_job_id="",
                    attempt_type=attempt_type,
                    transport_retry_of=transport_parent,
                    request_hash=req_hash,
                    request_payload_hash=req_hash,
                    status=AttemptStatus.SUBMITTED,
                    started_at=self.clock.now(),
                    submitted_at=self.clock.now(),
                )

                gen_req = _request(plan, spec, prompt_obj, adapter, seed=current_seed,
                                   variant_code=variant.variant_code,
                                   replacement=replacements.get(variant.variant_id, 0))

                mode = provider_mode_of(adapter)
                # The global ledger does not enforce this plan's own ceilings.
                # A zero allowance, prior verified credit exhaustion, or
                # unpriced prior paid credit usage must stop future paid calls.
                # Remaining positive headroom alone is NOT an authorization:
                # per-call estimates, concurrency-safe plan reservations and
                # currency-aware money limits still require B03 completion.
                plan_refusal = None
                if mode is ProviderMode.REAL:
                    # C3's live-provider allowlist controls real external writes.
                    # Explicit MOCK is a simulation, not a claim that this
                    # mock provider was commercially permitted by P3. It must
                    # preserve mock provenance and never reserve paid budget.
                    if adapter.provider_id not in spec.allowed_providers:
                        plan_refusal = "plan_provider_not_allowed"
                    elif plan.budget_limit <= 0:
                        plan_refusal = "plan_money_budget_exhausted"
                    elif plan.credit_limit <= 0:
                        plan_refusal = "plan_credit_budget_exhausted"
                    elif not free:
                        # An import spends no provider credits through PLM (the owner
                        # spent them in Suno's interface), so only a paid call is braked.
                        plan_refusal = _prior_paid_credit_refusal(
                            [*stored_attempts, *attempts], plan.credit_limit,
                        )
                decision = self.write_guard.authorize_external_write(
                    capability,
                    provider_mode=mode,
                    idempotency_key=att_id,
                    cost_estimate=None,  # credits are not money: ledger rate card prices it
                    preflight_refusal=plan_refusal,
                    now=self.clock.now(),
                )
                decisions.append(decision)
                if (free and decision.reason == "budget_reservation_replayed"
                        and all(a.attempt_id != att_id for a in stored_attempts)):
                    # A free run holds its plan row until it commits, so a key still
                    # held with nothing stored belongs to a run that died before
                    # settling it: skip it, as an abandoned import.
                    retry_count += 1
                    skipped += 1
                    total_attempts -= 1
                    continue
                if not decision.decision.may_call_provider:
                    stopped = decision
                    errors.append(
                        f"{capability} not performed for {att_id}: "
                        f"{decision.decision.value} ({decision.reason})"
                    )
                    break
                journaled = mode is ProviderMode.REAL and checkpoint is not None and not free
                if journaled:
                    assert checkpoint is not None
                    # Durable before the paid call: a crash, or any later failure in
                    # this request, leaves SUBMITTED on record and blocks a re-buy.
                    insert_generation_attempt(session, attempt)
                    checkpoint()
                # A raise here leaves an EXECUTE reservation held (outcome unknown).
                gen_res = adapter.generate(gen_req)
                accepted = gen_res.status is AttemptStatus.SUCCEEDED or bool(
                    gen_res.provider_job_id
                )
                # Only an explicit, validated pre-submission refusal proves
                # that a REAL request had no external effect. A FAILED response
                # with no job ID may be a lost receipt after a charged submit;
                # its reservation must stay held until reconciliation.
                if free and accepted:
                    pending_imports.append(decision)  # committed once the import is stored
                elif mode is not ProviderMode.REAL or accepted or gen_res.confirmed_unsubmitted:
                    self.write_guard.settle_external_write(
                        decision, performed=accepted, actual_cost=None,
                        reason="provider_confirmed_unsubmitted",
                    )

                if (
                    gen_res.status is AttemptStatus.SUCCEEDED
                    and gen_res.audio_data
                    and (mode is not ProviderMode.REAL or gen_res.provider_job_id.strip())
                ):
                    # A paid REAL success with no actual provider job ID
                    # cannot become a usable candidate or rights provenance.
                    # The write was accepted and remains charged; require
                    # operator/provider reconciliation before publishing.
                    # A mock remains a simulated output without that receipt.
                    # A mock's usage is an explicitly simulated amount. For a
                    # live provider, only a referenced observation can be
                    # recorded as reported usage; everything else is UNKNOWN.
                    reported = gen_res.cost_credits
                    is_mock = provider_mode_of(adapter) == ProviderMode.MOCK
                    credit_basis: Literal["unknown", "mock_simulated", "provider_reported"] = (
                        "mock_simulated" if is_mock and reported is not None
                        else "provider_reported" if (
                            not is_mock and reported is not None
                            and gen_res.credit_receipt_ref
                        ) else "unknown"
                    )
                    recorded_credits = reported if credit_basis != "unknown" else None
                    credit_ref = (
                        gen_res.credit_receipt_ref
                        if credit_basis == "provider_reported" else None
                    )
                    completed_attempt = GenerationAttempt(
                        attempt_id=attempt.attempt_id,
                        generation_plan_id=attempt.generation_plan_id,
                        creative_variant_id=attempt.creative_variant_id,
                        provider_id=attempt.provider_id,
                        model_id=attempt.model_id,
                        provider_job_id=gen_res.provider_job_id,
                        model_version=gen_res.model_version,
                        lyrics_text=gen_res.lyrics_text,
                        attempt_type=attempt.attempt_type,
                        transport_retry_of=attempt.transport_retry_of,
                        request_hash=attempt.request_hash,
                        request_payload_hash=attempt.request_payload_hash,
                        status=AttemptStatus.SUCCEEDED,
                        started_at=attempt.started_at,
                        submitted_at=attempt.submitted_at,
                        completed_at=self.clock.now(),
                        # Credits do not establish a currency price. The
                        # ops budget ledger independently reserves the known
                        # rate-card estimate; P4 records money as UNKNOWN.
                        actual_cost=None,
                        money_basis="unpriced",
                        cost_currency=None,
                        actual_credits=recorded_credits,
                        credit_basis=credit_basis,
                        credit_receipt_ref=credit_ref,
                    )
                    _record_outcome(session, completed_attempt, checkpoint if journaled else None)
                    attempts.append(completed_attempt)

                    # Probe audio
                    measured = probe_audio_bytes(gen_res.audio_data, mime_type=gen_res.mime_type)

                    # Candidate creation
                    cand_id = candidate_id(
                        plan.plan_id, completed_attempt.attempt_id, candidate_count
                    )
                    cand = GeneratedCandidate(
                        candidate_id=cand_id,
                        track_spec_id=plan.track_spec_id,
                        experiment_id=plan.experiment_id,
                        generation_plan_id=plan.plan_id,
                        status=CandidateStatus.GENERATED,
                        provider_id=adapter.provider_id,
                        model_id=adapter.model_id,
                        created_at=self.clock.now(),
                        updated_at=self.clock.now(),
                        source_attempt_id=completed_attempt.attempt_id,
                    )
                    insert_candidate(session, cand)
                    candidates.append(cand)
                    candidate_count += 1

                    # Artifact intake
                    obj_uri = self.storage.put_artifact(
                        candidate_id=cand.candidate_id,
                        name="master.wav",
                        data=gen_res.audio_data,
                        mime_type=gen_res.mime_type,
                    )
                    art = create_audio_artifact(
                        candidate_id=cand.candidate_id,
                        object_uri=obj_uri,
                        measured=measured,
                        artifact_type=ArtifactType.FULL_MIX,
                        created_at=self.clock.now(),
                    )
                    insert_audio_artifact(session, art)
                    artifacts.append(art)
                    if self.song_features is not None:
                        try:
                            self.song_features(session, gen_res.audio_data,
                                               now=self.clock.now())
                        except Exception:  # features are advice; the song is stored
                            logger.warning("song features not recorded for %s",
                                           cand.candidate_id, exc_info=True)

                    # Ruling R6 rights snapshot: what the provider declared, or nothing.
                    terms = adapter.license_terms()
                    if terms is not None:
                        recorded_at = self.clock.now()
                        rgt = RightsSnapshot(
                            snapshot_id=rights_snapshot_id(
                                completed_attempt.attempt_id, adapter.provider_id
                            ),
                            attempt_id=completed_attempt.attempt_id,
                            provider_id=adapter.provider_id,
                            commercial_use_status=terms.commercial_use_status,
                            basis=terms.basis,
                            license_reference=terms.license_reference,
                            policy_version=plan.policy_version,
                            checked_at=recorded_at,
                            plan_or_tier=terms.plan_or_tier,
                            account_identity_ref=terms.account_identity_ref,
                            terms_version=terms.terms_version,
                            created_at=recorded_at,
                            downloaded_at=recorded_at,
                        )
                        insert_rights_snapshot(session, rgt)
                        rights_snapshots.append(rgt)

                    # Cost tracking
                    cost = CostRecord(
                        cost_record_id=f"cost_{completed_attempt.attempt_id}",
                        attempt_id=completed_attempt.attempt_id,
                        cost_type=CostType.API_CREDIT,
                        actual_amount=None,
                        currency=None,
                        money_basis="unpriced",
                        pricing_version="unpriced",
                        credits_actual=completed_attempt.actual_credits,
                        credit_basis=completed_attempt.credit_basis,
                        credit_receipt_ref=completed_attempt.credit_receipt_ref,
                        created_at=self.clock.now(),
                    )
                    insert_cost_record(session, cost)

                    break  # Variant succeeded, proceed to next variant
                else:
                    failed_attempt = GenerationAttempt(
                        attempt_id=attempt.attempt_id,
                        generation_plan_id=attempt.generation_plan_id,
                        creative_variant_id=attempt.creative_variant_id,
                        provider_id=attempt.provider_id,
                        model_id=attempt.model_id,
                        provider_job_id=gen_res.provider_job_id.strip(),
                        attempt_type=attempt.attempt_type,
                        transport_retry_of=attempt.transport_retry_of,
                        request_hash=attempt.request_hash,
                        request_payload_hash=attempt.request_payload_hash,
                        status=AttemptStatus.FAILED,
                        # The provider accepted a billable request but
                        # returned no usable audio. An empty job ID must
                        # not turn this into a retryable no-charge refusal
                        # after restart (the ledger already committed).
                        failure_code=(
                            _CONFIRMED_NO_SUBMISSION_FAILURE
                            if mode is ProviderMode.REAL and gen_res.confirmed_unsubmitted
                            else _ACCEPTED_JOB_ID_MISSING_FAILURE
                            if mode is ProviderMode.REAL
                            and gen_res.status is AttemptStatus.SUCCEEDED
                            and gen_res.audio_data
                            and not gen_res.provider_job_id.strip()
                            else _ACCEPTED_OUTPUT_MISSING_FAILURE
                            if mode is ProviderMode.REAL
                            and gen_res.status is AttemptStatus.SUCCEEDED
                            else _UNKNOWN_SUBMISSION_FAILURE
                            if mode is ProviderMode.REAL and not accepted
                            else (
                                gen_res.error_message[:64]
                                if gen_res.error_message else "UNKNOWN_ERROR"
                            )
                        ),
                        started_at=attempt.started_at,
                        submitted_at=attempt.submitted_at,
                        completed_at=self.clock.now(),
                    )
                    _record_outcome(session, failed_attempt, checkpoint if journaled else None)
                    attempts.append(failed_attempt)
                    errors.append(gen_res.error_message or "Unknown failure")
                    if mode is ProviderMode.REAL and not gen_res.confirmed_unsubmitted:
                        # An accepted/charged job OR an ambiguous response
                        # without a job ID needs reconciliation. The latter
                        # keeps the independent ledger reservation held.
                        # Neither can automatically buy another variant.
                        unresolved_live_job = True
                        errors.append("provider_job_reconciliation_required")
                        break

                    transport_parent = attempt.attempt_id
                    retry_count += 1

        # A plan is complete only when it fulfilled the target from its
        # immutable P3 brief. Preserve any usable partial candidates, but do
        # not falsely report COMPLETED merely because one attempt succeeded.
        if candidate_count < plan.candidate_target:
            errors.append(
                f"candidate_target_not_met: {candidate_count}/{plan.candidate_target}"
            )
        final_status = (
            PlanStatus.COMPLETED
            if stopped is None and candidate_count >= plan.candidate_target
            else PlanStatus.FAILED
        )
        update_plan_status(session, plan.plan_id, final_status, finished_at=self.clock.now())
        session.flush()
        if pending_imports:
            if checkpoint is not None:
                checkpoint()
            for decision in pending_imports:
                self.write_guard.settle_external_write(decision, performed=True)
            pending_imports.clear()
        archive_plan = getattr(adapter, "archive_plan", None)
        if (archive_plan is not None and free and checkpoint is not None
                and final_status is PlanStatus.COMPLETED):
            # Every song is imported and committed: the plan's files leave the inbox
            # (review 2026-11-26 #52). Only after the commit, so a rolled-back import never
            # loses its files; a crash before the move is moved by the next run or the
            # Studio's sweep.
            checkpoint()
            archive_plan(plan.track_spec_id, plan.plan_id)

        return GenerationEngineResult(
            plan_id=plan.plan_id,
            status=final_status,
            candidates=candidates,
            attempts=attempts,
            artifacts=artifacts,
            rights_snapshots=rights_snapshots,
            errors=errors,
            stopped_reason=None if stopped is None else stopped.reason,
            stopped_decision=stopped,
            write_decisions=decisions,
        )
