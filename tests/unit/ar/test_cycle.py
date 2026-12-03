# tests/unit/ar/test_cycle.py
"""P2.10 end-to-end: §29's allocation cycle, its persistence, replay and the ceiling.

The cycle is the producer of everything P2 ships: decisions, directives and the
version strings that bind each value to the constants that produced it (§76).
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from autonomous_ar.config import load_ar_settings
from autonomous_ar.decisioning.cycle import (
    CycleRequest,
    MarketSnapshot,
    PolicyNotConfigured,
    run_allocation_cycle,
    seed_for_cycle,
)
from autonomous_ar.decisioning.portfolio import build_directives
from autonomous_ar.domain.arm import ArmDimensions, ContentArm
from autonomous_ar.domain.decision import ArmSample
from autonomous_ar.domain.enums import (
    AllocationCycleStatus,
    ArmLifecycleStatus,
    ReasonCode,
)
from autonomous_ar.domain.policy import DEFAULT_POLICY
from autonomous_ar.domain.posterior import PosteriorState
from autonomous_ar.policy.constraints import (
    BudgetCeilingExceeded,
    Portfolio,
    Selection,
    directive_budget_share,
)
from autonomous_ar.storage import repositories
from autonomous_ar.storage.models import ar_allocation_cycle
from plm_contracts import AllocationType, ChannelActivationState
from sqlalchemy.orm import Session

from tests.support.ar_db import ar_session, create_ar_engine

NOW = datetime(2026, 9, 20, 6, 0, tzinfo=UTC)
AUTONOMOUS = ChannelActivationState.AUTONOMOUS
SETTINGS = load_ar_settings()
FULL = {name: 60.0 for name in
        ("demand", "growth", "competitor_velocity", "competition", "audience_quality",
         "cross_platform", "production_fit")}


def _arm(arm_id: str, *, score: float, components: dict[str, float | None] | None = None,
         freshness: float = 0.0) -> ContentArm:
    return ContentArm(
        arm_id=arm_id,
        dimensions=ArmDimensions(genre=arm_id.split("-")[0], use_cases=(f"uc-{arm_id}",),
                                 language=f"lang-{arm_id}", vocal_mode="vocal"),
        p1_score=score, p1_confidence=0.7, component_scores=components or dict(FULL),
        observation_count=5, source_count=2, as_of=NOW, score_version="p1-v1",
        freshness_seconds=freshness,
    )


def _snapshot(*arms: ContentArm, source: str = "live") -> MarketSnapshot:
    return MarketSnapshot(arms=arms, as_of=NOW, source=source, score_version="p1-v1")


def _request(**overrides: object) -> CycleRequest:
    base: dict[str, object] = {"brand_id": "longform_signal", "as_of": NOW, "slot_count": 4,
                               "budget": 8.0, "policy_version": "p2-v1"}
    base.update(overrides)
    return CycleRequest(**base)  # type: ignore[arg-type]


def _seed_policy(session: Session) -> None:
    repositories.insert_policy(session, DEFAULT_POLICY, brand_id="longform_signal", created_at=NOW)


def test_full_cycle_persists_decisions_directives_and_every_version() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        result = run_allocation_cycle(
            session, _request(), settings=SETTINGS,
            market=_snapshot(_arm("rnb-1", score=82.0), _arm("citypop-2", score=78.0),
                             _arm("house-3", score=61.0), _arm("jazz-4", score=55.0)),
            now=NOW,
        )
        assert result.replay is False
        assert result.status is AllocationCycleStatus.COMPLETED
        assert len(result.directives) == 4
        assert len({d.arm_id for d in result.directives}) == 4
        decisions = repositories.load_decisions(session, result.cycle_id)
        assert {row["policy_version"] for row in decisions} == {"p2-v1"}
        assert {row["model_version"] for row in decisions} == {"p2-nn-v1"}
        assert {row["feature_version"] for row in decisions} == {"p2-features-v1"}
        assert {row["normalization_version"] for row in decisions} == {"p2-proxy-norm-v1"}
        assert {row["p1_score_version"] for row in decisions} == {"p1-v1"}
        # SHADOW (the settings default): computed and auditable, never actionable
        assert repositories.list_queued_directives(
            session, brand_id="longform_signal", activation_states=("AUTONOMOUS",)) == []
        for directive in result.directives:
            assert directive.expires_at == NOW + timedelta(
                hours=DEFAULT_POLICY.directive_ttl_hours)
            assert directive.budget_limit == 8.0 / 4
            # ADR-0023 #2: the fraction is reported per allocation class, never consulted
            expected = {
                AllocationType.EXPLOIT: DEFAULT_POLICY.exploit_fraction,
                AllocationType.ADJACENT_EXPLORE: DEFAULT_POLICY.adjacent_explore_fraction,
                AllocationType.RADICAL_EXPLORE: DEFAULT_POLICY.radical_explore_fraction,
            }[directive.allocation_type]
            assert directive.exploration_fraction == expected
        assert sum(d.budget_limit for d in result.directives) <= 8.0 + 1e-9
        stored = repositories.load_cycle(session, result.cycle_id)
        assert stored is not None
        assert stored["status"] == AllocationCycleStatus.COMPLETED.value
        assert stored["activation_state"] == "SHADOW"
        assert stored["random_seed"] == seed_for_cycle(result.cycle_id), (
            "§67: the seed is persisted, so a production portfolio is exactly reproducible"
        )


def test_replaying_the_same_cycle_is_idempotent() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        market = _snapshot(_arm("rnb-1", score=82.0), _arm("citypop-2", score=78.0))
        first = run_allocation_cycle(session, _request(slot_count=2), settings=SETTINGS,
                                     market=market, now=NOW)
        second = run_allocation_cycle(session, _request(slot_count=2), settings=SETTINGS,
                                      market=market, now=NOW)
        assert second.replay is True and second.cycle_id == first.cycle_id
        assert [d.directive_id for d in second.directives] == [d.directive_id
                                                               for d in first.directives]
        count = session.execute(sa.select(sa.func.count()).select_from(ar_allocation_cycle)) \
            .scalar_one()
        assert count == 1, "a replay writes no second cycle"
        assert len(repositories.load_directives_for_cycle(session, first.cycle_id)) == 2
        assert len(repositories.load_decisions(session, first.cycle_id)) == 2


def test_under_covered_arm_is_flagged_not_ranked() -> None:
    engine = create_ar_engine()
    thin = {name: (42.0 if name == "demand" else None) for name in FULL}
    with ar_session(engine) as session:
        _seed_policy(session)
        result = run_allocation_cycle(
            session, _request(slot_count=2), settings=SETTINGS,
            market=_snapshot(_arm("rnb-1", score=82.0),
                             _arm("thin-2", score=99.0, components=thin)), now=NOW,
        )
        assert "thin-2" not in {d.arm_id for d in result.directives}
        assert any(rejection.arm_id == "thin-2"
                   and rejection.reason is ReasonCode.EVIDENCE_INSUFFICIENT
                   for rejection in result.rejected)
        # ADR-0023 #5: the flag is persisted on the arm's decision row, never silent
        flagged = next(row for row in repositories.load_decisions(session, result.cycle_id)
                       if row["arm_id"] == "thin-2")
        assert flagged["reason_codes"] == ["EVIDENCE_INSUFFICIENT"]
        assert flagged["constraint_adjustments_json"] == {
            "ineligible": "EVIDENCE_INSUFFICIENT"}
        assert flagged["rank_before_constraints"] is None
        assert flagged["rank_after_constraints"] is None
        assert result.status is AllocationCycleStatus.PARTIAL


def test_stale_arm_is_rejected_and_a_market_score_shift_is_flagged() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        run_allocation_cycle(session, _request(slot_count=1), settings=SETTINGS,
                             market=_snapshot(_arm("rnb-1", score=90.0)), now=NOW)
        later = NOW + timedelta(days=8)
        second = run_allocation_cycle(
            session, _request(as_of=later, slot_count=1), settings=SETTINGS,
            market=MarketSnapshot(arms=(_arm("rnb-1", score=40.0, freshness=200 * 3600.0),
                                        _arm("rnb-1b", score=40.0, freshness=200 * 3600.0)),
                                  as_of=later, source="live", score_version="p1-v1"),
            now=later,
        )
        assert any(rejection.reason is ReasonCode.MARKET_STALE
                   for rejection in second.rejected), "§83: stale data is never used as current"
        assert ReasonCode.MARKET_REGIME_CHANGE_SUSPECTED.value in second.warnings


def test_unknown_policy_refuses_the_cycle() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session, pytest.raises(PolicyNotConfigured, match="p2-v1"):
        run_allocation_cycle(session, _request(), settings=SETTINGS,
                             market=_snapshot(_arm("rnb-1", score=80.0)), now=NOW)


def test_seed_is_derived_from_the_cycle_id_and_is_stable() -> None:
    from autonomous_ar.storage.ids import deterministic_id

    cycle_id = deterministic_id("cycle", "longform_signal", NOW.isoformat(), "p2-v1")
    assert seed_for_cycle(cycle_id) == seed_for_cycle(cycle_id)
    assert 0 <= seed_for_cycle(cycle_id) < 2**31
    assert seed_for_cycle(cycle_id) != seed_for_cycle(
        deterministic_id("cycle", "longform_signal", NOW.isoformat(), "p2-v2"))


def test_autonomous_cycles_serve_directives_while_shadow_cycles_do_not() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        run_allocation_cycle(session, _request(slot_count=1), settings=SETTINGS,
                             market=_snapshot(_arm("rnb-1", score=80.0)), now=NOW)
        assert repositories.list_queued_directives(
            session, brand_id="longform_signal", activation_states=("AUTONOMOUS",)) == []
        repositories.set_channel_state(session, brand_id="longform_signal",
                                       activation_state="AUTONOMOUS", now=NOW,
                                       reason="operator go", updated_by="operator")
        run_allocation_cycle(
            session, _request(slot_count=1, as_of=NOW + timedelta(days=1)), settings=SETTINGS,
            market=_snapshot(_arm("rnb-1", score=80.0)), now=NOW + timedelta(days=1))
        served = repositories.list_queued_directives(
            session, brand_id="longform_signal", activation_states=("AUTONOMOUS",))
        assert len(served) == 1, "ADR-0024: only AUTONOMOUS cycles are actionable"


def test_budget_ceiling_boundary_refuses_overspend_but_never_crosses_it() -> None:
    # (a) the arithmetic: an equal share, and a refusal when the budget or slots are absurd
    assert directive_budget_share(cycle_budget=8.0, slot_count=4) == 2.0
    with pytest.raises(ValueError, match="budget"):
        directive_budget_share(cycle_budget=0.0, slot_count=4)
    with pytest.raises(ValueError, match="slot_count"):
        directive_budget_share(cycle_budget=8.0, slot_count=0)

    # (b) the ceiling can be filled exactly: three shares of 2.0 against a 6.0 budget
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        result = run_allocation_cycle(
            session, _request(slot_count=3, budget=6.0), settings=SETTINGS,
            market=_snapshot(_arm("rnb-1", score=82.0), _arm("citypop-2", score=78.0),
                             _arm("house-3", score=61.0)), now=NOW,
        )
        shares = [d.budget_limit for d in result.directives]
        assert shares == [2.0, 2.0, 2.0]
        assert sum(shares) == 6.0, "at the ceiling is allowed; above it is not"

    # (c) the refusal itself: a portfolio whose shares would cross the ceiling is refused,
    # naming the arithmetic — this is the tripwire ADR-0023 #1 asks for, proven to fire.
    arms = {f"arm-{index}": _arm(f"arm-{index}", score=50.0 + index) for index in range(3)}
    posteriors = {
        arm_id: PosteriorState(
            arm_id=arm_id, model_type="normal-normal", model_version="p2-nn-v1",
            prior_mean=0.5, prior_variance=0.05, posterior_mean=0.5,
            posterior_variance=0.05, observation_count=0, effective_observation_count=0.0,
            update_version=0, last_update_at=NOW,
        )
        for arm_id in arms
    }
    selections = tuple(
        Selection(arm_id=arm_id, allocation_type=AllocationType.RADICAL_EXPLORE,
                  sample=ArmSample(arm_id=arm_id, sampled_reward=0.5,
                                   posterior_expected_reward=0.5),
                  reason_codes=("RADICAL_EXPLORATION",))
        for arm_id in sorted(arms)
    )
    portfolio = Portfolio(selections=selections, rejections=(), warnings=())
    with pytest.raises(BudgetCeilingExceeded, match="9.0"):
        build_directives(portfolio, cycle_id="cycle-1", policy=DEFAULT_POLICY,
                         posteriors=posteriors, arms=arms, settings=SETTINGS,
                         expires_at=NOW, budget_share=3.0, cycle_budget=6.0)


def test_the_same_request_in_two_fresh_stores_produces_the_identical_portfolio() -> None:
    """§67's replayability: the seed derives from the cycle id, so two stores agree."""
    market = _snapshot(_arm("rnb-1", score=82.0), _arm("citypop-2", score=78.0),
                       _arm("house-3", score=61.0))
    portfolios: list[list[dict[str, object]]] = []
    for _ in range(2):
        engine = create_ar_engine()
        with ar_session(engine) as session:
            _seed_policy(session)
            result = run_allocation_cycle(session, _request(slot_count=3), settings=SETTINGS,
                                          market=market, now=NOW)
            portfolios.append([directive.to_wire() for directive in result.directives])
    assert portfolios[0] == portfolios[1], "same inputs, different store, identical portfolio"
    first = portfolios[0][0]
    assert first["directive_version"] == SETTINGS.directive_version == "p2-directive-v1"
    assert first["policy_version"] == "p2-v1"  # the request names p2-v1 explicitly
    assert first["value_model"] == SETTINGS.value_model == "early-stage-proxy-v1"
    assert len(first) == 19, (
        "schema_version + the 17 frozen C2 fields + outcome_horizon (2.0), from the real cycle"
    )


