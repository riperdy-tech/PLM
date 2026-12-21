"""The dashboard Studio: the owner's songs, thumbnails and approval without folders.

Fakes stand in for the exception actions, P6 and the importer; the inbox files and the
grant file are real files in a temporary folder. Proves what the Studio writes and which
resume it asks for, not the services behind them.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from plm_platform.clock import FixedClock
from plm_platform.dashboard.actions import ActionRefused
from plm_platform.dashboard.app import _range
from plm_platform.dashboard.studio import Studio, StudioPaths, song_fields
from starlette.requests import Request

NOW = datetime(2026, 11, 5, 12, tzinfo=UTC)
PKG = "mpkg_5d780a5bb27358a0"
WAV = (b"RIFF" + (36 + 16000).to_bytes(4, "little") + b"WAVEfmt "  # 1 s, 8 kHz mono PCM
       + bytes.fromhex("1000000001000100401f0000803e000002001000")
       + b"data" + (16000).to_bytes(4, "little") + b"\x01\x00" * 8000)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class FakeActions:
    """Decides, then runs ``before_signal``, then 'signals' (as ExceptionActions does);
    ``refuse`` makes the decision refuse."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.refuse: ActionRefused | None = None

    async def resume(self, case_id: str, *, actor: str, role: str | None,
                     evidence: dict[str, str], notes: str, **signal: Any) -> dict[str, Any]:
        before_signal = signal.pop("before_signal", None)
        if self.refuse is not None:
            raise self.refuse
        if before_signal is not None:
            await asyncio.to_thread(before_signal)
        self.calls.append(("resume", case_id, {"actor": actor, "role": role, "notes": notes,
                                               **evidence, **signal}))
        return {"case": {"case_id": case_id}}

    async def reject(self, case_id: str, *, actor: str, role: str | None,
                     notes: str) -> dict[str, Any]:
        self.calls.append(("reject", case_id, {"actor": actor, "role": role}))
        return {"case": {"case_id": case_id}}


def _studio(tmp_path: Path, holds: list[dict[str, Any]],
            imported: list[str] | None = None,
            status: str = "awaiting_thumbnail_art") -> tuple[Studio, FakeActions]:
    music, art = tmp_path / "music", tmp_path / "art"
    music.mkdir()
    (art / PKG).mkdir(parents=True)
    (music / "trk_1.prompts.txt").write_text(
        "PLM songs to make in Google Flow Music for track trk_1\n\n"
        "--- Song 1 ---\nSave as: trk_1-aaaa1111.wav\nInstrumental: yes\nPrompt: calm\n\n"
        "--- Song 2 ---\nSave as: trk_1-bbbb2222.wav\nInstrumental: yes\nPrompt: warm\n",
        encoding="utf-8")
    (art / PKG / "job.json").write_text(json.dumps({
        "media_package_id": PKG, "title": "T", "guide_version": "g",
        "variants": [{"variant_key": f"art_{x}", "style_id": f"s{x}", "text": "FOCUS",
                      "prompt": f"prompt {x}"} for x in "abc"]}), encoding="utf-8")
    actions = FakeActions()
    grants = tmp_path / "write-authorizations.json"
    grants.write_text(json.dumps([
        {"capability": "music.import", "granted_by": "owner",
         "granted_at": "2026-10-31T00:00:00+00:00", "expires_at": "2026-11-30T00:00:00+00:00"},
        {"capability": "youtube.upload", "granted_by": "owner",
         "granted_at": "2026-11-04T00:00:00+00:00", "expires_at": "2026-11-05T00:00:00+00:00"},
    ]), encoding="utf-8")

    package_states: dict[str, str] = {}

    def importer(package_id: str, folder: Path) -> dict[str, Any]:
        if imported is not None:
            imported.append(package_id)
        package_states[package_id] = "ready_for_publish"
        return {"media_package_id": package_id, "status": "ready_for_publish"}

    studio = Studio(
        paths=StudioPaths(music_inbox=music, art_inbox=art, grants_file=grants,
                          notes_file=tmp_path / "studio-notes.json"),
        actions=actions,  # type: ignore[arg-type]
        open_holds=lambda: [{"pipeline": {"run_state": "HELD"}, **h} for h in holds],
        package=lambda pid: {"status": package_states.get(pid, status), "metadata_candidates": [
            {"title": "Working Late", "description": "D", "tags": ["focus music"]}],
            "thumbnails": [{"id": "art_a"}],
            "chapters": [{"song_id": f"cand_{n}", "title": f"T{n}",
                          "timestamp_str": f"0{n}:00"} for n in range(3)],
            "video_duration_seconds": 1425.8},
        media=lambda uri, checksum: b"",
        import_art=importer, clock=FixedClock(NOW))
    return studio, actions


def test_songs_show_the_waiting_sheet_and_take_only_its_wavs(tmp_path: Path) -> None:
    studio, actions = _studio(tmp_path, [{"case_id": "c1", "reason_code": "MANUAL_AUDIO_AWAITED"}])
    (sheet,) = studio.songs()["sheets"]
    assert [s["stem"] for s in sheet["songs"]] == ["trk_1-aaaa1111", "trk_1-bbbb2222"]
    assert "Prompt: calm" in sheet["songs"][0]["text"]
    with pytest.raises(ActionRefused, match="song_not_awaited"):
        studio.save_song("../evil", WAV)
    with pytest.raises(ActionRefused, match="song_not_awaited"):
        studio.save_song("trk_9-cccc3333", WAV)
    with pytest.raises(ActionRefused, match="not_a_wav"):
        studio.save_song("trk_1-aaaa1111", b"ID3 mp3 bytes")
    assert studio.save_song("trk_1-aaaa1111", WAV)["saved"] == "trk_1-aaaa1111.wav"
    assert (tmp_path / "music" / "trk_1-aaaa1111.wav").read_bytes() == WAV
    assert studio.songs()["sheets"][0]["songs"][0]["saved"] is True
    studio.save_song("trk_1-bbbb2222", WAV)
    assert studio.songs()["sheets"] == []  # every song saved: the sheet is done

    (answer,) = asyncio.run(studio.songs_done("c1"))
    assert answer["case"]["case_id"] == "c1"
    (call,) = actions.calls
    assert call[2]["role"] == "production_owner" and "manual_audio_inbox_ref" in call[2]


