"""Gate R3 support: the compose Temporal and PostgreSQL, reviewers.

Every run uses a fresh directive id, so its workflow id, idempotency keys, hold subjects
and transition rows are its own. The append-only tables (``ops.pipeline_transitions``,
``ops.exception_events``) keep their rows by design.

The in-process worker serves ``TaskQueue.PIPELINE_ACCEPTANCE``, which no deployed worker
polls, so the compose ``pipeline-worker`` (HTTP activities) never picks up a gate run.
Skips with the reason when Temporal or PostgreSQL is unreachable.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
import pytest_asyncio
import sqlalchemy as sa
from plm_contracts import ExecutionPolicy
from plm_platform.config import Settings, SettingsError, load_settings
from plm_platform.db import build_engine, database_url
from plm_platform.exceptions import ExceptionQueue, StaticReviewerDirectory
from plm_platform.execution import ExecutionSettings, ExternalWriteGuard, WriteAuthorization
from plm_platform.pipeline.activities import PlatformOperations, build_activities
from plm_platform.pipeline.client import pipeline_workflow_id, start_pipeline
from plm_platform.pipeline.mock import MockPhaseSteps, ScriptedStep
from plm_platform.pipeline.states import PAID_STEP_CAPABILITIES, Step
from plm_platform.pipeline.store import PipelineStore, StoredTransition
from plm_platform.pipeline.types import PipelineOptions, PipelineStatus
from plm_platform.pipeline.workflow import PipelineWorkflow
from plm_platform.temporal import TaskQueue, connect_client, create_worker
from sqlalchemy.orm import Session, sessionmaker
from temporalio.client import Client, WorkflowHandle
from temporalio.worker import Worker

REPO_ROOT = Path(__file__).resolve().parents[3]
QUEUE = TaskQueue.PIPELINE_ACCEPTANCE
SET_BY = "pipeline-gate-test"
REVIEWERS = {
    "rita": ["rights_reviewer"],
    "olga": ["budget_owner"],
    "admin": ["admin"],
    "counsel": ["rights_counsel"],
    "pia": ["production_owner"],
    "otto": ["platform_owner"],
}
OPTIONS = PipelineOptions(step_start_to_close_seconds=120.0, step_heartbeat_seconds=5.0,
                          step_maximum_attempts=5, platform_start_to_close_seconds=30.0,
                          platform_maximum_attempts=5, require_publish_approval=False)
"""The gate tests drive past the upload unattended; the approval hold has its own test."""
WAIT_SECONDS = 60.0


def _settings() -> Settings:
    try:
        return load_settings(dotenv_path=REPO_ROOT / ".env")
    except SettingsError as exc:
        pytest.skip(f"no usable configuration: {exc} - copy .env.example to .env")


@pytest.fixture(scope="module")
def settings() -> Settings:
    return _settings()


@pytest.fixture(scope="module")
def factory(settings: Settings) -> Iterator[sessionmaker[Session]]:
    url = database_url(settings)
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        psycopg.connect(dsn, connect_timeout=3).close()
    except Exception as exc:  # noqa: BLE001 - any failure means "not reachable"
        pytest.skip(f"postgres not reachable at {url.host}:{url.port} - {exc}; "
                    "start it with: docker compose up -d --wait postgres")
    engine = build_engine(settings)
    assert sa.inspect(engine).has_table("pipeline_transitions", schema="ops"), (
        "ops.pipeline_transitions is missing: the integration tier assumes a migrated "
        "database (run `plm migrate`)"
    )
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest_asyncio.fixture
async def client(settings: Settings) -> AsyncIterator[Client]:
    try:
        async with asyncio.timeout(10):
            temporal = await connect_client(settings)
    except Exception as exc:  # noqa: BLE001 - any failure means "not reachable"
        pytest.skip(f"temporal not reachable at {settings.temporal_host} - {exc}; "
                    "start it with: docker compose up -d --wait temporal")
    yield temporal


@pytest.fixture
def platform(factory: sessionmaker[Session]) -> PlatformOperations:
    return PlatformOperations(
        factory, queue=ExceptionQueue(reviewers=StaticReviewerDirectory(REVIEWERS)))


def guarded_steps(scripts: dict[Step, ScriptedStep], *,
                  authorized: tuple[str, ...] = tuple(PAID_STEP_CAPABILITIES.values()),
                  ) -> MockPhaseSteps:
    """Mock steps whose paid steps behave like a phase guarding a *live* write: the
    phase's guard (live policy, an operator authorization per capability in
    ``authorized``) decides each write under the step's idempotency key (R5)."""
    capabilities = tuple(PAID_STEP_CAPABILITIES.values())
    granted = datetime(2026, 1, 1, tzinfo=UTC)
    guard = ExternalWriteGuard(
        ExecutionSettings(policies=dict.fromkeys(capabilities, ExecutionPolicy.LIVE)),
        authorizations=[WriteAuthorization(capability=c, granted_by=SET_BY, granted_at=granted)
                        for c in authorized])
    return MockPhaseSteps(scripts, guard=guard)


def new_run() -> tuple[str, str]:
    """(directive_id, workflow_id) for a fresh run."""
    directive_id = f"gate-{uuid.uuid4().hex[:16]}"
    return directive_id, pipeline_workflow_id(directive_id)


def worker_for(client: Client, steps: MockPhaseSteps, platform: PlatformOperations,
               identity: str | None = None) -> Worker:
    options: dict[str, Any] = {} if identity is None else {"identity": identity}
    return create_worker(client, QUEUE, workflows=[PipelineWorkflow],
                         activities=build_activities(steps, platform), **options)


@asynccontextmanager
async def running(worker: Worker) -> AsyncIterator[Worker]:
    task = asyncio.create_task(worker.run())
    try:
        yield worker
    finally:
        await worker.shutdown()
        await asyncio.gather(task, return_exceptions=True)


async def start_run(client: Client, directive_id: str, workflow_id: str
                    ) -> WorkflowHandle[Any, Any]:
    handle = await start_pipeline(client, directive_id=directive_id, brand_id="gate_brand",
                                  task_queue=QUEUE, options=OPTIONS)
    assert handle.id == workflow_id
    return handle


async def status(handle: WorkflowHandle[Any, Any]) -> PipelineStatus:
    result: PipelineStatus = await handle.query(PipelineWorkflow.status)
    return result


async def wait_until(handle: WorkflowHandle[Any, Any],
                     predicate: Callable[[PipelineStatus], bool],
                     what: str) -> PipelineStatus:
    deadline = asyncio.get_running_loop().time() + WAIT_SECONDS
    last: PipelineStatus | None = None
    while asyncio.get_running_loop().time() < deadline:
        last = await status(handle)
        if predicate(last):
            return last
        await asyncio.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}; last status {last}")


async def signal_and_wait(handle: WorkflowHandle[Any, Any],
                          send: Callable[[], Awaitable[None]]) -> PipelineStatus:
    """Send a signal and wait until the workflow has recorded its decision."""
    before = (await status(handle)).sequence
    await send()
    return await wait_until(handle, lambda s: s.sequence > before, "the signal's decision")


def transitions(factory: sessionmaker[Session], workflow_id: str) -> list[StoredTransition]:
    with factory() as session:
        return PipelineStore().transitions(session, workflow_id)