def test_retirement_needs_mature_evidence_and_reopens_on_a_market_rise() -> None:
    from autonomous_ar.domain.posterior import PosteriorState
    from autonomous_ar.policy.lifecycle import evaluate_retirements, reopen_reason

    weak = PosteriorState(
        arm_id="rnb-1", model_type="normal-normal", model_version="p2-nn-v1",
        prior_mean=0.5, prior_variance=0.05, posterior_mean=0.10, posterior_variance=0.01,
        observation_count=6, effective_observation_count=6.0, update_version=6,
        last_update_at=NOW,
    )
    fresh = replace(weak, observation_count=1, effective_observation_count=1.0)
    retirements = evaluate_retirements({"rnb-1": weak}, mature_counts={"rnb-1": 5},
                                       policy=DEFAULT_POLICY, now=NOW)
    assert [decision.arm_id for decision in retirements] == ["rnb-1"], (
        "§38: five mature observations and a weak posterior retire; one never does"
    )
    assert evaluate_retirements({"rnb-1": fresh}, mature_counts={"rnb-1": 1},
                                policy=DEFAULT_POLICY, now=NOW) == ()
    recovered, stable = _arm("rnb-1", score=75.0), _arm("rnb-1", score=45.0)
    retired = ArmLifecycleStatus.RETIRED
    assert reopen_reason(recovered, stored_score=40.0, policy=DEFAULT_POLICY,
                         state=retired, retirement_reason="WEAK_POSTERIOR"
                         ) == "market_score_recovered"
    assert reopen_reason(stable, stored_score=40.0, policy=DEFAULT_POLICY,
                         state=retired, retirement_reason="WEAK_POSTERIOR") is None
    assert reopen_reason(recovered, stored_score=40.0, policy=DEFAULT_POLICY,
                         state=ArmLifecycleStatus.ACTIVE,
                         retirement_reason="WEAK_POSTERIOR") is None


