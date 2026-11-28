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

from tests.support.channel_memory_db import insert_row, seed_in_flight, seed_upload

pytestmark = pytest.mark.integration


@pytest.fixture
def conn() -> Iterator[sa.Connection]:
    """A connection to the migrated test database inside one transaction that is rolled
    back: the test writes its rows and leaves nothing behind. It creates and drops no
    table (the shared integration database is migrated; dropping its tables broke every
    later test)."""
    from plm_platform.config import load_settings
    from plm_platform.db import build_engine

    # Process environment or .env (CI writes .env), as every integration test reads it.
    engine = build_engine(load_settings())  # the project's driver (psycopg 3)
    connection = engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        transaction.rollback()
        connection.close()
        engine.dispose()


def test_channel_memory_reads_postgres(conn: sa.Connection) -> None:
    directive = "6f1c7d1e-0000-4000-8000-000000000009"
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
