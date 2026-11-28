"""The Studio's listening page (variety plan phase 3): pairs, audio and stored labels."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from media_factory.audio.pair_listening import ASPECTS, ListeningSong
from plm_platform.clock import FixedClock
from plm_platform.dashboard.listening import ListeningReview, build_listening

from tests.unit.test_media_sound_tuning import _songs

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)


def _review(tmp_path: Path, songs: list[ListeningSong] | None = None) -> ListeningReview:
    offered = songs if songs is not None else _songs()
    audio = {s.sha256: f"RIFF{s.sha256[:8]}WAVE".encode() for s in offered}

    def media(uri: str, sha256: str) -> bytes:
        assert uri == f"media://songs/{sha256}"
        return audio[sha256]

    return ListeningReview(labels_file=tmp_path / "data" / "listening-labels.json",
                           load_songs=lambda: offered, media=media, clock=FixedClock(NOW))


def _client(review: ListeningReview) -> Any:
    from fastapi.testclient import TestClient
    from plm_platform.config import SERVICE_TOKEN_HEADER, load_settings
    from plm_platform.dashboard.actions import ExceptionActions
    from plm_platform.dashboard.app import create_live_app
    from plm_platform.dashboard.live import LiveDashboard
    from plm_platform.dashboard.sources import PhaseApis, ReadOnlyDatabase

    from tests.support.c1_api import PLATFORM_ENV, SEAM_TOKEN

    live = LiveDashboard(ReadOnlyDatabase(None), PhaseApis({}, token=None), reviewers=None)
    client = TestClient(create_live_app(live, ExceptionActions(None, reviewers=None, signaller=None),
                                        platform=load_settings(env=PLATFORM_ENV),
                                        listening=review))
    return client, {SERVICE_TOKEN_HEADER: SEAM_TOKEN}


def _answer(pair: dict[str, Any], overall: str = "similar", **aspects: str
            ) -> dict[str, Any]:
    return {"pair_id": pair["pair_id"], "a": pair["a"], "b": pair["b"], "overall": overall,
            "aspects": {**dict.fromkeys(ASPECTS, "unsure"), **aspects}}


def test_the_owner_labels_pairs_and_the_progress_counts_them(tmp_path: Path) -> None:
    review = _review(tmp_path)
    client, auth = _client(review)
    queue = client.get("/api/studio/listening").json()
    assert queue["target"] == 40 and queue["labelled"] == 0
    assert queue["aspects"] == list(ASPECTS)
    first = queue["pairs"][0]
    assert set(first) == {"pair_id", "a", "b"}  # no distance, no stratum: score-blind

    song = client.get(f"/api/studio/listening/audio/{first['a']}")
    assert song.status_code == 200 and song.content.startswith(b"RIFF")
    assert song.headers["content-type"] == "audio/wav"
    assert client.get(f"/api/studio/listening/audio/{'0' * 64}").status_code == 404

    refused = client.post("/api/studio/listening/labels", json=_answer(first))
    assert refused.status_code in (401, 403)  # writes need the token
    saved = client.post("/api/studio/listening/labels", headers=auth,
                        json=_answer(first, rhythm="similar"))
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"saved": first["pair_id"], "labelled": 1}

    after = client.get("/api/studio/listening").json()
    assert after["labelled"] == 1 and after["similar"] == 1
    assert first["pair_id"] not in {p["pair_id"] for p in after["pairs"]}
    (record,) = json.loads(review.labels_file.read_text(encoding="utf-8"))["records"]
    assert record["pair_id"] == first["pair_id"] and record["aspects"]["rhythm"] == "similar"
    assert record["labelled_at"] == NOW.isoformat() and record["band"] in (
        "near", "middle", "far")
    assert record["distance"] >= 0 and record["extractor_version"] == "song-features-v1"
    if record["scope"] == "cross_video":
        assert record["album_similarity"] is not None


def test_a_forged_or_invalid_answer_is_refused(tmp_path: Path) -> None:
    review = _review(tmp_path)
    client, auth = _client(review)
    pair = client.get("/api/studio/listening").json()["pairs"][0]
    wrong = client.post("/api/studio/listening/labels", headers=auth,
                        json={**_answer(pair), "pair_id": "pair_0000000000000000"})
    assert wrong.status_code == 404 and wrong.json()["detail"]["code"] == "pair_unknown"
    bad = client.post("/api/studio/listening/labels", headers=auth,
                      json=_answer(pair, overall="maybe"))
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "label_invalid"
    assert not review.labels_file.exists()


def test_a_relabel_is_appended_and_supersedes(tmp_path: Path) -> None:
    review = _review(tmp_path)
    pair = review.queue()["pairs"][0]
    review.label(pair["pair_id"], pair["a"], pair["b"], "similar",
                 dict.fromkeys(ASPECTS, "similar"))
    review.label(pair["pair_id"], pair["b"], pair["a"], "different",
                 dict.fromkeys(ASPECTS, "different"))
    records = json.loads(review.labels_file.read_text(encoding="utf-8"))["records"]
    assert [r["overall"] for r in records] == ["similar", "different"]
    assert records[1]["band"] == records[0]["band"] != "unknown"
    assert review.queue()["labelled"] == 1


def test_without_settings_the_page_is_unavailable_not_empty(tmp_path: Path) -> None:
    review = build_listening(None, env={"PLM_LISTENING_LABELS_FILE": str(tmp_path / "l.json")})
    assert review.labels_file == tmp_path / "l.json"
    client, _ = _client(review)
    answer = client.get("/api/studio/listening")
    assert answer.status_code == 503
    assert answer.json()["detail"]["code"] == "settings_unavailable"


@pytest.mark.parametrize("missing", ["a", "b"])
def test_a_song_without_audio_is_not_offered(tmp_path: Path, missing: str) -> None:
    from dataclasses import replace

    songs = _songs(videos=2, per_video=2)
    index = 0 if missing == "a" else 3
    silent = songs[index].sha256
    songs[index] = replace(songs[index], audio_uri=None)
    pairs = _review(tmp_path, songs).queue()["pairs"]
    assert pairs and all(silent not in (p["a"], p["b"]) for p in pairs)