def test_only_candidate_or_active_arms_retire_and_only_weak_ones_reopen() -> None:
    """Review 2026-11-26: retirement overwrote BLOCKED (out-of-identity) arms, and a
    reopen then made an old blocked arm eligible again."""
    from autonomous_ar.policy.lifecycle import evaluate_retirements, reopen_reason

    weak = PosteriorState(
        arm_id="a", model_type="normal-normal", model_version="p2-nn-v1",
        prior_mean=0.5, prior_variance=0.05, posterior_mean=0.10, posterior_variance=0.01,
        observation_count=6, effective_observation_count=6.0, update_version=6,
        last_update_at=NOW,
    )
    posteriors = {arm_id: replace(weak, arm_id=arm_id) for arm_id in ("a", "b", "c", "d")}
    states = {"a": ArmLifecycleStatus.ACTIVE, "b": ArmLifecycleStatus.CANDIDATE,
              "c": ArmLifecycleStatus.BLOCKED, "d": ArmLifecycleStatus.RETIRED}
    decided = evaluate_retirements(posteriors, mature_counts=dict.fromkeys(posteriors, 5),
                                   policy=DEFAULT_POLICY, now=NOW, states=states)
    assert [decision.arm_id for decision in decided] == ["a", "b"]
    recovered = _arm("a", score=75.0)
    retired = ArmLifecycleStatus.RETIRED
    assert reopen_reason(recovered, stored_score=40.0, policy=DEFAULT_POLICY, state=retired,
                         retirement_reason="WEAK_POSTERIOR") == "market_score_recovered"
    assert reopen_reason(recovered, stored_score=40.0, policy=DEFAULT_POLICY, state=retired,
                         retirement_reason="out_of_identity:brand-identity-v2") is None
    assert reopen_reason(recovered, stored_score=40.0, policy=DEFAULT_POLICY, state=retired,
                         retirement_reason=None) is None