def test_songs_done_refuses_when_no_run_waits(tmp_path: Path) -> None:
    studio, _ = _studio(tmp_path, [{"case_id": "old", "reason_code": "MANUAL_AUDIO_AWAITED",
                                    "pipeline": {"run_state": "CANCELLED"}}])
    assert studio.overview()["waiting"]["MANUAL_AUDIO_AWAITED"] == []
    with pytest.raises(ActionRefused, match="no_run_waiting_for_songs"):
        asyncio.run(studio.songs_done("old"))


def test_continue_on_one_projects_songs_resumes_only_that_project(tmp_path: Path) -> None:
    """Review 2026-11-26 #17: Continue resumed every project waiting for songs."""
    studio, actions = _studio(tmp_path, [
        {"case_id": "mine", "reason_code": "MANUAL_AUDIO_AWAITED"},
        {"case_id": "other", "reason_code": "MANUAL_AUDIO_AWAITED"}])
    asyncio.run(studio.songs_done("mine"))
    assert [c[1] for c in actions.calls] == ["mine"]
    with pytest.raises(ActionRefused, match="no_run_waiting_for_songs"):
        asyncio.run(studio.songs_done("c-unknown"))
    assert len(actions.calls) == 1


def test_art_upload_keeps_one_file_per_letter_and_import_resumes_the_run(
        tmp_path: Path) -> None:
    imported: list[str] = []
    studio, actions = _studio(tmp_path, [{"case_id": "c2", "reason_code": "THUMBNAIL_ART_AWAITED",
                                          "details": {"media_package_ids": [PKG]}}], imported)
    (job,) = studio.art_jobs()
    assert [v["letter"] for v in job["variants"]] == ["A", "B", "C"]
    assert job["variants"][0]["prompt"] == "prompt a"
    folder = tmp_path / "art" / PKG
    (folder / "A.jpg").write_bytes(b"\xff\xd8\xff old")
    with pytest.raises(ActionRefused, match="not_an_image"):
        studio.save_art(PKG, "A", b"GIF89a")
    with pytest.raises(ActionRefused, match="art_letter_invalid"):
        studio.save_art(PKG, "D", PNG)
    with pytest.raises(ActionRefused, match="thumbnail_job_unknown"):
        studio.save_art("../etc", "A", PNG)
    assert studio.save_art(PKG, "a", PNG)["saved"] == "A.png"
    assert sorted(p.name for p in folder.iterdir()) == ["A.png", "job.json", "replaced"]
    assert [p.suffix for p in (folder / "replaced").iterdir()] == [".jpg"]  # kept, not deleted
    assert studio.art_file(PKG, "A") == (PNG, "image/png")

    with pytest.raises(ActionRefused, match="pick_unknown"):
        asyncio.run(studio.import_thumbnails(PKG, pick="D", wait=True))
    assert not (folder / "pick.txt").exists()
    result = asyncio.run(studio.import_thumbnails(PKG, pick="b", wait=True))
    assert (folder / "pick.txt").read_text(encoding="utf-8") == "B"  # P6's import reads it
    assert imported == [PKG] and result["package"]["status"] == "ready_for_publish"
    (call,) = actions.calls
    assert call[1] == "c2" and "thumbnail_art_inbox_ref" in call[2]


def test_thumbnail_import_never_resumes_an_unrelated_or_unbound_hold(
        tmp_path: Path) -> None:
    other = "mpkg_1111222233334444"
    imported: list[str] = []
    studio, actions = _studio(tmp_path, [
        {"case_id": "unrelated", "reason_code": "THUMBNAIL_ART_AWAITED",
         "details": {"media_package_ids": [other]}},
        {"case_id": "legacy", "reason_code": "THUMBNAIL_ART_AWAITED",
         "details": {"error": f"unstructured note mentioning {PKG}"}},
    ], imported)
    with pytest.raises(ActionRefused, match="thumbnail_hold_not_found"):
        asyncio.run(studio.import_thumbnails(PKG))
    assert imported == [] and actions.calls == []


def test_thumbnail_import_waits_for_all_packages_in_the_same_hold(
        tmp_path: Path) -> None:
    other = "mpkg_1111222233334444"
    studio, actions = _studio(tmp_path, [
        {"case_id": "joint", "reason_code": "THUMBNAIL_ART_AWAITED",
         "details": {"media_package_ids": [PKG, other]}},
        {"case_id": "unrelated", "reason_code": "THUMBNAIL_ART_AWAITED",
         "details": {"media_package_ids": ["mpkg_ffffffffffffffff"]}},
    ])
    other_folder = tmp_path / "art" / other
    other_folder.mkdir()
    (other_folder / "job.json").write_text(
        (tmp_path / "art" / PKG / "job.json").read_text(encoding="utf-8"),
        encoding="utf-8")
    first = asyncio.run(studio.import_thumbnails(PKG, wait=True))
    assert first["resumed"] == [] and first["waiting_for"] == [other]
    assert actions.calls == []
    second = asyncio.run(studio.import_thumbnails(other, wait=True))
    assert second["waiting_for"] == []
    assert [call[1] for call in actions.calls] == ["joint"]


def test_approval_grants_this_upload_for_a_day_then_resumes(tmp_path: Path) -> None:
    hold = {"case_id": "c3", "reason_code": "PUBLISH_APPROVAL_AWAITED",
            "details": {"media_package_ids": [PKG]},
            "pipeline": {"workflow_id": "pipeline.d", "run_state": "HELD"}}
    studio, actions = _studio(tmp_path, [hold], status="ready_for_publish")
    (review,) = studio.overview()["reviews"]
    assert review["packages"][0]["title"] == "Working Late"
    assert review["packages"][0]["chapters"] == 3

    with pytest.raises(ActionRefused, match="approval_not_awaited"):
        asyncio.run(studio.approve("c-other"))
    answer = asyncio.run(studio.approve("c3"))
    assert answer["grants_expire_at"] == "2026-11-06T12:00:00+00:00"
    grants = json.loads((tmp_path / "write-authorizations.json").read_text(encoding="utf-8"))
    by_cap = {g["capability"]: g for g in grants}
    assert set(by_cap) == {"music.import", "youtube.upload", "youtube.thumbnail",
                           "youtube.playlist"}
    assert by_cap["music.import"]["expires_at"] == "2026-11-30T00:00:00+00:00"  # untouched
    assert by_cap["youtube.upload"]["expires_at"] == "2026-11-06T12:00:00+00:00"
    assert PKG in by_cap["youtube.upload"]["reference"]
    (call,) = actions.calls
    assert call[:2] == ("resume", "c3") and call[2]["actor"] == "owner"
    assert PKG in call[2]["publish_approval_ref"]

    asyncio.run(studio.reject("c3"))
    assert actions.calls[-1][:2] == ("reject", "c3")


