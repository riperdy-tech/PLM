"""The R5 pipeline steps over HTTP, against in-process ``httpx.MockTransport``s.

Proves, for each step, the requests it sends (paths, bodies, one idempotency key per
write, every instant from the request's ``requested_at``), how it reads the answers, and
how each refusal is classified: a write guard's 409 is :class:`ExternalWriteRefused`
naming its hold; work still in flight is :class:`StepNotReady` (retried); a missing fact
or configuration section is a non-retryable refusal; no amount is ever sent to P9's
measurement. It proves nothing about the phase services; their own tests and the
integration tests do.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from plm_platform.clock import stable_seed
from plm_platform.config import SettingsError
from plm_platform.pipeline.config import (
    PipelineConfig,
    PipelineConfigMissing,
    load_pipeline_config,
    parse_pipeline_config,
)
from plm_platform.pipeline.http import (
    ExternalWriteRefused,
    HttpPhaseSteps,
    PhaseClient,
    PhaseRequestRefused,
    StepNotReady,
)
from plm_platform.pipeline.states import Step
from plm_platform.pipeline.types import StepRequest
from plm_platform.pipeline.workflow import topup_count
from plm_platform.temporal import Phase, ValidationFailure

from tests.support.seams import media_package_fields, publication_fields

TOKEN = "unit-token"
NOW = datetime(2026, 11, 12, 9, 30, tzinfo=UTC)
PUBLISHED = "2026-10-15T09:30:00+00:00"
CONFIG = parse_pipeline_config({
    "publish": {"channel_id": "UC_test", "operating_mode": "private_only",
                "allow_simulated": True},
    "release": {"artist_name": "A", "label_name": "L", "copyright_line": "C",
                "publisher_line": "P", "territories": "WORLDWIDE",
                "release_date_offset_days": 2},
    "fx_rates": [{"base": "USD", "quote": "KRW", "rate": "1380.00", "source": "dev",
                  "as_of": "2026-01-01T00:00:00+00:00"}],
    "learning": {"slot_count": 3, "budget": 30.0, "policy_version": "p2-v1",
                 "activation_state": "AUTONOMOUS"},
})
Handler = Callable[[httpx.Request], httpx.Response]
C6 = json.loads(json.dumps(media_package_fields("cand-1", "cand-2",
                                                media_package_id="m1")))
EVENT = publication_fields(media_package_id="m1", youtube_video_id="yt1",
                           published_at=PUBLISHED)


class World:
    """Records every request; answers from per-path handlers."""

    def __init__(self) -> None:
        self.requests: list[tuple[Phase, httpx.Request]] = []
        self.routes: dict[tuple[str, str], Callable[[httpx.Request], Any]] = {}

    def on(self, method: str, path: str, answer: Any) -> None:
        if callable(answer):
            self.routes[(method, path)] = answer
            return

        def fixed(_request: httpx.Request) -> Any:
            return answer

        self.routes[(method, path)] = fixed

    def handler(self, phase: Phase) -> Handler:
        def handle(request: httpx.Request) -> httpx.Response:
            assert request.headers["X-PLM-Service-Token"] == TOKEN
            self.requests.append((phase, request))
            answer = self.routes.get((request.method, request.url.path))
            if answer is None:
                raise AssertionError(f"unexpected {request.method} {request.url.path}")
            result = answer(request)
            if isinstance(result, httpx.Response):
                return result
            return httpx.Response(200, json=result)
        return handle

    def steps(self, config: PipelineConfig = CONFIG) -> HttpPhaseSteps:
        return HttpPhaseSteps({
            phase: PhaseClient(phase, httpx.Client(base_url="http://phase.test",
                                                   transport=httpx.MockTransport(
                                                       self.handler(phase))), token=TOKEN)
            for phase in Phase
        }, config=config)

    def sent(self, method: str, path: str) -> list[httpx.Request]:
        return [r for _, r in self.requests if r.method == method and r.url.path == path]


def _request(step: Step, inputs: dict[str, Any], key: str | None = None) -> StepRequest:
    return StepRequest(workflow_id="pipeline.dir-1", directive_id="dir-1", brand_id="brand",
                       step=step.value, idempotency_key=key or f"pipeline.dir-1:{step.value}",
                       requested_at=NOW, inputs=inputs)


def _body(request: httpx.Request) -> Any:
    return json.loads(request.content)


ASSEMBLED = {"packages": [{"media_package_id": "m1", "p3_package_id": "p1"}],
             "media_package_ids": ["m1"]}
RECEIPTS = [{"capability": "youtube.upload", "idempotency_key": "k:youtube.upload",
             "decision": "simulate", "reason": "mock_provider"},
            {"capability": "youtube.thumbnail", "idempotency_key": "k:youtube.thumbnail",
             "decision": "simulate", "reason": "mock_provider"}]


# -- upload ----------------------------------------------------------------------------------


def _upload_world(answer: Any) -> World:
    world = World()
    world.on("GET", "/media/packages/m1/c6", C6)
    world.on("POST", "/youtube/publish", answer)
    return world


def test_upload_publishes_the_c6_package_on_the_configured_channel() -> None:
    world = _upload_world({"attempt_id": "att-1", "manifest_id": "man-1", "state": "verified",
                           "youtube_video_id": "yt1", "publication_event": EVENT,
                           "external_writes": RECEIPTS})
    result = asyncio.run(world.steps().upload(_request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    (publish,) = world.sent("POST", "/youtube/publish")
    assert _body(publish) == {"media_package": C6, "channel_id": "UC_test",
                              "operating_mode": "private_only"}
    assert publish.headers["Idempotency-Key"] == "pipeline.dir-1:upload/publish/m1"
    (publication,) = result.outputs["publications"]
    assert publication["youtube_video_id"] == "yt1" and publication["attempt_id"] == "att-1"
    assert publication["published_at"] == PUBLISHED and publication["p3_package_id"] == "p1"
    assert result.outputs["external_writes"] == [{**r, "media_package_id": "m1"}
                                                 for r in RECEIPTS]
    assert result.cost is None  # P7 reports no money; the spend is in the ledger
    # P7 uploads inside this call (821 MB took six minutes, 2026-11-09): the read
    # timeout is the long bounded one, not the client's default seconds.
    assert publish.extensions["timeout"]["read"] == HttpPhaseSteps.PUBLISH_TIMEOUT_SECONDS
    assert 600 < HttpPhaseSteps.PUBLISH_TIMEOUT_SECONDS


def test_upload_turns_a_guard_refusal_into_its_hold() -> None:
    world = _upload_world(lambda r: httpx.Response(409, json={"detail": {
        "code": "external_write_deny", "field_paths": [],
        "message": "youtube.upload not performed: authorization_expired"}}))
    with pytest.raises(ExternalWriteRefused) as raised:
        asyncio.run(world.steps().upload(_request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    assert raised.value.details["hold_reason_code"] == "EXTERNAL_WRITE_NOT_AUTHORIZED"

    intent = _upload_world({"attempt_id": "att-1", "manifest_id": "man-1",
                            "state": "intent_recorded", "external_writes": [
                                {**RECEIPTS[0], "decision": "record_intent",
                                 "reason": "policy_dry_run"}]})
    with pytest.raises(ExternalWriteRefused) as raised:
        asyncio.run(intent.steps().upload(_request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    assert raised.value.details["hold_reason_code"] == "EXTERNAL_WRITE_NOT_AUTHORIZED"
    assert raised.value.guard_reason == "policy_dry_run"

    failed = _upload_world({"attempt_id": "att-1", "manifest_id": "man-1",
                            "state": "failed_permanent", "error": "boom"})
    with pytest.raises(ValidationFailure, match="did not publish"):
        asyncio.run(failed.steps().upload(_request(Step.UPLOAD, {"assemble": ASSEMBLED})))


def test_upload_waits_for_youtube_processing_without_uploading_again(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-11-17: a 104-minute video was still processing when its upload returned, and
    the run held. The step now asks P7 again (P7 resumes the attempt, no re-upload)."""
    clock = [0.0]
    monkeypatch.setattr(HttpPhaseSteps, "_monotonic", staticmethod(lambda: clock[0]))
    monkeypatch.setattr(HttpPhaseSteps, "_sleep",
                        staticmethod(lambda s: clock.__setitem__(0, clock[0] + s)))
    processing = {"attempt_id": "att-1", "manifest_id": "man-1", "state": "failed_retryable",
                  "youtube_video_id": "yt1",
                  "error": "YouTube processing is not yet confirmed succeeded"}
    answers = [processing, processing, {"attempt_id": "att-1", "manifest_id": "man-1",
                                        "state": "verified", "youtube_video_id": "yt1",
                                        "publication_event": EVENT, "external_writes": []}]
    world = _upload_world(lambda r: answers.pop(0))
    result = asyncio.run(world.steps().upload(_request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    assert result.outputs["publications"][0]["youtube_video_id"] == "yt1"
    sent = world.sent("POST", "/youtube/publish")
    assert len(sent) == 3 and len({r.headers["Idempotency-Key"] for r in sent}) == 1
    assert clock[0] == 2 * HttpPhaseSteps.PROCESSING_POLL_SECONDS

    # Still processing at the step's deadline: the run holds as before (Try again).
    clock[0] = 0.0
    stuck = _upload_world(processing)
    with pytest.raises(ValidationFailure, match="not yet confirmed"):
        asyncio.run(stuck.steps().upload(_request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    assert clock[0] < HttpPhaseSteps.PROCESSING_DEADLINE_SECONDS
    assert len(stuck.sent("POST", "/youtube/publish")) > 3


assert CONFIG.publish is not None
STRICT = dataclasses.replace(CONFIG, publish=dataclasses.replace(
    CONFIG.publish, allow_simulated=False))


def test_a_simulated_publication_holds_unless_the_configuration_allows_it() -> None:
    """A mock provider's ``simulate`` is not a publication: the run would go PUBLISHED
    and P2 would learn from a video nobody can see. It holds as SIMULATED_PUBLICATION
    (default), or passes only where the configuration opts in (tests, demo stacks)."""
    parsed = parse_pipeline_config({"publish": {
        "channel_id": "UC_x", "operating_mode": "private_only"}}).publish
    assert parsed is not None and parsed.allow_simulated is False
    world = _upload_world({"attempt_id": "att-1", "manifest_id": "man-1", "state": "verified",
                           "youtube_video_id": "yt1", "publication_event": EVENT,
                           "external_writes": RECEIPTS})
    with pytest.raises(ExternalWriteRefused) as raised:
        asyncio.run(world.steps(STRICT).upload(
            _request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    assert raised.value.details["hold_reason_code"] == "SIMULATED_PUBLICATION"
    assert raised.value.capability == "youtube.upload"
    assert raised.value.guard_reason == "simulated_write"

    submit = World()
    submit.on("GET", "/media/packages/m1/c6", C6)
    for candidate in ("cand-1", "cand-2"):
        submit.on("GET", f"/qa/release-manifests/{candidate}", {"manifest_of": candidate})
    submit.on("POST", "/distribution/releases", lambda r: httpx.Response(201, json={
        "release_id": "rel-1", "status": "submitted", "isrcs": RECORD["isrcs"],
        "distribution_record": RECORD, "external_writes": [
            {"capability": "distribution.submit", "idempotency_key": "f:submit",
             "decision": "simulate", "reason": "mock_provider"}]}))
    with pytest.raises(ExternalWriteRefused) as raised:
        asyncio.run(submit.steps(STRICT).submit_distribution(
            _request(Step.SUBMIT_DISTRIBUTION, {"upload": PUBLICATIONS})))
    assert raised.value.details["hold_reason_code"] == "SIMULATED_PUBLICATION"
    assert raised.value.capability == "distribution.submit"
    with pytest.raises(SettingsError, match="allow_simulated"):
        parse_pipeline_config({"publish": {"channel_id": "UC_x", "operating_mode": "m",
                                           "allow_simulated": "yes"}})


def test_upload_and_submission_refuse_without_their_configuration() -> None:
    world = World()
    with pytest.raises(PipelineConfigMissing, match="publish"):
        asyncio.run(world.steps(PipelineConfig()).upload(
            _request(Step.UPLOAD, {"assemble": ASSEMBLED})))
    with pytest.raises(PipelineConfigMissing, match="release"):
        asyncio.run(world.steps(PipelineConfig()).submit_distribution(
            _request(Step.SUBMIT_DISTRIBUTION, {"upload": {"publications": []}})))
    assert world.requests == []


# -- submit_distribution -----------------------------------------------------------------------


PUBLICATIONS = {"publications": [{"media_package_id": "m1", "p3_package_id": "p1",
                                  "attempt_id": "att-1", "youtube_video_id": "yt1",
                                  "channel_id": "UC_test", "published_at": PUBLISHED,
                                  "publication_event": EVENT}]}
RECORD = {"release_id": "rel-1", "isrcs": ["USPLM2600001", "USPLM2600002"]}


def test_submission_sends_the_manifests_package_event_and_configured_release_facts() -> None:
    world = World()
    world.on("GET", "/media/packages/m1/c6", C6)
    for candidate in ("cand-1", "cand-2"):
        world.on("GET", f"/qa/release-manifests/{candidate}", {"manifest_of": candidate})
    world.on("POST", "/distribution/releases", lambda r: httpx.Response(201, json={
        "release_id": "rel-1", "status": "submitted", "isrcs": RECORD["isrcs"],
        "distribution_record": RECORD, "external_writes": [
            {"capability": "distribution.submit", "idempotency_key": "f:submit",
             "decision": "simulate", "reason": "mock_provider"}]}))
    result = asyncio.run(world.steps().submit_distribution(
        _request(Step.SUBMIT_DISTRIBUTION, {"upload": PUBLICATIONS})))
    (submit,) = world.sent("POST", "/distribution/releases")
    body = _body(submit)
    assert body["track_manifests"] == [{"manifest_of": "cand-1"}, {"manifest_of": "cand-2"}]
    assert body["media_package"] == C6 and body["publication"] == EVENT
    assert body["release_date"] == "2026-11-14"  # requested_at + the configured offset
    assert (body["artist_name"], body["label_name"], body["territories"]) == (
        "A", "L", "WORLDWIDE")
    assert submit.headers["Idempotency-Key"] == "pipeline.dir-1:submit_distribution/submit/m1"
    (release,) = result.outputs["releases"]
    assert release["isrcs"] == RECORD["isrcs"] and release["distribution_record"] == RECORD
    assert result.outputs["external_writes"][0]["media_package_id"] == "m1"


def test_a_disabled_distribution_submits_nothing_and_says_so() -> None:
    """``{"distribution": {"enabled": false}}`` (a YouTube-only channel; P8 is mock only):
    no P8 call, no receipt, and the outputs name the skip instead of a release."""
    world = World()
    config = parse_pipeline_config({"distribution": {"enabled": False}})
    assert config.distribution_enabled is False
    assert parse_pipeline_config({}).distribution_enabled is True
    result = asyncio.run(world.steps(config).submit_distribution(
        _request(Step.SUBMIT_DISTRIBUTION, {"upload": PUBLICATIONS})))
    assert result.outputs == {"releases": [], "external_writes": [],
                              "skipped": "distribution_disabled"}
    assert world.requests == []
    with pytest.raises(SettingsError, match="distribution.enabled"):
        parse_pipeline_config({"distribution": {"enabled": "no"}})


# -- await_processing ---------------------------------------------------------------------------


@pytest.mark.parametrize(("state", "error"), [
    ("processing", StepNotReady), ("thumbnail_pending", StepNotReady),
    ("failed_permanent", ValidationFailure), ("intent_recorded", ValidationFailure),
])
def test_processing_waits_for_in_flight_work_and_refuses_a_failed_attempt(
        state: str, error: type[Exception]) -> None:
    world = World()
    world.on("GET", "/youtube/attempts/att-1", {"state": state, "youtube_video_id": "yt1"})
    with pytest.raises(error):
        asyncio.run(world.steps().await_processing(
            _request(Step.AWAIT_PROCESSING, {"upload": PUBLICATIONS})))


def test_processing_reports_the_latest_publication_instant() -> None:
    world = World()
    second = {**PUBLICATIONS["publications"][0], "attempt_id": "att-2", "media_package_id": "m2"}
    world.on("GET", "/youtube/attempts/att-1", {"state": "verified", "youtube_video_id": "yt1",
                                                "published_at": PUBLISHED})
    world.on("GET", "/youtube/attempts/att-2", {"state": "verified", "youtube_video_id": "yt2",
                                                "published_at": "2026-10-16T00:00:00Z"})
    result = asyncio.run(world.steps().await_processing(_request(
        Step.AWAIT_PROCESSING,
        {"upload": {"publications": [*PUBLICATIONS["publications"], second]}})))
    assert result.outputs["published_at"] == "2026-10-16T00:00:00+00:00"
    assert [u["youtube_video_id"] for u in result.outputs["units"]] == ["yt1", "yt2"]


@pytest.mark.parametrize("p6_answer", [{"state": "started"}, httpx.Response(503)])
def test_live_videos_are_sent_to_the_archive_and_a_failure_never_fails_the_step(
        p6_answer: Any) -> None:
    """Owner 2026-11-27: once live, P6 archives the renders to the backup drive."""
    world = World()
    world.on("GET", "/youtube/attempts/att-1", {"state": "verified", "youtube_video_id": "yt1",
                                                "published_at": PUBLISHED})
    world.on("POST", "/media/archive", p6_answer)
    result = asyncio.run(world.steps().await_processing(
        _request(Step.AWAIT_PROCESSING, {"upload": PUBLICATIONS})))
    assert result.outputs["units"][0]["youtube_video_id"] == "yt1"
    (sent,) = world.sent("POST", "/media/archive")
    assert _body(sent) == {"media_package_ids": [
        PUBLICATIONS["publications"][0]["media_package_id"]]}


# -- evaluate_outcome ---------------------------------------------------------------------------


SNAPSHOT = {"provider_mode": "mock", "metrics": {
    "views": 3360, "watch_time_minutes": 21840.0, "average_view_duration_seconds": 390.0,
    "average_percentage_viewed": 18.0, "subscribers_gained": 13, "subscribers_lost": 1,
    "estimated_revenue": {"amount": "4.032000", "currency": "USD"}}}
STATEMENT = {"period": "2026-10", "period_start": PUBLISHED,
             "period_end": "2026-11-01T00:00:00+00:00", "currency": "USD",
             "raw_content": "isrc,release_id,streams,revenue\n",
             "source_reference": "mock_distributor:rel-1:2026-10",
             "rows": [{"isrc": "USPLM2600001", "streams": 1120, "revenue": "3.92"}]}
STATEMENTS = {"provider": "mock_distributor", "provider_mode": "mock",
              "statements": [STATEMENT, {**STATEMENT, "period": "2026-11"}]}
REWARD = {"experiment_id": "exp-1", "content_id": "yt1", "observation_window": "28d",
          "status": "mature", "arm_id": "arm-1", "normalized_reward": 0.81,
          "reward_version": "engagement-contribution-proxy-v1"}


def _cost(capability: str, amount: str | None, status: str, **context: str) -> dict[str, Any]:
    return {"capability": capability, "idempotency_key": f"k-{capability}",
            "decision": "execute" if status != "simulated" else "simulate", "status": status,
            "actual": None if amount is None else {"amount": amount, "currency": "USD"},
            "basis": None if amount is None else "provider_reported",
            "settled_at": "2026-10-14T00:00:00+00:00" if amount else None, "context": context}


def _evaluate_world() -> World:
    world = World()
    for path in ("/analytics/fx-rates", "/analytics/ingest/releases",
                 "/analytics/ingest/youtube", "/analytics/ingest/distributor",
                 "/analytics/ingest/cost"):
        world.on("POST", path, lambda r: httpx.Response(201, json={"ok": True}))
    world.on("GET", "/youtube/videos/yt1/analytics", SNAPSHOT)
    world.on("GET", "/distribution/releases/rel-1/statements", STATEMENTS)
    world.on("POST", "/analytics/evaluation/measure", REWARD)
    return world


def _evaluate_inputs(costs: list[dict[str, Any]]) -> dict[str, Any]:
    return {"outcome_horizon": "28d", "upload": PUBLICATIONS,
            "submit_distribution": {"releases": [{"media_package_id": "m1",
                                                  "release_id": "rel-1",
                                                  "isrcs": RECORD["isrcs"],
                                                  "distribution_record": RECORD}]},
            "costs": costs}


def test_evaluation_feeds_p9_measured_facts_and_never_an_amount_to_measure() -> None:
    world = _evaluate_world()
    costs = [_cost("music.generate", "2.50", "committed", p3_package_id="p1"),
             _cost("youtube.upload", "0", "simulated", media_package_id="m1"),
             _cost("distribution.submit", "1.00", "committed", media_package_id="m1"),
             _cost("music.generate", "9.99", "committed", p3_package_id="other")]
    result = asyncio.run(world.steps().evaluate_outcome(
        _request(Step.EVALUATE_OUTCOME, _evaluate_inputs(costs))))

    (fx,) = world.sent("POST", "/analytics/fx-rates")
    assert _body(fx)["rates"][0]["quote"] == "KRW"
    (link,) = world.sent("POST", "/analytics/ingest/releases")
    assert _body(link) == {"record": RECORD}
    (analytics,) = world.sent("GET", "/youtube/videos/yt1/analytics")
    assert analytics.url.params["as_of"] == NOW.isoformat()
    assert analytics.url.params["window"] == "28d"
    (snapshot,) = world.sent("POST", "/analytics/ingest/youtube")
    assert _body(snapshot)["source"] == "synthetic"  # a mock source is labelled
    assert _body(snapshot)["observed_at"] == NOW.isoformat()
    assert _body(snapshot)["estimated_revenue"] == "4.032000"
    (statement,) = world.sent("GET", "/distribution/releases/rel-1/statements")
    assert statement.url.params["as_of"] == NOW.isoformat()
    ingested = world.sent("POST", "/analytics/ingest/distributor")
    assert [_body(r)["period"] for r in ingested] == ["2026-10", "2026-11"]
    assert {_body(r)["received_at"] for r in ingested} == {NOW.isoformat()}
    assert _body(ingested[0])["rows"] == STATEMENT["rows"]
    assert _body(ingested[0])["provider"] == "mock_distributor"

    cost_bodies = sorted((_body(r) for r in world.sent("POST", "/analytics/ingest/cost")),
                         key=lambda b: b["category"])
    assert [(b["category"], Decimal(b["amount"]), b["entity_id"], b["period"])
            for b in cost_bodies] == [
        ("distribution", Decimal("1.00"), "yt1", "2026-10"),
        ("third_party_api", Decimal("2.50"), "yt1", "2026-10")]

    (measure,) = world.sent("POST", "/analytics/evaluation/measure")
    body = _body(measure)
    assert body == {"publication": EVENT, "isrcs": RECORD["isrcs"], "window": "28d",
                    "observed_at": NOW.isoformat(), "closed_by_source": False,
                    "quality_status": None}
    (reward,) = result.outputs["rewards"]
    assert (reward["content_id"], reward["status"]) == ("yt1", "mature")
    assert reward["measurement_source"] == "synthetic"


@pytest.mark.parametrize("status", ["reserved", "missing", "unreported"])
def test_evaluation_refuses_a_write_whose_cost_is_unknown(status: str) -> None:
    world = _evaluate_world()
    costs = [_cost("youtube.upload", None, status, media_package_id="m1")]
    with pytest.raises(ValidationFailure, match="cost_unknown"):
        asyncio.run(world.steps().evaluate_outcome(
            _request(Step.EVALUATE_OUTCOME, _evaluate_inputs(costs))))
    assert world.sent("POST", "/analytics/evaluation/measure") == []


YOUTUBE_ONLY = dataclasses.replace(CONFIG, distribution_enabled=False)


def _youtube_only_inputs() -> dict[str, Any]:
    costs = [_cost("youtube.upload", "0", "committed", media_package_id="m1")]
    return {**_evaluate_inputs(costs), "submit_distribution": {
        "releases": [], "external_writes": [], "skipped": "distribution_disabled"}}


def test_a_youtube_only_unit_is_measured_with_no_release_and_no_isrc() -> None:
    """Distribution disabled (review 2026-11-26 #35): nothing is linked or read from P8,
    and P9 is asked to measure with ``isrcs: []`` (it accepts that only for a configured
    YouTube-only channel with a valid non-monetized attestation)."""
    world = _evaluate_world()
    world.on("GET", "/youtube/videos/yt1/analytics",
             {**SNAPSHOT, "provider_mode": "real", "published_at": PUBLISHED})
    result = asyncio.run(world.steps(YOUTUBE_ONLY).evaluate_outcome(
        _request(Step.EVALUATE_OUTCOME, _youtube_only_inputs())))
    assert world.sent("POST", "/analytics/ingest/releases") == []
    assert world.sent("GET", "/distribution/releases/rel-1/statements") == []
    assert world.sent("POST", "/analytics/ingest/distributor") == []
    (snapshot,) = world.sent("POST", "/analytics/ingest/youtube")
    assert _body(snapshot)["source"] == "youtube_analytics"
    (measure,) = world.sent("POST", "/analytics/evaluation/measure")
    assert _body(measure)["isrcs"] == []
    assert result.outputs["rewards"][0]["measurement_source"] == "youtube_analytics"


def test_an_enabled_distribution_still_needs_its_release() -> None:
    world = _evaluate_world()
    with pytest.raises(ValidationFailure, match="no release was submitted"):
        asyncio.run(world.steps().evaluate_outcome(
            _request(Step.EVALUATE_OUTCOME, _youtube_only_inputs())))


def test_analytics_that_are_not_final_make_the_step_wait() -> None:
    world = _evaluate_world()
    world.on("GET", "/youtube/videos/yt1/analytics", httpx.Response(409, json={"detail": {
        "code": "analytics_not_final", "field_paths": [],
        "message": "final at 2026-11-15T08:00:00+00:00"}}))
    with pytest.raises(StepNotReady) as waiting:
        asyncio.run(world.steps(YOUTUBE_ONLY).evaluate_outcome(
            _request(Step.EVALUATE_OUTCOME, _youtube_only_inputs())))
    assert waiting.value.code == "analytics_not_final"
    assert world.sent("POST", "/analytics/evaluation/measure") == []


def test_the_measurement_starts_when_youtube_made_the_video_public() -> None:
    """P7 answers with YouTube's own publish time (review #33); P9 derives maturity from
    the publication it is sent, so that time replaces P7's completion time."""
    world = _evaluate_world()
    public_at = "2026-10-20T00:00:00+00:00"
    world.on("GET", "/youtube/videos/yt1/analytics",
             {**SNAPSHOT, "provider_mode": "real", "published_at": public_at})
    asyncio.run(world.steps(YOUTUBE_ONLY).evaluate_outcome(
        _request(Step.EVALUATE_OUTCOME, _youtube_only_inputs())))
    (measure,) = world.sent("POST", "/analytics/evaluation/measure")
    assert _body(measure)["publication"] == {**EVENT, "published_at": public_at}


def test_evaluation_refuses_a_unit_with_no_reported_write() -> None:
    world = _evaluate_world()
    with pytest.raises(ValidationFailure, match="cost is unknown"):
        asyncio.run(world.steps().evaluate_outcome(
            _request(Step.EVALUATE_OUTCOME, _evaluate_inputs([]))))


# -- dispatch_reward and learn ------------------------------------------------------------------


def _fact(status: str | None) -> dict[str, Any]:
    return {**{k: REWARD[k] for k in ("experiment_id", "content_id", "observation_window",
                                      "status")}, "delivery_status": status}


@pytest.mark.parametrize(("status", "outcome"), [
    ("delivered", None), ("pending", StepNotReady), ("uncertain", StepNotReady),
    ("failed", ValidationFailure), (None, ValidationFailure),
])
def test_dispatch_completes_only_when_p2_acknowledged(status: str | None,
                                                      outcome: type[Exception] | None) -> None:
    world = World()
    world.on("POST", "/analytics/rewards/dispatch", {"report": {"delivered": 1},
                                                     "facts": [_fact(status)]})
    request = _request(Step.DISPATCH_REWARD, {"evaluate_outcome": {"rewards": [REWARD]}})
    if outcome is not None:
        with pytest.raises(outcome):
            asyncio.run(world.steps().dispatch_reward(request))
        return
    result = asyncio.run(world.steps().dispatch_reward(request))
    assert result.outputs["delivery_status"] == "DELIVERED"
    (sent,) = world.sent("POST", "/analytics/rewards/dispatch")
    assert _body(sent)["facts"] == [{k: REWARD[k] for k in (
        "experiment_id", "content_id", "observation_window", "status")}]


def test_learning_updates_the_posterior_then_allocates_again_at_the_same_instant() -> None:
    world = World()
    world.on("POST", "/ar/update", {"applied": 1, "skipped_duplicate": 0, "quarantined": 0,
                                    "failed": 0})
    world.on("POST", "/ar/cycles", {"cycle_id": "cycle-2", "status": "completed"})
    result = asyncio.run(world.steps().learn(_request(
        Step.LEARN, {"dispatch_reward": {"delivery_status": "DELIVERED"}})))
    (update,) = world.sent("POST", "/ar/update")
    assert update.url.params["as_of"] == NOW.isoformat()
    (cycle,) = world.sent("POST", "/ar/cycles")
    assert _body(cycle) == {"brand_id": "brand", "slot_count": 3, "budget": 30.0,
                            "as_of": NOW.isoformat(), "policy_version": "p2-v1",
                            "activation_state": "AUTONOMOUS",
                            "random_seed": stable_seed("pipeline.learn", "pipeline.dir-1")}
    assert [r.url.path for _, r in world.requests] == ["/ar/update", "/ar/cycles"]
    assert result.provider_ids == {"next_cycle_id": "cycle-2"}
    with pytest.raises(ValidationFailure):
        asyncio.run(world.steps().learn(_request(Step.LEARN, {"dispatch_reward": {}})))
    with pytest.raises(PipelineConfigMissing, match="learning"):
        asyncio.run(world.steps(PipelineConfig()).learn(_request(
            Step.LEARN, {"dispatch_reward": {"delivery_status": "DELIVERED"}})))


# -- extend -------------------------------------------------------------------------------------


def test_extend_asks_p3_for_more_specs_under_the_rounds_key() -> None:
    world = World()
    world.on("POST", "/experiments/v1/packages/p1/extend", {
        "package_id": "p1", "extension_id": "ext-1", "idempotency_key": "k",
        "track_specs": [{"track_spec_id": "ts-9"}, {"track_spec_id": "ts-10"}],
        "remaining_extension_track_count": 4})
    key = "pipeline.dir-1:extend.r1.0"
    result = asyncio.run(world.steps().extend(
        _request(Step.EXTEND, {"p3_package_id": "p1", "count": 2}, key=key)))
    (sent,) = world.sent("POST", "/experiments/v1/packages/p1/extend")
    assert _body(sent) == {"count": 2, "idempotency_key": key}
    assert sent.headers["Idempotency-Key"] == key
    assert result.outputs["track_spec_ids"] == ["ts-9", "ts-10"]

    limited = World()
    limited.on("POST", "/experiments/v1/packages/p1/extend", lambda r: httpx.Response(
        409, json={"detail": {"code": "package_extension_limit_exceeded", "field_paths": [],
                              "message": "bound"}}))
    with pytest.raises(PhaseRequestRefused) as raised:
        asyncio.run(limited.steps().extend(
            _request(Step.EXTEND, {"p3_package_id": "p1", "count": 2})))
    assert raised.value.code == "package_extension_limit_exceeded"
    with pytest.raises(ValidationFailure, match="count"):
        asyncio.run(world.steps().extend(_request(Step.EXTEND, {"p3_package_id": "p1",
                                                                "count": 0})))


def test_a_top_up_covers_the_missing_seconds_with_the_shortest_track_plus_spare() -> None:
    assert topup_count(301, 150, 1) == 4
    assert topup_count(300, 150, 0) == 2
    assert topup_count(2700, 160, 1) == 18
    with pytest.raises(ValueError):
        topup_count(0, 150, 1)


# -- configuration ------------------------------------------------------------------------------


def test_configuration_is_optional_but_never_malformed(tmp_path: Any) -> None:
    absent = tmp_path / "none.env"
    assert load_pipeline_config(env={}, dotenv_path=absent) == PipelineConfig()
    dev = load_pipeline_config(
        env={"PLM_PIPELINE_CONFIG_FILE": "config/dev/pipeline.json"}, dotenv_path=absent)
    assert dev.publish is not None and dev.release is not None and dev.learning is not None
    assert dev.fx_rates[0].wire()["quote"] == "KRW"
    for broken, match in (({"publish": {"channel_id": ""}}, "publish.channel_id"),
                          ({"fx_rates": [{"base": "USD", "quote": "KRW", "rate": "x",
                                          "source": "s", "as_of": "2026-01-01T00:00:00Z"}]},
                           "rate"),
                          ({"fx_rates": [{"base": "USD", "quote": "KRW", "rate": "1",
                                          "source": "s", "as_of": "2026-01-01T00:00:00"}]},
                           "timezone"),
                          ({"learning": {"slot_count": 3, "budget": 0, "policy_version": "p",
                                         "activation_state": "A"}}, "budget")):
        with pytest.raises(SettingsError, match=match):
            parse_pipeline_config(broken)


def test_the_simulated_publication_hold_is_a_reviewable_platform_case() -> None:
    from plm_platform.exceptions import load_hold_class_policy
    classified = load_hold_class_policy().classify("SIMULATED_PUBLICATION")
    assert classified.mapped and classified.rule.hold_class.value == "REVIEWABLE_QUARANTINE"
    assert classified.rule.reviewer_role == "platform_owner"