def test_every_directive_is_recorded_in_the_decision_log() -> None:
    """PART XXI: each allocation carries its inputs, model and action; replaying the cycle
    writes nothing new; confidence is left empty because P2 states none."""
    from plm_platform.decision_log import allocation_decision_key, load_decision

    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        market = _snapshot(_arm("rnb-1", score=82.0), _arm("citypop-2", score=78.0))
        result = run_allocation_cycle(session, _request(slot_count=2), settings=SETTINGS,
                                      market=market, now=NOW)
        run_allocation_cycle(session, _request(slot_count=2), settings=SETTINGS,
                             market=market, now=NOW)
        for directive in result.directives:
            entry = load_decision(session, allocation_decision_key(directive.directive_id))
            assert entry is not None and entry.decision_kind == "allocation"
            assert entry.action["directive_id"] == directive.directive_id
            assert entry.input_data["feature_snapshot_id"]
            assert entry.model_version == SETTINGS.model_version
            assert entry.confidence is None and entry.result is None


def test_an_actionable_pick_cools_its_arm_for_the_policy_cooldown() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        repositories.set_channel_state(session, brand_id="longform_signal",
                                       activation_state="AUTONOMOUS", now=NOW,
                                       reason="operator go", updated_by="operator")
        market = _snapshot(_arm("rnb-1", score=95.0), _arm("rnb-2", score=20.0))

        def pick(at: datetime) -> list[str]:
            before = {r["arm_id"]: r["selection_count"]
                      for r in repositories.load_arm_states(session)}
            run_allocation_cycle(session, _request(slot_count=1, as_of=at), settings=SETTINGS,
                                 market=market, now=at)
            return [r["arm_id"] for r in repositories.load_arm_states(session)
                    if r["selection_count"] > before.get(r["arm_id"], 0)]

        first = pick(NOW)
        state = {row["arm_id"]: row for row in repositories.load_arm_states(session)}
        until = state[first[0]]["cooldown_until"]
        assert until is not None  # it used to be recorded as None
        second = pick(NOW + timedelta(hours=1))
        assert second and second[0] != first[0], "a cooling arm is not picked again"


