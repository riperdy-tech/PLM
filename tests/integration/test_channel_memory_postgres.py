"""Channel memory's plain SQL on PostgreSQL (the unit tests run it on SQLite).

The uuid id of P2's directives, the quoted ``window`` column, the expanding IN lists and
the JSON columns behave differently on the two; this reads one upload, one run in flight
and one cancelled run on a disposable database.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from plm_platform.channel_memory import brand_for_directive, load_channel_memory

from tests.support.channel_memory_db import SCHEMAS, insert_row, seed_in_flight, seed_upload

pytestmark = pytest.mark.integration


@pytest.fixture
def engine() -> Iterator[sa.Engine]:
    from analytics.storage.models import ANALYTICS_METADATA
    from autonomous_ar.storage.models import AR_METADATA
    from experiments.storage.models import EXPERIMENTS_METADATA
    from media_factory.storage.models import MEDIA_METADATA
    from plm_platform.config import load_settings
    from plm_platform.db import build_engine
    from plm_platform.pipeline.store import PIPELINE_METADATA
    from youtube_publishing.storage.models import YOUTUBE_METADATA

    # Process environment or .env (CI writes .env), as every integration test reads it.
    engine = build_engine(load_settings())  # the project's driver (psycopg 3)
    metadata = (AR_METADATA, PIPELINE_METADATA, EXPERIMENTS_METADATA, MEDIA_METADATA,
                YOUTUBE_METADATA, ANALYTICS_METADATA)
    with engine.begin() as conn:
        for schema in SCHEMAS:
            conn.exec_driver_sql(f"create schema if not exists {schema}")
    for meta in metadata:
        meta.create_all(engine)
    try:
        yield engine
    finally:
        for meta in reversed(metadata):
            meta.drop_all(engine)
        engine.dispose()


def test_channel_memory_reads_postgres(engine: sa.Engine) -> None:
    directive = "6f1c7d1e-0000-4000-8000-000000000009"
    with engine.begin() as conn:
        seed_upload(conn, 1, subgenre="minimal_pulse", views=42,
                    songs=[{"lead": "felt_piano", "texture": "quiet room tone",
                            "energy_shape": "steady even flow"}])
        seed_in_flight(conn, 2, state="CANCELLED", subgenre="organic_electronic")
        insert_row(conn, "ar", "ar_production_directive", id=directive,
                   decision_id="6f1c7d1e-0000-4000-8000-00000000000a",
                   brief_json={"subgenre": "downtempo_synth"},
                   created_at=datetime(2026, 11, 3, tzinfo=UTC))
        seed_in_flight(conn, 3, designed=False, directive_id=directive)
        rows = load_channel_memory(conn, brand_id="brand_a")
        assert brand_for_directive(conn, directive) == "brand_a"
    assert [(r.state, r.subgenre) for r in rows] == [
        ("in_flight", "downtempo_synth"), ("uploaded", "minimal_pulse")]
    uploaded = rows[1]
    assert uploaded.results is not None and uploaded.results.views == 42
    assert uploaded.arrangement[0].combo == ("felt_piano", "quiet room tone",
                                             "steady even flow")
    assert uploaded.at == datetime(2026, 11, 2, tzinfo=UTC)
