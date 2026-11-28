"""P4 measures each stored song once for P6's sound checks (variety plan 1.3), and a
failure there never fails the import."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from music_factory.domain.enums import PlanStatus
from music_factory.generation.engine import GenerationEngine
from music_factory.generation.planner import plan_generation
from music_factory.ingestion.p3_adapter import adapt_track_spec
from music_factory.storage.artifacts import InMemoryArtifactStorage
from music_factory.storage.repositories import list_artifacts_for_candidate
from plm_platform.clock import FixedClock
from sqlalchemy.orm import Session

from tests.support.music_db import music_db_session
from tests.unit.music.test_generation_engine import FIXED_NOW, SAMPLE_C3_SPEC


def _spec() -> Any:
    return adapt_track_spec({**SAMPLE_C3_SPEC, "candidate_target": 1,
                             "requested_duration": 8,
                             "duration_range": {"min_seconds": 7, "max_seconds": 12}})


def test_each_stored_song_is_handed_to_the_feature_recorder_after_its_artifact() -> None:
    seen: list[tuple[str, datetime, int]] = []

    def recorder(session: Session, audio: bytes, *, now: datetime) -> bool:
        seen.append((hashlib.sha256(audio).hexdigest(), now,
                     len(result_artifacts(session))))
        return True

    def result_artifacts(session: Session) -> list[Any]:
        from music_factory.storage.models import audio_artifacts_table
        return list(session.execute(audio_artifacts_table.select()).all())

    spec = _spec()
    plan, variants = plan_generation(spec, created_at=FIXED_NOW)
    engine = GenerationEngine(clock=FixedClock(FIXED_NOW), storage=InMemoryArtifactStorage(),
                              song_features=recorder)
    with music_db_session() as session:
        result = engine.execute_plan(session, plan=plan, variants=variants, spec=spec)
        (candidate,) = result.candidates
        (artifact,) = list_artifacts_for_candidate(session, candidate.candidate_id)
    assert seen == [(artifact.sha256, FIXED_NOW, 1)]  # the artifact row exists already


def test_a_failing_feature_recorder_does_not_fail_the_import() -> None:
    def broken(session: Session, audio: bytes, *, now: datetime) -> bool:
        raise RuntimeError("extractor bug")

    spec = _spec()
    plan, variants = plan_generation(spec, created_at=FIXED_NOW)
    engine = GenerationEngine(clock=FixedClock(FIXED_NOW), storage=InMemoryArtifactStorage(),
                              song_features=broken)
    with music_db_session() as session:
        result = engine.execute_plan(session, plan=plan, variants=variants, spec=spec)
        assert result.status is PlanStatus.COMPLETED
        assert len(result.candidates) == 1 and len(result.artifacts) == 1


def test_the_service_entry_points_record_song_features() -> None:
    import inspect

    from music_factory import cli
    from music_factory.api import routes
    for module in (cli, routes):
        assert "song_features=record_song_features" in inspect.getsource(module)