def test_a_shadow_pick_records_no_exposure_and_no_selection() -> None:
    """A SHADOW cycle has no production effect, so it must not tire its picks either:
    exposure, selection count and status stay as they were (review 2026-11-26)."""
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        result = run_allocation_cycle(session, _request(slot_count=1), settings=SETTINGS,
                                      market=_snapshot(_arm("rnb-1", score=80.0)), now=NOW)
        assert [d.arm_id for d in result.directives] == ["rnb-1"]
        state = repositories.load_arm_state(session, "rnb-1")
        assert state is not None
        assert state["selection_count"] == 0
        assert state["recent_exposure_score"] == 0.0
        assert state["last_selected_at"] is None
        assert state["status"] == ArmLifecycleStatus.CANDIDATE.value


def test_exposure_decays_from_the_last_selection() -> None:
    from autonomous_ar.modeling.fatigue import decayed_exposure

    assert decayed_exposure(4.0, NOW, now=NOW + timedelta(days=14), half_life_days=14.0) == 2.0
    assert decayed_exposure(4.0, None, now=NOW, half_life_days=14.0) == 4.0
    assert decayed_exposure(4.0, NOW + timedelta(days=1), now=NOW, half_life_days=14.0) == 4.0


def _focus_arm(arm_id: str, subgenre: str, *, score: float) -> ContentArm:
    return ContentArm(
        arm_id=arm_id,
        dimensions=ArmDimensions(genre="focus_electronic", subgenre=subgenre,
                                 use_cases=("study_focus",), language=None,
                                 vocal_mode="instrumental"),
        p1_score=score, p1_confidence=0.7, component_scores=dict(FULL),
        observation_count=5, source_count=2, as_of=NOW, score_version="p1-v1",
        freshness_seconds=0.0,
    )


