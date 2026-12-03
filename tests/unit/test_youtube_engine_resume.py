"""P7 resumes its own unfinished writes against the real guard (review 2026-11-26).

The publish attempt is the record of what was written: a failed chunk or a lost playlist
response is continued by asking YouTube what it already has, and a write the attempt
records as done (video id, thumbnail, playlist item) is never written again.
"""
from __future__ import annotations

from typing import Any

import pytest
from plm_contracts import ExecutionPolicy, ProviderMode
from plm_platform.clock import FixedClock
from plm_platform.execution import (
    ExecutionSettings,
    ExternalWriteGuard,
    WriteAuthorization,
)
from youtube_publishing import engine as engine_module
from youtube_publishing.client.base import (
    YouTubeClientError,
    YouTubeQuotaExceededError,
    YouTubeTransientError,
)
from youtube_publishing.client.mock import MockYouTubeClient
from youtube_publishing.domain.enums import OperatingMode, PublishState
from youtube_publishing.engine import (
    CAPABILITY_PLAYLIST,
    CAPABILITY_THUMBNAIL,
    CAPABILITY_UPLOAD,
    YouTubePublishingEngine,
)
from youtube_publishing.storage.repositories import insert_publish_manifest
from youtube_publishing.verification import RemoteVideoCheck

from tests.support.clearance import p5_clearing_test_track
from tests.support.youtube_db import youtube_db_session
from tests.unit.test_youtube_engine import T0, _sample_manifest

CAPABILITIES = (CAPABILITY_UPLOAD, CAPABILITY_THUMBNAIL, CAPABILITY_PLAYLIST)
VIDEO = b"v" * 2048


class RealModeClient(MockYouTubeClient):
    """The mock's in-memory YouTube, decided by the guard as a real (paid) client."""

    provider_mode = ProviderMode.REAL

    def __init__(self) -> None:
        super().__init__()
        self.fail_chunk_at: int | None = None
        self.lose_playlist_response = False
        self.inserted_items = 0
        self.session_error: Exception | None = None
        self.thumbnail_error: Exception | None = None

    def insert_resumable_session(self, **kwargs: Any) -> str:
        if self.session_error is not None:
            error, self.session_error = self.session_error, None
            raise error
        return super().insert_resumable_session(**kwargs)

    def set_thumbnail(self, video_id: str, thumbnail_bytes: bytes) -> dict[str, Any]:
        if self.thumbnail_error is not None:
            error, self.thumbnail_error = self.thumbnail_error, None
            raise error
        return super().set_thumbnail(video_id, thumbnail_bytes)

    def upload_video_chunk(self, **kwargs: Any) -> dict[str, Any] | None:
        if kwargs["start_byte"] == self.fail_chunk_at:
            self.fail_chunk_at = None
            raise YouTubeTransientError("connection reset (simulated)")
        return super().upload_video_chunk(**kwargs)

    def insert_playlist_item(self, playlist_id: str, video_id: str,
                             position: int = 0) -> dict[str, Any]:
        self.inserted_items += 1
        item = super().insert_playlist_item(playlist_id, video_id, position)
        if self.lose_playlist_response:
            self.lose_playlist_response = False
            raise YouTubeTransientError("response lost after the insert (simulated)")
        return item


def _engine(client: RealModeClient) -> YouTubePublishingEngine:
    guard = ExternalWriteGuard(
        ExecutionSettings(policies={c: ExecutionPolicy.LIVE for c in CAPABILITIES}),
        authorizations=[WriteAuthorization(c, granted_by="owner", granted_at=T0)
                        for c in CAPABILITIES],
    )
    return YouTubePublishingEngine(client, clock=FixedClock(T0), chunk_size=512,
                                   clearance=p5_clearing_test_track(), write_guard=guard)


@pytest.fixture(autouse=True)
def _remote_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_module, "verify_remote_video",
                        lambda *a, **k: RemoteVideoCheck(True, False, "ready (test)"))


def _publish(engine: YouTubePublishingEngine, session: Any, manifest: Any) -> Any:
    return engine.execute_publish(session, manifest, video_data=VIDEO,
                                  thumbnail_data=b"IMAGE",
                                  operating_mode=OperatingMode.AUTONOMOUS)