def test_an_approval_without_a_grant_file_is_refused_and_resumes_nothing(
        tmp_path: Path) -> None:
    hold = {"case_id": "c4", "reason_code": "PUBLISH_APPROVAL_AWAITED",
            "details": {"media_package_ids": [PKG]}}
    studio, actions = _studio(tmp_path, [hold], status="ready_for_publish")
    studio.paths = StudioPaths(music_inbox=None, art_inbox=None, grants_file=None)
    with pytest.raises(ActionRefused, match="grants_file_not_configured"):
        asyncio.run(studio.approve("c4"))
    assert actions.calls == []


APPROVE_HOLD = {"case_id": "c3", "reason_code": "PUBLISH_APPROVAL_AWAITED",
                "details": {"media_package_ids": [PKG]},
                "pipeline": {"workflow_id": "pipeline.d", "run_state": "HELD"}}


def _grants(tmp_path: Path) -> dict[str, dict[str, Any]]:
    entries = json.loads((tmp_path / "write-authorizations.json").read_text(encoding="utf-8"))
    return {g["capability"]: g for g in entries}


def test_the_video_is_downloaded_once_and_served_from_a_file_by_range(tmp_path: Path) -> None:
    """Review 2026-11-26 #21: the whole video sat in RAM, each range request copied it
    and the cache dict was not thread-safe. One verified temp file per checksum, one
    download under a lock, served by FileResponse (ranges included)."""
    import threading
    import time

    studio, _ = _studio(tmp_path, [])
    studio.video_dir = tmp_path / "video-cache"
    data = bytes(range(256)) * 4
    downloads: list[str] = []

    def media(uri: str, checksum: str) -> bytes:
        downloads.append(uri)
        time.sleep(0.05)
        return data

    studio.package = lambda pid: {"video_master_uri": "plm://v/1", "video_checksum": "c" * 64}
    studio.media = media
    threads = [threading.Thread(target=studio.video_file, args=(PKG,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert downloads == ["plm://v/1"]

    client = _client(studio)
    part = client.get(f"/api/studio/packages/{PKG}/video", headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == data[10:20]
    assert part.headers["content-type"] == "video/mp4"
    assert client.get(f"/api/studio/packages/{PKG}/video").content == data


def _client(studio: Studio) -> Any:
    from fastapi.testclient import TestClient
    from plm_platform.config import load_settings
    from plm_platform.dashboard.app import create_live_app
    from plm_platform.dashboard.live import LiveDashboard
    from plm_platform.dashboard.sources import PhaseApis, ReadOnlyDatabase

    from tests.support.c1_api import PLATFORM_ENV

    live = LiveDashboard(ReadOnlyDatabase(None), PhaseApis({}, token=None), reviewers=None)
    return TestClient(create_live_app(live, studio.actions,
                                      platform=load_settings(env=PLATFORM_ENV), studio=studio))


def test_an_upload_over_the_size_limit_is_refused_before_it_is_read(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2026-11-26 (P2): uploads had no size limit."""
    from plm_platform.config import SERVICE_TOKEN_HEADER
    from plm_platform.dashboard import app as dashboard_app

    from tests.support.c1_api import SEAM_TOKEN

    monkeypatch.setattr(dashboard_app, "IMAGE_UPLOAD_LIMIT", 64)
    studio, _ = _studio(tmp_path, [])
    client = _client(studio)
    auth = {SERVICE_TOKEN_HEADER: SEAM_TOKEN}
    big = client.put(f"/api/studio/art-library/{PKG}", content=PNG * 10, headers=auth)
    assert big.status_code == 413 and big.json()["detail"]["code"] == "upload_too_large"
    assert not (tmp_path / "art" / PKG / "uploads").exists()
    assert client.put(f"/api/studio/art-library/{PKG}", content=PNG,
                      headers=auth).status_code == 200


def test_a_source_that_cannot_answer_is_a_503_with_its_reason(tmp_path: Path) -> None:
    """Review 2026-11-26 (P2): SourceUnavailable became a plain 500."""
    from plm_platform.dashboard.sources import SourceUnavailable

    studio, _ = _studio(tmp_path, [])

    def down() -> list[dict[str, Any]]:
        raise SourceUnavailable("db", "connection refused")

    studio.open_holds = down
    answer = _client(studio).get("/api/studio")
    assert answer.status_code == 503
    assert answer.json()["detail"] == {"code": "source_unavailable", "field_paths": ["db"],
                                       "message": "connection refused"}


def test_notes_written_at_once_are_all_kept(tmp_path: Path) -> None:
    """Review 2026-11-26 (P2): the notes file was read-modified-written with no lock and
    a shared temp name, so two notes at once lost one (or failed on the temp file)."""
    import threading

    studio, _ = _studio(tmp_path, [])
    threads = [threading.Thread(target=studio._add_note, args=("edit_text", f"n{i}"))
               for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(n["note"] for n in studio.notes()) == sorted(f"n{i}" for i in range(12))


def test_the_song_counts_are_worked_out_once() -> None:
    """Review 2026-11-26 (P2): start-options recomputed 104 plans every 5 s."""
    from plm_platform.dashboard.studio import song_counts

    assert song_counts() is song_counts()


def test_one_database_engine_serves_every_p6_change(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2026-11-26 (P2): import_art and the P6 edits built (and disposed) a new
    engine on every call."""
    from media_factory import review_edits
    from plm_platform import db
    from plm_platform.config import load_settings
    from plm_platform.dashboard.studio import build_studio

    from tests.support.c1_api import PLATFORM_ENV

    built: list[Any] = []
    real = db.build_engine

    def counted(settings: Any) -> Any:
        built.append(settings)
        return real(settings)

    monkeypatch.setattr(db, "build_engine", counted)

    class Pkg:
        media_package_id, status = PKG, type("S", (), {"value": "ready_for_publish"})()

    monkeypatch.setattr(review_edits, "reopen_art", lambda session, package_id, now: Pkg())
    studio = build_studio(load_settings(env=PLATFORM_ENV), None, None,  # type: ignore[arg-type]
                          None, {}, dotenv_path=tmp_path / "none.env")
    for _ in range(3):
        assert studio.reopen is not None and studio.reopen(PKG)["status"] == "ready_for_publish"
    assert len(built) == 1


def test_a_refused_approval_grants_nothing(tmp_path: Path) -> None:
    """Review 2026-11-26 #18: the grants were written before the resume and stayed live
    when the resume was refused. The case is decided first; a refusal grants nothing."""
    studio, actions = _studio(tmp_path, [APPROVE_HOLD], status="ready_for_publish")
    before = (tmp_path / "write-authorizations.json").read_text(encoding="utf-8")
    actions.refuse = ActionRefused(409, "reviewer_not_authorized", "owner lacks the role")
    with pytest.raises(ActionRefused, match="reviewer_not_authorized"):
        asyncio.run(studio.approve("c3"))
    assert (tmp_path / "write-authorizations.json").read_text(encoding="utf-8") == before


def test_an_approval_keeps_a_longer_manual_grant(tmp_path: Path) -> None:
    """A manual grant that outlasts the approval's is kept, not silently replaced."""
    studio, _ = _studio(tmp_path, [APPROVE_HOLD], status="ready_for_publish")
    manual = {"capability": "youtube.upload", "granted_by": "owner",
              "granted_at": "2026-11-04T00:00:00+00:00",
              "expires_at": "2026-11-30T00:00:00+00:00", "reference": "owner, by hand"}
    (tmp_path / "write-authorizations.json").write_text(json.dumps([manual]), encoding="utf-8")
    answer = asyncio.run(studio.approve("c3"))
    assert answer["grants_kept"] == ["youtube.upload"]
    grants = _grants(tmp_path)
    assert grants["youtube.upload"] == manual
    assert grants["youtube.thumbnail"]["expires_at"] == "2026-11-06T12:00:00+00:00"


def test_the_approvals_grants_are_revoked_once_the_run_has_published(tmp_path: Path) -> None:
    """After the publish is verified (the run is PUBLISHED or ended), the grants this
    approval added are removed; other grants stay."""
    from tests.unit.test_dashboard_projects import FakeStore

    studio, _ = _studio(tmp_path, [APPROVE_HOLD], status="ready_for_publish")
    asyncio.run(studio.approve("c3"))
    assert {"youtube.upload", "youtube.thumbnail", "youtube.playlist"} <= set(_grants(tmp_path))
    store = FakeStore()
    rows = store.runs()
    rows[1].update(workflow_id="pipeline.d", state="UPLOADING")
    store.runs = lambda: rows  # type: ignore[method-assign]
    studio.store = store
    studio.projects()
    assert "youtube.upload" in _grants(tmp_path)  # still uploading: kept
    rows[1]["state"] = "PUBLISHED"
    studio.projects()
    assert set(_grants(tmp_path)) == {"music.import"}


def _request(range_header: str | None) -> Request:
    headers = [] if range_header is None else [(b"range", range_header.encode())]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers})


def test_video_is_served_whole_or_by_the_range_the_player_asks_for() -> None:
    data = bytes(range(100))
    whole = _range(_request(None), data, "video/mp4")
    assert whole.status_code == 200 and whole.body == data
    part = _range(_request("bytes=10-19"), data, "video/mp4")
    assert part.status_code == 206 and part.body == data[10:20]
    assert part.headers["content-range"] == "bytes 10-19/100"
    tail = _range(_request("bytes=90-"), data, "video/mp4")
    assert tail.body == data[90:]
    assert _range(_request("bytes=200-"), data, "video/mp4").status_code == 416


APPROVAL = {"case_id": "c5", "reason_code": "PUBLISH_APPROVAL_AWAITED",
            "details": {"media_package_ids": [PKG],
                        "packages": [{"media_package_id": PKG, "p3_package_id": "p3",
                                      "candidate_ids": ["cand_0", "cand_1", "cand_2"]}]},
            "pipeline": {"workflow_id": "pipeline.d", "run_state": "HELD"}}


def test_an_approval_waits_until_every_package_is_ready(tmp_path: Path) -> None:
    studio, actions = _studio(tmp_path, [APPROVAL])  # the package waits for new art
    with pytest.raises(ActionRefused, match="package_not_ready"):
        asyncio.run(studio.approve("c5"))
    assert actions.calls == []


def test_text_and_thumbnail_changes_apply_now_and_keep_the_review(tmp_path: Path) -> None:
    studio, actions = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    edits: list[tuple[str, dict[str, Any]]] = []

    def edit(pid: str, changes: dict[str, Any]) -> dict[str, Any]:
        edits.append((pid, changes))
        return {"media_package_id": pid}

    studio.edit = edit
    studio.edit_text("c5", PKG, title="New title", description=None, tags=["a"],
                     note="shorter title")
    studio.choose_thumbnail("c5", PKG, "art_b")
    assert edits == [(PKG, {"title": "New title", "description": None, "tags": ["a"]}),
                     (PKG, {"thumbnail_id": "art_b"})]
    assert actions.calls == []  # still waiting for approval
    with pytest.raises(ActionRefused, match="package_not_in_review"):
        studio.edit_text("c5", "mpkg_00000000", title="x", description=None, tags=None)
    (review,) = studio.overview()["reviews"]
    assert [n["kind"] for n in review["notes"]] == ["edit_text", "choose_thumbnail"]
    assert review["packages"][0]["tracks"][1] == {"song_id": "cand_1", "title": "T1",
                                                  "start": "01:00"}


def test_new_art_sends_the_package_back_to_the_thumbnail_step_with_the_note(
        tmp_path: Path) -> None:
    studio, actions = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    reopened: list[str] = []

    def reopen(pid: str) -> dict[str, Any]:
        reopened.append(pid)
        return {"status": "awaiting_thumbnail_art"}

    studio.reopen = reopen
    studio.request_new_art("c5", PKG, "warmer light, bigger text")
    assert reopened == [PKG] and actions.calls == []
    assert studio.request_new_art("c5", PKG, "  ")["note"]["note"] == "new art (no note)"
    studio.package = lambda pid: {"status": "awaiting_thumbnail_art"}
    (job,) = studio.art_jobs()
    assert [n["note"] for n in job["notes"]] == ["warmer light, bigger text", "new art (no note)"]


def test_a_song_swap_rewinds_the_run_without_its_songs_and_offers_the_old_art(
        tmp_path: Path) -> None:
    studio, actions = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    with pytest.raises(ActionRefused, match="song_not_in_package"):
        asyncio.run(studio.replace_songs("c5", ["cand_9"], "too loud"))
    asyncio.run(studio.replace_songs("c5", ["cand_1", "cand_1"], "too loud, make it calmer"))
    (call,) = actions.calls
    assert call[:2] == ("resume", "c5")
    assert call[2]["rewind_to"] == "assemble"
    assert call[2]["exclude_candidates"] == ("cand_1",)
    assert "publish_approval_ref" in call[2] and "too loud" in call[2]["notes"]

    # The rewind renders a new package, which asks for art again: the old art is offered.
    new = "mpkg_1111222233334444"
    (tmp_path / "art" / new).mkdir()
    (tmp_path / "art" / new / "job.json").write_text(
        (tmp_path / "art" / PKG / "job.json").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "art" / PKG / "A.png").write_bytes(PNG)
    studio.package = lambda pid: {"status": "awaiting_thumbnail_art"}
    jobs = {j["media_package_id"]: j for j in studio.art_jobs()}
    assert jobs[new]["reuse_from"] == [PKG]
    assert studio.reuse_art(new, PKG)["copied"] == ["A.png"]
    assert (tmp_path / "art" / new / "A.png").read_bytes() == PNG


def test_start_asks_for_suno_or_flow_music_and_shows_both_inboxes(tmp_path: Path) -> None:
    """The Start choice: Suno or Flow Music becomes the run's P4 provider; a tool whose
    inbox is not configured is refused before any run starts; sheets from both inboxes
    are listed with their tool, and a WAV goes to the inbox of its sheet."""
    started: list[str] = []

    async def start(provider: str, subgenre: str | None,
                    avoid: tuple[str, ...], length: str = "20_30m") -> dict[str, Any]:
        started.append(provider)
        return {"workflow_id": "pipeline.d", "music_provider": provider}

    studio, _ = _studio(tmp_path, [])
    studio.start = start
    with pytest.raises(ActionRefused, match="music_inbox_not_configured"):
        asyncio.run(studio.start_run("suno"))  # no Suno inbox yet
    with pytest.raises(ActionRefused, match="music_tool_unknown"):
        asyncio.run(studio.start_run("udio"))
    assert started == []

    suno = tmp_path / "suno"
    suno.mkdir()
    (suno / "trk_2.prompts.txt").write_text(
        "PLM songs to make on suno.com for track trk_2\n\n"
        "--- Song 1 ---\nSave as: trk_2-cccc3333.wav\nInstrumental: yes\n"
        "Styles: lofi\n",
        encoding="utf-8")
    studio.paths = StudioPaths(music_inbox=tmp_path / "music", art_inbox=tmp_path / "art",
                               grants_file=None, suno_inbox=suno)
    asyncio.run(studio.start_run("suno"))
    asyncio.run(studio.start_run("flow_music"))
    assert started == ["suno_manual", "flow_music_manual"]

    sheets = studio.songs()["sheets"]
    assert [(s["source"], s["sheet"]) for s in sheets] == [
        ("Flow Music", "trk_1.prompts.txt"), ("Suno", "trk_2.prompts.txt")]
    studio.save_song("trk_2-cccc3333", WAV)
    assert (suno / "trk_2-cccc3333.wav").read_bytes() == WAV
    assert not (tmp_path / "music" / "trk_2-cccc3333.wav").exists()


def test_videos_now_shows_work_in_progress_and_whose_turn_it_is(tmp_path: Path) -> None:
    """A run that is rendering shows as working; a held run names the owner's step; a
    published or learning run is not listed."""
    studio, _ = _studio(tmp_path, [{"case_id": "c9", "reason_code": "THUMBNAIL_ART_AWAITED",
                                    "pipeline": {"workflow_id": "pipeline.b",
                                                 "run_state": "HELD"}}])
    studio.runs = lambda: [
        {"workflow_id": "pipeline.a", "state": "ASSEMBLING", "updated_at": "t1",
         "created_at": "t0"},
        {"workflow_id": "pipeline.b", "state": "HELD", "updated_at": "t2", "created_at": "t0"},
        {"workflow_id": "pipeline.c", "state": "LEARNING", "updated_at": "t3",
         "created_at": "t0"},
    ]
    videos = studio.overview()["videos"]
    assert [(v["workflow_id"], v["your_turn"]) for v in videos] == [
        ("pipeline.a", False), ("pipeline.b", True)]
    assert videos[0]["label"].startswith("Building the playlist and rendering")
    assert videos[1]["label"] == "Waiting for you: thumbnails (step 2)"


def test_pictures_are_chosen_from_every_saved_image_and_the_video_is_made_again(
        tmp_path: Path) -> None:
    """The review's picture chooser: every image ever saved for the package (earlier
    versions, replaced ones, uploads) is offered and kept; choosing A, B and C reopens the
    package and imports them (the video is made again), and the run stays in review."""
    studio, actions = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    folder = tmp_path / "art" / PKG
    (folder / "previous-2026-11-04").mkdir()
    for letter in "ABC":
        (folder / "previous-2026-11-04" / f"{letter}.jpg").write_bytes(b"\xff\xd8\xff" + letter.encode())
    reopened: list[str] = []
    imported: list[dict[str, bytes]] = []

    def reopen(pid: str) -> dict[str, Any]:
        reopened.append(pid)
        return {"status": "awaiting_thumbnail_art"}

    studio.reopen = reopen

    def importer(pid: str, art_folder: Path) -> dict[str, Any]:
        imported.append({f.stem: f.read_bytes() for f in art_folder.iterdir() if f.is_file()
                         and f.suffix in (".png", ".jpg")})
        return {"media_package_id": pid, "status": "ready_for_publish"}

    studio.import_art = importer
    new = studio.add_to_library(PKG, PNG)
    assert new["path"].startswith("uploads/")
    library = [i["path"] for i in studio.art_library(PKG)]
    assert set(library) == {"previous-2026-11-04/A.jpg", "previous-2026-11-04/B.jpg",
                            "previous-2026-11-04/C.jpg", new["path"]}
    with pytest.raises(ActionRefused, match="art_not_in_library"):
        studio.library_file(PKG, "../../write-authorizations.json")
    with pytest.raises(ActionRefused, match="art_choice_missing"):
        asyncio.run(studio.swap_art("c5", PKG, {"A": new["path"]}))

    async def swap_and_finish(choices: dict[str, str]) -> None:
        await studio.swap_art("c5", PKG, choices)
        assert studio.remakes()[PKG]["state"] == "running"  # shown while it renders
        studio.package = lambda pid: {"status": "awaiting_thumbnail_art"}
        assert PKG not in [j["media_package_id"] for j in studio.art_jobs()]
        await asyncio.gather(*studio._tasks)
        assert PKG not in studio.remakes()

    asyncio.run(swap_and_finish({"A": new["path"], "B": "previous-2026-11-04/B.jpg",
                                 "C": "previous-2026-11-04/C.jpg"}))
    assert reopened == [PKG] and actions.calls == []  # still held for approval
    assert imported[0]["A"] == PNG and imported[0]["B"] == b"\xff\xd8\xffB"
    # Choosing again keeps every earlier image: the replaced A is moved, not deleted.
    asyncio.run(swap_and_finish({"A": "previous-2026-11-04/A.jpg",
                                 "B": "previous-2026-11-04/B.jpg",
                                 "C": "previous-2026-11-04/C.jpg"}))
    assert any(p.parent.name == "replaced" for p in folder.rglob("A-*.png"))
    assert (folder / new["path"]).read_bytes() == PNG


def test_the_web_routes_reach_the_art_library_and_the_letter_upload(tmp_path: Path) -> None:
    """Through the app's real routes: a new picture goes to the art library and a letter
    upload to A, B or C (the library upload once landed on the letter route and was
    refused as art_letter_invalid)."""
    from fastapi.testclient import TestClient
    from plm_platform.config import SERVICE_TOKEN_HEADER, load_settings
    from plm_platform.dashboard.app import create_live_app
    from plm_platform.dashboard.live import LiveDashboard
    from plm_platform.dashboard.sources import PhaseApis, ReadOnlyDatabase

    from tests.support.c1_api import PLATFORM_ENV, SEAM_TOKEN

    studio, _ = _studio(tmp_path, [])
    live = LiveDashboard(ReadOnlyDatabase(None), PhaseApis({}, token=None), reviewers=None)
    client = TestClient(create_live_app(live, studio.actions,
                                        platform=load_settings(env=PLATFORM_ENV),
                                        studio=studio))
    auth = {SERVICE_TOKEN_HEADER: SEAM_TOKEN}
    added = client.put(f"/api/studio/art-library/{PKG}", content=PNG, headers=auth)
    assert added.status_code == 200, added.text
    path = added.json()["path"]
    shown = client.get(f"/api/studio/art-library/{PKG}/{path}")
    assert shown.content == PNG
    # A new picture under the same address must not come from the browser's cache.
    assert shown.headers["cache-control"] == "no-store"
    letter = client.put(f"/api/studio/thumbnails/{PKG}/B", content=PNG, headers=auth)
    assert letter.status_code == 200 and letter.json()["saved"] == "B.png"
    assert client.put(f"/api/studio/art-library/{PKG}", content=PNG).status_code == 401


def test_a_failed_remake_is_shown_and_can_be_imported_again_from_step_2(
        tmp_path: Path) -> None:
    studio, actions = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    folder = tmp_path / "art" / PKG
    for letter in "ABC":
        (folder / f"{letter}.png").write_bytes(PNG)
    (folder / "pick.txt").write_text("B")  # the first import made B the video picture
    studio.reopen = lambda pid: {"status": "awaiting_thumbnail_art"}

    def broken(pid: str, art_folder: Path) -> dict[str, Any]:
        raise ActionRefused(422, "thumbnail_art_invalid", "art_a: 1024 px wide")

    studio.import_art = broken

    async def swap() -> None:
        await studio.swap_art("c5", PKG, {k: f"{k}.png" for k in "ABC"})
        await asyncio.gather(*studio._tasks)

    asyncio.run(swap())
    assert studio.remakes()[PKG] == {**studio.remakes()[PKG], "state": "failed",
                                     "error": "art_a: 1024 px wide"}
    # The failure is in the notes, so the project's log shows it.
    assert studio.notes()[-1]["kind"] == "remake_failed"
    assert studio.notes()[-1]["note"] == "art_a: 1024 px wide"
    # The remake is made from picture A, as the button says, not the old pick B.
    assert (folder / "pick.txt").read_text() == "A"
    # The remake has the import's estimate (owner 2026-12-20).
    from plm_platform.dashboard.studio import RENDER_SECONDS_PER_VIDEO_SECOND
    assert studio.remakes()[PKG]["expected_seconds"] == round(
        1425.8 * RENDER_SECONDS_PER_VIDEO_SECOND) + 60
    # Step 2's Import works for a package reopened at the review (no art hold).
    studio.import_art = lambda pid, art_folder: {"media_package_id": pid,
                                                 "status": "ready_for_publish"}
    result = asyncio.run(studio.import_thumbnails(PKG, wait=True))
    assert result["package"]["status"] == "ready_for_publish" and actions.calls == []


def test_start_offers_the_styles_p2_can_pick_and_passes_the_owner_choice(
        tmp_path: Path) -> None:
    """Owner 2026-11-09: choose the sub-style at Start, or let P2 pick. Only sub-styles
    P2 has a usable arm for can be chosen; the picker shows the last videos' styles."""
    calls: list[tuple[str, str | None, tuple[str, ...]]] = []

    async def start(provider: str, subgenre: str | None,
                    avoid: tuple[str, ...], length: str = "20_30m") -> dict[str, Any]:
        calls.append((provider, subgenre, avoid))
        return {"workflow_id": "pipeline.d"}

    studio, _ = _studio(tmp_path, [])
    studio.start = start
    studio.styles = lambda: {"available": ["deep_work_chillstep", "minimal_pulse"],
                             "recent": [{"subgenre": "future_garage_focus",
                                         "at": "2026-11-05T11:36:29+00:00"},
                                        {"subgenre": "future_garage_focus",
                                         "at": "2026-11-05T11:25:10+00:00"},
                                        {"subgenre": "deep_work_chillstep",
                                         "at": "2026-11-01T09:54:17+00:00"},
                                        {"subgenre": "minimal_pulse",
                                         "at": "2026-11-01T09:00:00+00:00"}]}
    choices = studio.overview()["styles"]
    assert choices["available"] == ["deep_work_chillstep", "minimal_pulse"]
    assert choices["labels"]["future_garage_focus"] == "Future garage"
    assert choices["recent"][0]["subgenre"] == "future_garage_focus"

    asyncio.run(studio.start_run("flow_music", "minimal_pulse"))
    asyncio.run(studio.start_run("flow_music"))
    # The owner's choice goes as is; "let P2 pick" avoids the last three videos' styles.
    assert calls == [("flow_music_manual", "minimal_pulse", ()),
                     ("flow_music_manual", None,
                      ("future_garage_focus", "deep_work_chillstep"))]
    with pytest.raises(ActionRefused, match="style_unavailable"):
        asyncio.run(studio.start_run("flow_music", "organic_electronic"))

    def broken() -> dict[str, Any]:
        raise RuntimeError("database down")

    studio.styles = broken
    studio._styles_cache = None  # the lookup is cached for two minutes
    assert studio.overview()["styles"]["error"] == "database down"
    with pytest.raises(ActionRefused, match="style_unavailable"):
        asyncio.run(studio.start_run("flow_music", "minimal_pulse"))
    assert len(calls) == 2


def test_the_review_shows_which_recent_videos_this_one_sounds_like(tmp_path: Path) -> None:
    studio, _ = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    base = studio.package
    close = {"media_package_id": "mpkg_old", "title": "Late Desk", "similarity": 0.96}
    studio.package = lambda pid: {**base(pid), "render_report": {"album_texture": {
        "sound_variance": {"too_similar": [close], "compared": [close]}}}}
    (review,) = studio.overview()["reviews"]
    assert review["packages"][0]["sounds_like"] == [close]
    studio.package = base
    (review,) = studio.overview()["reviews"]
    assert review["packages"][0]["sounds_like"] == []


def test_the_review_shows_a_song_that_sounds_like_one_in_a_recent_video(
        tmp_path: Path) -> None:
    studio, _ = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    base = studio.package
    song = {"candidate_id": "cand_3", "similarity": 0.97, "nearest_candidate_id": "cand_x",
            "nearest_media_package_id": "mpkg_old", "nearest_title": "Late Desk"}
    studio.package = lambda pid: {**base(pid), "render_report": {"album_texture": {
        "song_contrast": {"song_warnings": [song], "album_warnings": []}}}}
    (review,) = studio.overview()["reviews"]
    assert review["packages"][0]["sounds_like"] == [{
        "media_package_id": "mpkg_old", "title": "Late Desk", "similarity": 0.97,
        "song_id": "cand_3", "near_song_id": "cand_x"}]


def _picture(kind: str) -> bytes:
    import io

    from PIL import Image

    image = Image.new("RGB", (160, 90))
    for x in range(160):
        for y in range(90):
            value = (x * 255 // 159) if kind == "ramp" else (255 - x * 255 // 159)
            image.putpixel((x, y), (value, value, value))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_the_review_warns_of_a_thumbnail_and_title_like_recent_videos(
        tmp_path: Path) -> None:
    """Variety plan 2026-11-28 §1.4: the thumbnail's perceptual hash against the last
    videos' thumbnails, and the edited title's warnings from P6, shown at the review."""
    from plm_platform.channel_memory import MemoryWindows, VideoMemory

    studio, _ = _studio(tmp_path, [APPROVAL], status="ready_for_publish")
    base = studio.package
    pictures = {"c_new": _picture("ramp"), "c_same": _picture("ramp"),
                "c_other": _picture("reverse")}
    studio.media = lambda uri, checksum: pictures[checksum]
    studio.package = lambda pid: {**base(pid), "thumbnails": [
        {"id": "art_a", "uri": "s3://b/new", "checksum": "c_new"}],
        "render_report": {"variation": {"title_warnings": ["the title 'x' repeats ..."]}}}

    def video(n: int, checksum: str) -> VideoMemory:
        return VideoMemory(state="uploaded", brand_id="b", at=NOW, media_package_id=f"mp_{n}",
                           youtube_video_id=f"yt_{n}", title=f"Video {n}",
                           thumbnail=(f"s3://b/{n}", checksum))

    studio.memory = lambda: (video(1, "c_other"), video(2, "c_same"), video(3, "c_same"))
    studio.windows = MemoryWindows(world=2)
    (review,) = studio.overview()["reviews"]
    package = review["packages"][0]
    assert [v["media_package_id"] for v in package["looks_like"]] == ["mp_2"]
    assert package["looks_like"][0]["distance"] == 0
    assert package["title_warnings"] == ["the title 'x' repeats ..."]
    studio.memory = None
    (review,) = studio.overview()["reviews"]
    assert review["packages"][0]["looks_like"] == []


def test_the_start_cards_recent_styles_come_from_channel_memory() -> None:
    from plm_platform.channel_memory import load_channel_memory
    from plm_platform.dashboard.studio import recent_styles

    from tests.support.channel_memory_db import create_memory_engine, seed_in_flight, seed_upload

    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, subgenre="minimal_pulse")
        seed_in_flight(conn, 2, state="CANCELLED", subgenre="organic_electronic")
        seed_in_flight(conn, 3, subgenre="downtempo_synth")
        rows = load_channel_memory(conn, brand_id="brand_a")
    assert [(r["subgenre"], r["state"]) for r in recent_styles(rows, 5)] == [
        ("downtempo_synth", "in_flight"), ("minimal_pulse", "uploaded")]
    assert len(recent_styles(rows, 1)) == 1


def test_a_suno_song_splits_into_its_styles_and_exclude_boxes() -> None:
    """Suno's page has separate Styles, Exclude styles, and bracket-only Lyrics boxes."""
    block = ("1 ---\nSave as: trk_a-b.wav\nInstrumental: yes\n"
             "Length: about 210 seconds (any length the track accepts is fine)\n"
             "Styles (24 characters; paste all of it into Styles):\n"
             "focus_electronic, 94 BPM\n"
             "Exclude styles: low quality, noise\n"
             "Lyrics (bracket-only structure; paste into Lyrics):\n"
             "[Intro: airy synth pad]\n"
             "[Verse: soft groove enters]\n"
             "[Bridge: warm chord shift]\n"
             "[Outro: fade out]\n")
    info, fields = song_fields(block)
    assert fields == [{"label": "Title", "text": "trk_a-b"},
                      {"label": "Styles", "text": "focus_electronic, 94 BPM"},
                      {"label": "Exclude styles", "text": "low quality, noise"},
                      {"label": "Lyrics",
                       "text": "[Intro: airy synth pad]\n[Verse: soft groove enters]\n"
                               "[Bridge: warm chord shift]\n[Outro: fade out]"}]
    assert info == ["1 ---", "Save as: trk_a-b.wav", "Instrumental: yes",
                    "Length: about 210 seconds (any length the track accepts is fine)"]


def test_vocal_lyrics_save_note_is_not_mistaken_for_bracket_lyrics() -> None:
    block = ("Save as: trk_v-1.wav\n"
             "Lyrics:  save the lyrics as sung in trk_v-1.lyrics.txt\n"
             "Instrumental: no\n")
    info, fields = song_fields(block)
    assert fields == [{"label": "Title", "text": "trk_v-1"}]
    assert "Lyrics:  save the lyrics as sung in trk_v-1.lyrics.txt" in info


def test_a_flow_music_song_has_one_prompt_box() -> None:
    info, fields = song_fields("Save as: trk_a-b.wav\nPrompt (5 characters; paste all of it):\ncalm.\n")
    assert fields == [{"label": "Title", "text": "trk_a-b"}, {"label": "Prompt", "text": "calm."}]
    assert info == ["Save as: trk_a-b.wav"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_an_m4a_song_is_kept_and_saved_as_its_decoded_wav(tmp_path: Path) -> None:
    """Suno's high-quality download is M4A: the Studio keeps it and saves its WAV."""
    import wave

    studio, _ = _studio(tmp_path, [{"case_id": "c1", "reason_code": "MANUAL_AUDIO_AWAITED"}])
    m4a = tmp_path / "tone.m4a"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=3:sample_rate=48000", "-ac", "2", "-c:a", "aac",
                    str(m4a)], check=True)
    saved = studio.save_song("trk_1-aaaa1111", m4a.read_bytes())
    assert saved["saved"] == "trk_1-aaaa1111.wav"
    assert saved["seconds"] is not None and 2.9 < saved["seconds"] < 3.2
    assert (tmp_path / "music" / "trk_1-aaaa1111.m4a").read_bytes() == m4a.read_bytes()
    with wave.open(str(tmp_path / "music" / "trk_1-aaaa1111.wav"), "rb") as wf:
        assert (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) == (48000, 2, 2)
    with pytest.raises(ActionRefused, match="m4a_unreadable"):
        studio.save_song("trk_1-bbbb2222", b"\0\0\0\x20ftypM4A broken")


def test_the_review_serves_the_new_video_after_a_remake_and_refuses_a_stale_approval(
        tmp_path: Path) -> None:
    """A remake re-renders the same package with a new video: the review must play the
    new one (the cache is keyed by the video, not the package), and an approval of the
    video the page showed before the remake is refused (review 2026-11-26)."""
    hold = {"case_id": "c3", "reason_code": "PUBLISH_APPROVAL_AWAITED",
            "details": {"media_package_ids": [PKG]},
            "pipeline": {"workflow_id": "pipeline.d", "run_state": "HELD"}}
    studio, actions = _studio(tmp_path, [hold], status="ready_for_publish")
    current = {"uri": "plm://v/old", "checksum": "a" * 64}
    fetched: list[str] = []
    studio.package = lambda pid: {"status": "ready_for_publish",
                                  "video_master_uri": current["uri"],
                                  "video_checksum": current["checksum"]}

    def media(uri: str, checksum: str) -> bytes:
        fetched.append(uri)
        return uri.encode()

    studio.media = media
    studio.video_dir = tmp_path / "video-cache"
    old = studio.video_file(PKG)
    assert old.read_bytes() == b"plm://v/old"
    assert studio.video_file(PKG) == old and fetched == ["plm://v/old"]  # cached
    current.update(uri="plm://v/new", checksum="b" * 64)  # the remake finished
    assert studio.video_file(PKG).read_bytes() == b"plm://v/new"
    assert not old.exists()  # one video kept at a time

    with pytest.raises(ActionRefused, match="video_changed"):
        asyncio.run(studio.approve("c3", {PKG: "a" * 64}))
    assert actions.calls == []
    asyncio.run(studio.approve("c3", {PKG: "b" * 64}))
    assert actions.calls[-1][:2] == ("resume", "c3")


def test_a_repeated_start_sends_the_pages_request_id(tmp_path: Path) -> None:
    """Review 2026-11-26 #14: the page's id of one Start reaches P2 as the cycle's
    Idempotency-Key, so a repeated click starts no second run."""
    seen: list[str | None] = []

    async def start(provider: str, subgenre: str | None, avoid: tuple[str, ...],
                    length: str, request_id: str | None = None) -> dict[str, Any]:
        seen.append(request_id)
        return {"workflow_id": "pipeline.d"}

    studio, _ = _studio(tmp_path, [])
    flow = tmp_path / "flow"
    flow.mkdir()
    studio.paths = StudioPaths(music_inbox=flow, art_inbox=tmp_path / "art",
                               grants_file=None)
    studio.start = start
    for _ in range(2):
        asyncio.run(studio.start_run("flow_music", request_id="page-1-flow_music"))
    asyncio.run(studio.start_run("flow_music"))
    assert seen == ["page-1-flow_music", "page-1-flow_music", None]