FOCUS_ARMS = (
    _focus_arm("fg-1", "future_garage_focus", score=95.0),
    _focus_arm("fg-2", "future_garage_focus", score=94.0),
    _focus_arm("fg-3", "future_garage_focus", score=93.0),
    _focus_arm("mp-1", "minimal_pulse", score=70.0),
    _focus_arm("ch-1", "deep_work_chillstep", score=60.0),
)


def _picked_subgenre(result: object) -> str | None:
    directives = result.directives  # type: ignore[attr-defined]
    assert len(directives) == 1
    return {arm.arm_id: arm.dimensions.subgenre for arm in FOCUS_ARMS}[directives[0].arm_id]


def test_the_owner_chosen_sub_style_is_the_only_one_eligible() -> None:
    """Studio Start with a sub-style: P2 still picks the arm, but only among that
    sub-style's arms, and the cycle says the owner chose it."""
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        result = run_allocation_cycle(
            session, _request(slot_count=1, subgenre="deep_work_chillstep",
                              activation_state=AUTONOMOUS),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=NOW)
        assert _picked_subgenre(result) == "deep_work_chillstep"
        assert ReasonCode.OWNER_SUBGENRE_CHOICE.value in result.warnings
        missing = run_allocation_cycle(
            session, _request(slot_count=1, subgenre="organic_electronic",
                              activation_state=AUTONOMOUS, as_of=NOW + timedelta(days=1)),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=NOW + timedelta(days=1))
        assert missing.directives == ()
        assert ReasonCode.OWNER_SUBGENRE_UNAVAILABLE.value in missing.warnings