def test_a_failed_chunk_resumes_from_what_youtube_holds_and_uploads_once() -> None:
    manifest = _sample_manifest()
    client = RealModeClient()
    client.fail_chunk_at = 1024
    with youtube_db_session() as session:
        insert_publish_manifest(session, manifest)
        first = _publish(_engine(client), session, manifest)
        assert first.attempt.state is PublishState.FAILED_RETRYABLE
        assert first.attempt.upload_session_uri

        retry_engine = _engine(client)
        second = _publish(retry_engine, session, manifest)

    assert second.is_success and second.publication_record is not None
    assert retry_engine.decisions[0].capability == CAPABILITY_UPLOAD
    assert len(client.sessions) == 1 and len(client.videos) == 1  # one upload, resumed


def test_a_lost_playlist_response_finds_the_item_and_skips_done_writes() -> None:
    manifest = _sample_manifest()
    client = RealModeClient()
    client.lose_playlist_response = True
    with youtube_db_session() as session:
        insert_publish_manifest(session, manifest)
        first = _publish(_engine(client), session, manifest)
        assert first.attempt.state is PublishState.FAILED_RETRYABLE
        assert first.attempt.thumbnail_uploaded

        retry_engine = _engine(client)
        second = _publish(retry_engine, session, manifest)

    assert second.is_success and second.attempt.youtube_playlist_item_id
    # Upload and thumbnail were done: not decided again; the playlist was found, not re-added.
    assert [d.capability for d in retry_engine.decisions] == [CAPABILITY_PLAYLIST]
    assert client.inserted_items == 1 and len(client.playlist_items) == 1
    receipts = {r["capability"]: r for r in retry_engine.write_receipts(manifest, second)}
    assert receipts[CAPABILITY_UPLOAD]["reason"] == "performed_earlier"
    assert receipts[CAPABILITY_THUMBNAIL]["reason"] == "performed_earlier"


@pytest.mark.parametrize("error", [
    YouTubeQuotaExceededError("quotaExceeded (simulated)", refused=True),
    YouTubeTransientError("HTTP 503 before any session (simulated)"),
])
def test_an_upload_that_never_started_is_retried_from_scratch(error: Exception) -> None:
    """A refused (4xx) session request, or any failure before a session existed, sent no
    video: the retry starts the upload again, it is not wedged (#31)."""
    manifest = _sample_manifest()
    client = RealModeClient()
    client.session_error = error
    with youtube_db_session() as session:
        insert_publish_manifest(session, manifest)
        first = _publish(_engine(client), session, manifest)
        assert first.attempt.state is PublishState.FAILED_RETRYABLE
        assert not first.attempt.upload_session_uri

        retry_engine = _engine(client)
        second = _publish(retry_engine, session, manifest)

    assert second.is_success
    assert retry_engine.decisions[0].reason == "authorized"
    assert len(client.sessions) == 1 and len(client.videos) == 1


def test_a_resume_after_the_upload_needs_no_media_and_clears_the_old_error() -> None:
    """A processing poll must not re-read the master (review P2: P7), and a VERIFIED
    attempt must not keep the error code of the failure it recovered from."""
    manifest = _sample_manifest()
    client = RealModeClient()
    client.lose_playlist_response = True
    with youtube_db_session() as session:
        insert_publish_manifest(session, manifest)
        first = _publish(_engine(client), session, manifest)
        assert first.attempt.error_code is not None
        second = _engine(client).execute_publish(
            session, manifest, video_data=None, thumbnail_data=None,
            operating_mode=OperatingMode.AUTONOMOUS)
    assert second.is_success, second.error
    assert second.attempt.state is PublishState.VERIFIED
    assert (second.attempt.error_code, second.attempt.error_message) == (None, None)


def test_a_failed_thumbnail_is_set_again_without_a_second_upload() -> None:
    manifest = _sample_manifest()
    client = RealModeClient()
    with youtube_db_session() as session:
        insert_publish_manifest(session, manifest)
        client.thumbnail_error = YouTubeClientError("HTTP 400 (simulated)", refused=True)
        first = _publish(_engine(client), session, manifest)
        assert not first.attempt.thumbnail_uploaded

        client.thumbnail_error = YouTubeTransientError("HTTP 503 (simulated)")
        second = _publish(_engine(client), session, manifest)
        assert not second.attempt.thumbnail_uploaded

        final_engine = _engine(client)
        final = _publish(final_engine, session, manifest)
    assert final.is_success and final.attempt.thumbnail_uploaded
    assert [d.capability for d in final_engine.decisions] == [CAPABILITY_THUMBNAIL, CAPABILITY_PLAYLIST]
    assert len(client.sessions) == 1 and len(client.videos) == 1
