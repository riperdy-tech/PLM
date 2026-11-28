"""Data exchanged between the pipeline workflow and its activities.

Plain frozen dataclasses of JSON-friendly fields (standard library only), so the
Temporal workflow sandbox can import them and the default data converter round-trips
them. Money crosses the boundary as :class:`MoneyAmount` (a decimal *string* plus an
ISO 4217 currency); it becomes :class:`~plm_contracts.money.Money` only inside the
activities. Every instant is timezone-aware and comes from ``workflow.now()``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

__all__ = [
    "CancelSignal",
    "ExternalResolutionRequest",
    "ExternalResolutionSignal",
    "HoldInfo",
    "HoldRequest",
    "MoneyAmount",
    "OutcomeWindowClosedSignal",
    "PipelineInput",
    "PipelineOptions",
    "PipelineOutcome",
    "PipelineStatus",
    "ResumeRequest",
    "ResumeSignal",
    "ResumeVerdict",
    "StepRequest",
    "StepResult",
    "TransitionAck",
    "TransitionRecord",
    "WithdrawHoldsRequest",
    "WriteCost",
    "WriteCostsRequest",
]


@dataclass(frozen=True, slots=True)
class MoneyAmount:
    """An exact amount with its currency. ``amount`` is a decimal string, never a float."""

    amount: str
    currency: str


@dataclass(frozen=True, slots=True)
class PipelineOptions:
    """Activity timeouts. Retries come from the Temporal retry policy, not from here."""

    # R5 found that 600 seconds is shorter than an album-scale QA / P6 render
    # step. The tested full-chain workflow already uses a 3600-second bound;
    # make the default match without changing an explicitly supplied limit.
    step_start_to_close_seconds: float = 3600.0
    step_heartbeat_seconds: float = 30.0
    """A step whose worker dies is retried after this long without a heartbeat."""
    step_maximum_attempts: int = 5
    platform_start_to_close_seconds: float = 30.0
    platform_maximum_attempts: int = 10
    max_topup_rounds: int = 2
    """How many times a playlist short of its declared minimum duration may generate
    more recordings before the run holds with ``PLAYLIST_SUPPLY_SHORT`` (owner decision
    2026-10-15: never publish short). A resume of that hold allows this many again."""
    topup_spare_tracks: int = 1
    """Recordings asked for beyond ``ceil(missing seconds / shortest track)``, so one P5
    rejection does not cost a whole round."""
    music_provider: str | None = None
    """The P4 provider that makes this run's songs (``suno_manual`` or
    ``flow_music_manual``, the owner's choice at Start); ``None``: P4's default."""
    video_direction: dict[str, str] | None = None
    """The owner's video brief chosen at Start (variety plan 2026-11-28 §2.1): world,
    thumbnail family, motion profile and concept for P3, which honours each only when it
    fits its template and recent rules. ``None``: P3 chooses."""
    require_publish_approval: bool = True
    """Hold every package as ``PUBLISH_APPROVAL_AWAITED`` before the upload step until the
    owner approves it (owner decision 2026-11-05)."""
    waiting_step_initial_interval_seconds: float = 30.0
    waiting_step_maximum_interval_seconds: float = 600.0
    waiting_step_schedule_to_close_seconds: float = 86400.0
    evaluate_poll_maximum_seconds: float = 3600.0
    """#35: evaluate_outcome re-asks at most hourly while the analytics are not final."""
    evaluate_wait_seconds: float = 5 * 86400.0
    """#35: how long evaluate_outcome waits for final analytics (3 days after the
    window's last Pacific day, plus that day and slack) before it holds."""
    """The steps that wait on another system (``await_processing``: YouTube processing;
    ``dispatch_reward``: P2's acknowledgement) poll with this backoff, without an attempt
    limit, until this long has passed; only then do their retries run out (review
    2026-11-26 #10: 5 attempts at 1-8 s ended a slow processing in a hold)."""


@dataclass(frozen=True, slots=True)
class PipelineInput:
    """One run per P2 directive. Everything else (the experiment, the horizon) comes
    from the steps, never from defaults."""

    directive_id: str
    brand_id: str
    options: PipelineOptions = field(default_factory=PipelineOptions)


@dataclass(frozen=True, slots=True)
class StepRequest:
    """What a phase-step activity receives."""

    workflow_id: str
    directive_id: str
    brand_id: str
    step: str
    idempotency_key: str
    requested_at: datetime
    inputs: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StepResult:
    """What a phase step reports. ``cost`` is the provider-reported actual cost, ``None``
    when the provider reported none (never a zero)."""

    outputs: dict[str, Any]
    provider_ids: dict[str, str] = field(default_factory=dict)
    cost: MoneyAmount | None = None
    cost_basis: str | None = None
    """How the phase knows ``cost``: ``provider_reported`` or ``reserved_estimate`` (the
    ledger entry its write guard committed). ``None`` with a cost means provider-reported."""
    attempt: int = 1
    """The Temporal attempt that produced this result (stamped by the activity adapter)."""