def test_the_owners_sub_style_survives_its_arms_cooldown_with_a_warning() -> None:
    """Review 2026-11-26: the cooldown filtered before the owner's sub-style, so choosing
    the same style twice within 72 h found nothing. The cooled arms of the chosen style
    are kept as the fallback, and the cycle says so."""
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        first = run_allocation_cycle(
            session, _request(slot_count=1, subgenre="deep_work_chillstep",
                              activation_state=AUTONOMOUS),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=NOW)
        assert _picked_subgenre(first) == "deep_work_chillstep"
        later = NOW + timedelta(hours=1)
        again = run_allocation_cycle(
            session, _request(slot_count=1, subgenre="deep_work_chillstep",
                              activation_state=AUTONOMOUS, as_of=later),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=later)
        assert _picked_subgenre(again) == "deep_work_chillstep"
        assert ReasonCode.OWNER_SUBGENRE_COOLDOWN_RELAXED.value in again.warnings
        assert ReasonCode.OWNER_SUBGENRE_UNAVAILABLE.value not in again.warnings


def _start_runs(session: Session, result: object, *, at: datetime,
                state: str = "GENERATING") -> None:
    """The pipeline starts a run for each directive: channel memory counts it as a video
    in flight (variety plan 2026-11-28 §1.1)."""
    from plm_platform.pipeline.store import PIPELINE_METADATA, pipeline_runs

    PIPELINE_METADATA.create_all(session.connection())
    for directive in result.directives:  # type: ignore[attr-defined]
        session.execute(pipeline_runs.insert().values(
            workflow_id=f"wf-{directive.directive_id}", directive_id=directive.directive_id,
            brand_id="longform_signal", state=state, last_sequence=1, created_at=at,
            updated_at=at))


def test_autonomous_picks_rotate_sub_styles_even_when_one_has_many_arms() -> None:
    """Owner 2026-11-09: future garage has three strong arms, so arm cooldowns alone let
    P2 pick it again and again. The sub-styles of the last three videos in channel memory
    (runs in flight included) are skipped instead."""
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        picked = []
        for day in range(4):
            at = NOW + timedelta(days=5 * day)
            result = run_allocation_cycle(
                session, _request(slot_count=1, activation_state=AUTONOMOUS, as_of=at),
                settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=at)
            picked.append(_picked_subgenre(result))
            _start_runs(session, result, at=at)
            if day in (1, 2):
                assert ReasonCode.SUBGENRE_RECENTLY_USED.value in result.warnings
        assert len(set(picked[:3])) == 3
        # three sub-styles, all three recent: the memory gives way
        assert ReasonCode.SUBGENRE_MEMORY_RELAXED.value in result.warnings


def test_a_cancelled_run_is_not_a_recent_video() -> None:
    """Channel memory never counts a cancelled run (the old directive memory did)."""
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        first = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=NOW)
        _start_runs(session, first, at=NOW, state="CANCELLED")
        later = NOW + timedelta(days=5)
        again = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS, as_of=later),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=later)
        assert _picked_subgenre(again) == _picked_subgenre(first)
        assert ReasonCode.SUBGENRE_RECENTLY_USED.value not in again.warnings


def test_the_memory_gives_way_when_only_recent_sub_styles_are_left() -> None:
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        only_garage = FOCUS_ARMS[:3]
        first = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS),
            settings=SETTINGS, market=_snapshot(*only_garage), now=NOW)
        _start_runs(session, first, at=NOW)
        later = NOW + timedelta(days=5)
        result = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS, as_of=later),
            settings=SETTINGS, market=_snapshot(*only_garage), now=later)
        assert len(result.directives) == 1
        assert ReasonCode.SUBGENRE_MEMORY_RELAXED.value in result.warnings


def test_sub_styles_the_studio_names_as_recent_are_avoided_too() -> None:
    """P3 knows the sub-style it chose for an arm that names none; the Studio passes the
    latest videos' sub-styles so P2 skips them although its own picks named none."""
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        result = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS,
                              avoid_subgenres=("future_garage_focus", "minimal_pulse")),
            settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=NOW)
        assert _picked_subgenre(result) == "deep_work_chillstep"
        assert ReasonCode.SUBGENRE_RECENTLY_USED.value in result.warnings


