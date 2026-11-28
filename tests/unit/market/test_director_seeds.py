"""Claude's weekly P1 search terms (variety plan 2026-11-28 §2.7).

A fake runner stands in for the ``claude`` CLI. Claude only proposes (a ``SeedProposer``);
P1's own ``propose_from_observations`` validates each term with ``validate_candidate_seed``,
caps the expansion and stores the accepted ones with their lineage, through the shared
database session the host job opens (P1's container has no CLI).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from market_intelligence.collection.seed_expansion import propose_from_observations
from market_intelligence.domain.entities import NormalizedObservation
from market_intelligence.domain.enums import ConnectorType, ProviderName, QueryType
from market_intelligence.storage import repositories
from plm_platform.dashboard import director_seeds
from plm_platform.dashboard.director import DirectorUnavailable
from plm_platform.dashboard.director_seeds import ClaudeSeedProposer, run_propose_seeds
from sqlalchemy.orm import Session

from tests.unit.test_dashboard_director import NOW, FakeRunner, _director, _log

OBS_1 = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
OBS_2 = "3f2504e0-4f89-41d3-9a0c-0305e82c3302"
TITLES = ["Future Garage for Late Night Coding | 2 Hours", "Chillstep Deep Work Mix"]


def _seed(term: str, sources: list[int], confidence: float = 0.8,
          query_type: str = "use_case") -> dict[str, Any]:
    return {"term": term, "query_type": query_type, "confidence": confidence,
            "sources": sources}


ANSWER = {"seeds": [_seed("night coding music", [0]),
                    _seed("chillstep deep work", [1, 0], 0.9, "music_genre"),
                    _seed("focus music", [0]),  # a bootstrap seed: a duplicate
                    _seed("garage beats", [0], 0.2)],  # below the confidence floor
          "review": "Coding at night and chillstep for deep work recur."}


def _source(session: Session) -> str:
    source_id = repositories.upsert_source(
        session, provider_name=ProviderName.YOUTUBE_DATA_API,
        connector_type=ConnectorType.DATA_API,
        base_identifier="https://www.googleapis.com/youtube/v3",
        configuration_version="p1-sources-v1")
    repositories.upsert_query(
        session, source_id=source_id, query_text="focus music",
        query_type=QueryType.USE_CASE, locale="en", country_code="US", language="english",
        seed_group="bootstrap", priority=50, query_version="p1-queries-v1")
    session.commit()
    return source_id


def _observations(source_id: str) -> list[NormalizedObservation]:
    """Oldest first, as P1 reads them: TITLES[0] is the newest, so Claude's title 0."""
    return [NormalizedObservation(entity_id=f"e{n}", source_id=source_id,
                                  raw_observation_id=raw,
                                  observed_at=NOW - timedelta(days=1 + n), text_title=title)
            for n, (raw, title) in enumerate(zip((OBS_1, OBS_2), TITLES, strict=True))][::-1]


@pytest.fixture
def observed(market_session: Session, monkeypatch: pytest.MonkeyPatch) -> str:
    source_id = _source(market_session)
    seen: list[Any] = []

    def load(session: Session, *, source_id: str, since: datetime) -> list[Any]:
        seen.append(since)
        return _observations(source_id)

    monkeypatch.setattr(director_seeds, "load_observations", load)
    return source_id


def test_the_proposer_keeps_lineage_and_model_fields() -> None:
    runner = FakeRunner(ANSWER)
    proposer = ClaudeSeedProposer(lambda s, p, sc: runner(s, p, sc, 1.0), model="sonnet",
                                  lineage={TITLES[0]: (OBS_1,), TITLES[1]: (OBS_2,)},
                                  existing=["focus music"])
    proposals = proposer(TITLES)
    (call,) = runner.calls
    assert "0: Future Garage" in call["prompt"] and "focus music" in call["prompt"]
    first, second = proposals[:2]
    assert first.term == "night coding music" and first.query_type is QueryType.USE_CASE
    assert first.source_observation_ids == (OBS_1,)
    assert second.source_observation_ids == (OBS_2, OBS_1)
    assert first.proposed_by_model == "claude_director"
    assert first.model_name == "sonnet" and first.model_version == "claude-test-model"
    assert "artist_adjacent_term" not in json.dumps(call["schema"])


def test_at_most_25_terms_are_proposed() -> None:
    many = {"seeds": [_seed(f"focus term {n}", [0]) for n in range(40)], "review": ""}
    runner = FakeRunner(many)
    proposer = ClaudeSeedProposer(lambda s, p, sc: runner(s, p, sc, 1.0), model="sonnet")
    assert len(proposer(TITLES)) == 25