@dataclass(frozen=True, slots=True)
class TransitionRecord:
    """One append-only transition event; idempotent per (workflow_id, sequence)."""

    workflow_id: str
    sequence: int
    from_state: str | None
    to_state: str
    occurred_at: datetime
    directive_id: str
    brand_id: str
    step: str | None = None
    idempotency_key: str | None = None
    attempt: int = 0
    """Temporal attempts the step took (0: no activity ran for this transition)."""
    error_code: str | None = None
    error_detail: str | None = None
    started_at: datetime | None = None
    """When the step began (the workflow's clock), for a transition that carries a step."""
    provider_ids: dict[str, str] = field(default_factory=dict)
    cost: MoneyAmount | None = None
    cost_basis: str | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    hold_case_ids: tuple[str, ...] = ()
    held_from: str | None = None
    """For a transition into or within ``HELD``: the state the run returns to."""
    final: bool = False
    """The run's last transition (it completed, or ended in a terminal state)."""
    run_id: str | None = None
    """The Temporal run that offered the record. A reset run offers sequences the old
    run already wrote; the store tells the two apart by it (review 2026-11-26). ``None``
    on records from before that change (their digest is unchanged)."""


@dataclass(frozen=True, slots=True)
class TransitionAck:
    sequence: int
    created: bool
    """``False`` when this (workflow_id, sequence) was already recorded identically."""


@dataclass(frozen=True, slots=True)
class WriteCostsRequest:
    """The external writes a run's phases reported (their write guards' receipts):
    ``capability``, ``idempotency_key``, ``decision`` and ``reason``, plus the unit the
    write belongs to (``p3_package_id`` or ``media_package_id``)."""

    receipts: tuple[dict[str, Any], ...]
    requested_at: datetime


@dataclass(frozen=True, slots=True)
class WriteCost:
    """What one external write cost, from the ledger (ADR-0033).

    ``status``: ``committed`` (``actual`` is the spend, ``basis`` how it is known),
    ``simulated`` (a mock provider: nothing left the process, ``actual`` is zero in the
    ledger currency with basis ``simulated_no_spend``), ``not_performed`` (the guard
    denied it or recorded intent only), or ``reserved`` / ``released`` / ``missing`` /
    ``unreported``, for which the cost is not known and ``actual`` is ``None``.
    """

    capability: str
    idempotency_key: str
    decision: str
    status: str
    actual: MoneyAmount | None
    basis: str | None
    settled_at: datetime | None
    context: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HoldRequest:
    origin_phase: str
    subject_ref: str
    reason_code: str
    raised_by: str
    raised_at: datetime
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HoldInfo:
    case_id: str
    reason_code: str
    hold_class: str
    reviewer_role: str
    required_evidence: tuple[str, ...]
    status: str
    policy_mapped: bool
    created: bool


@dataclass(frozen=True, slots=True)
class ResumeRequest:
    case_ids: tuple[str, ...]
    actor: str
    role: str | None
    evidence: dict[str, str]
    requested_at: datetime


@dataclass(frozen=True, slots=True)
class ExternalResolutionRequest:
    case_ids: tuple[str, ...]
    actor: str
    role: str | None
    outcome: str
    """``CLEARED`` or ``ADVERSE`` (:class:`plm_platform.exceptions.ExternalOutcome`)."""
    evidence: dict[str, str]
    notes: str
    requested_at: datetime


@dataclass(frozen=True, slots=True)
class WithdrawHoldsRequest:
    """A cancelled run's open holds, closed as withdrawn (review 2026-11-26)."""

    case_ids: tuple[str, ...]
    actor: str
    reason: str
    requested_at: datetime


@dataclass(frozen=True, slots=True)
class ResumeVerdict:
    case_id: str
    allowed: bool
    code: str
    message: str
    case_status: str
    missing_evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResumeSignal:
    """``resume(actor, role, evidence)``: ask to continue past every open hold.

    ``rewind_to="assemble"`` on a hold of the upload step (nothing is published yet)
    assembles the run's packages again instead of retrying the upload, so P6 re-renders
    a package whose presentation changed since. Ignored on any other hold.

    ``exclude_candidates`` (with that rewind, from the approval hold) are songs the owner
    took out: they are never offered to P6 again, and P3 is asked for as many new songs
    for their packages before the packages are assembled again."""

    actor: str
    role: str | None
    evidence: dict[str, str] = field(default_factory=dict)
    rewind_to: str | None = None
    exclude_candidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExternalResolutionSignal:
    """``external_resolution(evidence)``: the external process's outcome for a hard stop,
    recorded by an actor holding the case's reviewer role."""

    actor: str
    role: str | None
    evidence: dict[str, str]
    outcome: str = "CLEARED"
    notes: str = ""


@dataclass(frozen=True, slots=True)
class CancelSignal:
    actor: str
    reason: str


@dataclass(frozen=True, slots=True)
class OutcomeWindowClosedSignal:
    """For a ``lifetime`` horizon, which has no end: the source closed the window."""

    actor: str
    evidence: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PipelineStatus:
    """The ``status`` query: where the run is now (``None`` before the first transition)."""

    state: str | None
    sequence: int
    held_from: str | None
    open_case_ids: tuple[str, ...]
    last_error_code: str | None


@dataclass(frozen=True, slots=True)
class PipelineOutcome:
    """The workflow result."""

    workflow_id: str
    final_state: str
    completed: bool
    """``True`` only when LEARNING finished; a terminal state is ``False``."""
    sequence: int
    error_code: str | None = None