def _performance(**styles: tuple[float, int, str]) -> object:
    """Channel results per sub-style: (watch minutes per 1,000 impressions, impressions,
    verdict), against three neutral videos with no sub-style."""
    from plm_platform.channel_performance import MeasuredVideo, score_styles

    videos = [MeasuredVideo(f"n{i}", None, "ok", 20, 1000, 250.0) for i in range(3)]
    videos += [MeasuredVideo(f"v-{name}", name, verdict, 10, impressions, wti)
               for name, (wti, impressions, verdict) in styles.items()]
    return score_styles(videos)


def _picks(monkeypatch: pytest.MonkeyPatch, performance: object, *, cycles: int = 24,
           **request: object) -> list[str | None]:
    import autonomous_ar.decisioning.cycle as cycle_module

    monkeypatch.setattr(cycle_module, "load_channel_performance",
                        lambda *_a, **_k: performance)
    picked = []
    for index in range(cycles):  # a fresh channel each time: no cooldown carries over
        with ar_session(create_ar_engine()) as session:
            _seed_policy(session)
            at = NOW + timedelta(minutes=index)
            result = run_allocation_cycle(
                session, _request(slot_count=1, activation_state=AUTONOMOUS, as_of=at,
                                  **request),
                settings=SETTINGS, market=_snapshot(*FOCUS_ARMS), now=at)
            picked.append(_picked_subgenre(result))
            if performance.measured_videos:  # type: ignore[attr-defined]
                assert ReasonCode.CHANNEL_PERFORMANCE_APPLIED.value in result.warnings
    return picked


def test_youtube_results_per_sub_style_steer_p2s_pick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-12-04: when P2 picks, a sub-style whose videos earned far more watch
    minutes per impression is picked more often, one that earned far less less often."""
    from plm_platform.channel_performance import EMPTY

    plain = _picks(monkeypatch, EMPTY)
    steered = _picks(monkeypatch, _performance(
        deep_work_chillstep=(2500.0, 20000, "ok"), future_garage_focus=(25.0, 20000, "ok")))
    assert steered.count("deep_work_chillstep") > plain.count("deep_work_chillstep")
    assert steered.count("future_garage_focus") < plain.count("future_garage_focus")


def test_a_double_down_sub_style_is_not_avoided_as_recent(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The growth spec's double_down ("make 2-3 sibling videos") outranks the recent-styles
    rule for that sub-style only."""
    picked = _picks(monkeypatch, _performance(minimal_pulse=(900.0, 3000, "double_down")),
                    cycles=6, avoid_subgenres=("future_garage_focus", "minimal_pulse"))
    assert "future_garage_focus" not in picked
    assert "minimal_pulse" in picked


def test_only_the_owners_length_choice_reaches_the_brief() -> None:
    """Studio Start with a length (owner 2026-11-10): the brief carries it. An arm's own
    bucket (from P1 title words) never does, so a run without a choice gets P3's default."""
    long_arm = ContentArm(
        arm_id="long-1",
        dimensions=ArmDimensions(genre="focus_electronic", subgenre="minimal_pulse",
                                 use_cases=("study_focus",), language=None,
                                 vocal_mode="instrumental", duration_bucket="45_75m"),
        p1_score=90.0, p1_confidence=0.7, component_scores=dict(FULL),
        observation_count=5, source_count=2, as_of=NOW, score_version="p1-v1",
        freshness_seconds=0.0)
    engine = create_ar_engine()
    with ar_session(engine) as session:
        _seed_policy(session)
        chosen = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS,
                              duration_bucket="90_120m"),
            settings=SETTINGS, market=_snapshot(long_arm), now=NOW)
        assert chosen.directives[0].brief.duration_bucket == "90_120m"
    with ar_session(create_ar_engine()) as session:
        _seed_policy(session)
        unchosen = run_allocation_cycle(
            session, _request(slot_count=1, activation_state=AUTONOMOUS),
            settings=SETTINGS, market=_snapshot(long_arm), now=NOW)
        assert unchosen.directives[0].arm_id == "long-1"
        assert unchosen.directives[0].brief.duration_bucket is None