def test_p1s_validation_decides_and_stores_the_lineage(market_session: Session,
                                                        observed: str) -> None:
    runner = FakeRunner(ANSWER)
    proposer = ClaudeSeedProposer(lambda s, p, sc: runner(s, p, sc, 1.0), model="sonnet",
                                  lineage={TITLES[0]: (OBS_1,), TITLES[1]: (OBS_2,)})
    decisions = propose_from_observations(
        market_session, source_id=observed, proposer=proposer, titles=TITLES,
        descriptions=(), parent_query_id=None)
    assert [d.accepted for d in decisions] == [True, True, False, False]
    assert "duplicate" in (decisions[2].reason or "")
    assert "confidence" in (decisions[3].reason or "")


def test_the_weekly_job_submits_accepted_terms_through_p1(tmp_path: Path,
                                                          market_session: Session,
                                                          observed: str) -> None:
    runner = FakeRunner(ANSWER)
    director = _director(tmp_path, runner)

    result = run_propose_seeds(market_session, director=director, now=NOW)

    assert [(r["term"], r["accepted"]) for r in result["seeds"]] == [
        ("night coding music", True), ("chillstep deep work", True),
        ("focus music", False), ("garage beats", False)]
    assert result["accepted"] == 2 and result["observations"] == 2
    stored = {row["query_text"]: row for row in repositories.load_queries(
        market_session, source_id=observed, active_only=False)}
    night = stored["night coding music"]
    assert night["seed_group"] == "expanded" and night["proposed_by_model"] == "claude_director"
    assert night["model_name"] == "sonnet" and night["model_version"] == "claude-test-model"
    assert night["proposal_confidence"] == pytest.approx(0.8)
    assert repositories.load_seed_evidence(market_session, str(night["id"])) == [OBS_1]
    (entry,) = _log(tmp_path)
    assert entry["what"] == "seed_terms" and entry["ok"] and entry["accepted"] == 2

    # Weekly: a second run within seven days asks Claude nothing; --force runs again.
    again = run_propose_seeds(market_session, director=director, now=NOW + timedelta(days=3))
    assert again["skipped"] and len(runner.calls) == 1
    run_propose_seeds(market_session, director=director, now=NOW + timedelta(days=3),
                      force=True)
    assert len(runner.calls) == 2


def test_a_dry_run_writes_nothing(tmp_path: Path, market_session: Session,
                                  observed: str) -> None:
    runner = FakeRunner(ANSWER)
    director = _director(tmp_path, runner)
    result = run_propose_seeds(market_session, director=director, now=NOW, dry_run=True)
    assert result["dry_run"] and result["accepted"] == 2
    texts = {row["query_text"] for row in repositories.load_queries(
        market_session, source_id=observed, active_only=False)}
    assert texts == {"focus music"}
    run_propose_seeds(market_session, director=director, now=NOW)  # not counted as a run
    assert len(runner.calls) == 2


def test_when_claude_fails_nothing_is_submitted(tmp_path: Path, market_session: Session,
                                                observed: str) -> None:
    director = _director(tmp_path, FakeRunner(DirectorUnavailable("timeout", "no answer")))
    result = run_propose_seeds(market_session, director=director, now=NOW)
    assert "timeout" in result["error"]
    texts = {row["query_text"] for row in repositories.load_queries(
        market_session, source_id=observed, active_only=False)}
    assert texts == {"focus music"}
    (entry,) = _log(tmp_path)
    assert entry["ok"] is False and entry["fallback"]


def test_the_cli_runs_the_job_in_one_market_session(tmp_path: Path, market_session: Session,
                                                     observed: str,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from plm_platform import db
    from plm_platform.cli import app
    from plm_platform.dashboard import director as director_module
    from typer.testing import CliRunner

    runner = FakeRunner(ANSWER)
    monkeypatch.setattr(director_module, "director_from_env",
                        lambda **_: _director(tmp_path, runner))

    @contextmanager
    def market(schema: str) -> Any:
        assert schema == "market"
        yield market_session

    monkeypatch.setattr(db, "scoped_session", market)
    done = CliRunner().invoke(app, ["studio", "propose-seeds", "--dry-run"])
    assert done.exit_code == 0, done.output
    assert json.loads(done.output)["accepted"] == 2 and len(runner.calls) == 1

    monkeypatch.setattr(director_module, "director_from_env",
                        lambda **_: director_module.Director(runner=None))
    off = CliRunner().invoke(app, ["studio", "propose-seeds"])
    assert off.exit_code == 1 and "off" in off.output
