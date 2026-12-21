"""FastAPI applications for the PLM dashboard: live by default, demo only behind ``--demo``.

**Live** (:func:`create_live_app`): the six architecture PART XVII views over the
database (read-only) and the phase APIs (:mod:`.live`), plus the Exceptions actions that
drive the R3 exception queue (:mod:`.actions`). Every payload carries
``data_source: "live"`` and every response the ``X-PLM-Data-Source: live`` header. A
source that cannot answer makes its panel ``unavailable``; live mode never serves demo
data and has no demo route.

**Demo** (:func:`create_demo_app`): the fixed sample data and scripted playback of
:mod:`.service` and :mod:`.orchestrator`, every payload labelled ``demo`` and the page
under a DEMO DATA banner. It reads and drives nothing.

Mutating routes require the platform service token and fail closed when none is
configured (R15). Exception actions additionally need a reviewer directory
(``PLM_DASHBOARD_REVIEWERS_FILE``); without one they are refused. Cross-origin access is
limited to loopback origins without credentials.
"""

from __future__ import annotations

import asyncio
import hmac
import html
import json
import secrets
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import Any, Final

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from plm_contracts import ErrorShape
from pydantic import BaseModel, Field
from sqlalchemy.orm import sessionmaker

from ..auth import require_service_token
from ..clock import Clock
from ..config import SERVICE_TOKEN_HEADER, Settings
from .actions import (
    ActionRefused,
    ExceptionActions,
    PipelineSignaller,
    ReviewerConfig,
    TemporalSignaller,
)
from .listening import ListeningReview, build_listening
from .live import VIEW_NAMES, LiveDashboard
from .orchestrator import DemoOrchestrator
from .service import DEMO_DATA_SOURCE, DashboardService, UnknownCaseError
from .sources import LIVE_DATA_SOURCE, PhaseApis, ReadOnlyDatabase, SourceUnavailable
from .studio import Studio, build_studio

__all__ = [
    "DATA_SOURCE_HEADER",
    "build_live_components",
    "create_app",
    "create_demo_app",
    "create_live_app",
]

STATIC_DIR = Path(__file__).resolve().parent / "static"
LIVE_STATIC_DIR = STATIC_DIR / "live"
DEMO_STATIC_DIR = STATIC_DIR / "demo"

DATA_SOURCE_HEADER: Final[str] = "X-PLM-Data-Source"

ALLOWED_HOSTS: Final[frozenset[str]] = frozenset(
    {"127.0.0.1", "localhost", "[::1]", "testserver"})
"""Host names the dashboard answers to: loopback only (``testserver`` is Starlette's
TestClient). Any other Host header is a DNS-rebinding attempt and is refused, so a web
page whose name was re-pointed at 127.0.0.1 can never read the page or its secret."""

MUTATING_METHODS: Final[frozenset[str]] = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _host_name(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[: host.index("]") + 1] if "]" in host else host
    return host.rsplit(":", 1)[0] if ":" in host else host


def _refusal(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": ErrorShape(
        code=code, field_paths=[], message=message).model_dump()})


def _base_app(title: str, description: str, data_source: str) -> FastAPI:
    app = FastAPI(title=title, version="2.0.0", description=description)
    # No CORS: the page and its API share one origin, and no other origin (another
    # local port included) may read or drive it (review 2026-11-26).

    @app.middleware("http")
    async def same_machine_same_page(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = request.headers.get("host", "")
        if _host_name(host) not in ALLOWED_HOSTS:
            return _refusal(400, "host_not_allowed",
                            "the dashboard answers only to 127.0.0.1 or localhost")
        if request.method in MUTATING_METHODS:
            # A browser names where a request comes from; only the dashboard's own page
            # may change anything (a request without these headers is not a browser's).
            site = request.headers.get("sec-fetch-site")
            origin = request.headers.get("origin")
            if site is not None and site not in ("same-origin", "none"):
                return _refusal(403, "cross_site_request",
                                "only the dashboard's own page can do this")
            if origin is not None and origin.lower() not in (
                    f"http://{host.lower()}", f"https://{host.lower()}"):
                return _refusal(403, "cross_site_request",
                                "only the dashboard's own page can do this")
        return await call_next(request)

    @app.middleware("http")
    async def stamp_data_source(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers[DATA_SOURCE_HEADER] = data_source
        if request.url.path.startswith("/static/"):
            # The page's code changes with every dashboard update; a browser that kept an
            # old live.js showed an old Studio (2026-11-10). It revalidates instead.
            response.headers["Cache-Control"] = "no-cache"
        return response

    return app


def _serve_static(app: FastAPI, directory: Path, *, token: str | None = None) -> None:
    """``token``: the dashboard's per-launch page secret, written into the page so its
    buttons work without asking the owner. It is not the platform service token (which
    also opens every phase API): it only drives this dashboard, it changes with every
    launch, and only loopback hosts and the page's own origin are served."""
    app.mount("/static", StaticFiles(directory=str(directory)), name="static")
    index_file = directory / "index.html"

    @app.get("/", response_class=HTMLResponse)
    def get_root() -> HTMLResponse:
        page = index_file.read_text(encoding="utf-8")
        # Each script and style link carries its file's version, so a dashboard update
        # reaches every open browser on its next load, whatever it cached (2026-11-10).
        for name in ("live.js", "live.css"):
            stamp = int((directory / name).stat().st_mtime) if (directory / name).is_file() else 0
            page = page.replace(f'"/static/{name}"', f'"/static/{name}?v={stamp}"')
        if token:
            page = page.replace(
                "</head>",
                f'  <meta name="plm-service-token" content="{html.escape(token, quote=True)}">'
                "\n</head>", 1)
        return HTMLResponse(content=page, status_code=200,
                            headers={"Cache-Control": "no-store"})


# ================================================================================= live


class ResumeBody(BaseModel):
    actor: str
    role: str | None = None
    evidence: dict[str, str] = Field(default_factory=dict)
    notes: str = ""


class RejectBody(BaseModel):
    actor: str
    role: str | None = None
    notes: str = ""


class ExternalResolutionBody(BaseModel):
    actor: str
    role: str | None = None
    outcome: str = "CLEARED"
    evidence: dict[str, str] = Field(default_factory=dict)
    notes: str = ""


class ResendSignalBody(BaseModel):
    actor: str


class SwapArtBody(BaseModel):
    package_id: str
    choices: dict[str, str] = Field(description="A, B and C -> a path in the art library")
    note: str = ""


class StudioArtImportBody(BaseModel):
    pick: str | None = Field(default=None, description="the letter (A, B or C) of the "
                             "video's picture and first thumbnail; none: A")


class ApproveBody(BaseModel):
    video_checksums: dict[str, str] | None = Field(
        default=None, description="package id -> checksum of the video the page showed")


class StudioStartBody(BaseModel):
    music: str = Field(description="suno or flow_music: which tool the song prompts are for")
    subgenre: str | None = Field(
        default=None, description="the owner's sub-style; none: P2 picks (and avoids the "
                                  "sub-styles of the last picks)")
    length: str = Field(default="90_120m",
                        description="the video length: whole minutes from 20 to 120 "
                                    "(e.g. 95m), or 20_30m, 45_75m or 90_120m")
    request_id: str | None = Field(
        default=None, min_length=8, max_length=80,
        description="the page's id of this Start; a repeat with it starts nothing new")
    use_brief: bool = Field(
        default=False, description="the owner clicked \"Use Claude's brief\": its world, "
                                   "thumbnail style, motion and concept go to P3")
    theme: str | None = Field(
        default=None, max_length=200,
        description="the owner's theme for this video (e.g. Christmas / year-end): "
                    "Claude's songs, pictures and titles follow it")


def _http(refused: ActionRefused) -> HTTPException:
    return HTTPException(status_code=refused.status_code, detail=refused.error.model_dump())


def create_live_app(
    live: LiveDashboard,
    actions: ExceptionActions,
    *,
    platform: Settings | None = None,
    studio: Studio | None = None,
    listening: ListeningReview | None = None,
) -> FastAPI:
    """The live dashboard. ``platform=None`` keeps every mutating route closed (503)."""
    app = _base_app(
        "PLM Control Deck (live)",
        "The six PART XVII views over the PLM database and phase APIs, and the "
        "Exceptions actions over the R3 exception queue.",
        LIVE_DATA_SOURCE,
    )
    page_secret = secrets.token_urlsafe(32)
    require_token = require_dashboard_token(platform, page_secret)

    @app.get("/api/views/{name}")
    def get_view(name: str) -> dict[str, Any]:
        if name not in VIEW_NAMES:
            raise HTTPException(status_code=404, detail=ErrorShape(
                code="unknown_view", field_paths=["name"],
                message=f"views are {list(VIEW_NAMES)}").model_dump())
        return live.view(name)

    @app.get("/api/exceptions/{case_id}")
    def get_exception(case_id: str) -> dict[str, Any]:
        try:
            detail = live.exception_detail(case_id)
        except SourceUnavailable as exc:
            raise HTTPException(status_code=503, detail=ErrorShape(
                code="source_unavailable", field_paths=[exc.source],
                message=exc.reason).model_dump()) from None
        if detail is None:
            raise HTTPException(status_code=404, detail=ErrorShape(
                code="unknown_case", field_paths=["case_id"],
                message=f"no exception case {case_id!r}").model_dump())
        return detail

    @app.get("/api/reviewers")
    def get_reviewers() -> dict[str, Any]:
        reviewers = actions.reviewers
        return {"data_source": LIVE_DATA_SOURCE, "configured": reviewers is not None,
                "reviewers": [] if reviewers is None else reviewers.describe()}

    @app.post("/api/exceptions/{case_id}/resume", dependencies=[Depends(require_token)])
    async def resume(case_id: str, body: ResumeBody) -> dict[str, Any]:
        try:
            answer = await actions.resume(case_id, actor=body.actor, role=body.role,
                                          evidence=body.evidence, notes=body.notes)
        except ActionRefused as refused:
            raise _http(refused) from None
        return {"data_source": LIVE_DATA_SOURCE, "action": "resume", **answer}

    @app.post("/api/exceptions/{case_id}/reject", dependencies=[Depends(require_token)])
    async def reject(case_id: str, body: RejectBody) -> dict[str, Any]:
        try:
            answer = await actions.reject(case_id, actor=body.actor, role=body.role,
                                          notes=body.notes)
        except ActionRefused as refused:
            raise _http(refused) from None
        return {"data_source": LIVE_DATA_SOURCE, "action": "reject", **answer}

    @app.post("/api/exceptions/{case_id}/external-resolution",
              dependencies=[Depends(require_token)])
    async def external_resolution(case_id: str, body: ExternalResolutionBody) -> dict[str, Any]:
        try:
            answer = await actions.external_resolution(
                case_id, actor=body.actor, role=body.role, outcome=body.outcome,
                evidence=body.evidence, notes=body.notes)
        except ActionRefused as refused:
            raise _http(refused) from None
        return {"data_source": LIVE_DATA_SOURCE, "action": "external_resolution", **answer}

    @app.post("/api/pipeline/runs/{workflow_id}/signal", dependencies=[Depends(require_token)])
    async def resend_signal(workflow_id: str, body: ResendSignalBody) -> dict[str, Any]:
        try:
            answer = await actions.resend_signal(workflow_id, actor=body.actor)
        except ActionRefused as refused:
            raise _http(refused) from None
        return {"data_source": LIVE_DATA_SOURCE, "action": "resend_signal", **answer}

    if studio is not None:
        _studio_routes(app, studio, require_token)
    if listening is not None:
        _listening_routes(app, listening, require_token)
    _serve_static(app, LIVE_STATIC_DIR, token=(
        None if platform is None or platform.service_token is None else page_secret))
    return app


def require_dashboard_token(platform: Settings | None,
                            page_secret: str) -> Callable[..., None]:
    """The dashboard's write gate: the page's per-launch secret or the platform service
    token (scripts, tests). Without a configured service token everything stays closed
    (503), as in R15."""
    platform_gate = require_service_token(platform, surface="dashboard")

    def dependency(request: Request) -> None:
        token = request.headers.get(SERVICE_TOKEN_HEADER)
        if (token is not None and platform is not None and platform.service_token is not None
                and hmac.compare_digest(token.encode(), page_secret.encode())):
            return
        platform_gate(token)

    return dependency


def _range(request: Request, data: bytes, media_type: str) -> Response:
    """``data`` whole, or the one byte range the browser asks for (video seeking)."""
    total = len(data)
    header = request.headers.get("range", "")
    if not header.startswith("bytes="):
        return Response(content=data, media_type=media_type,
                        headers={"Accept-Ranges": "bytes"})
    first, _, last = header[6:].split(",")[0].partition("-")
    try:
        start = int(first) if first else max(0, total - int(last))
        end = min(int(last), total - 1) if first and last else total - 1
    except ValueError:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
    if start >= total or start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
    return Response(content=data[start:end + 1], status_code=206, media_type=media_type,
                    headers={"Accept-Ranges": "bytes",
                             "Content-Range": f"bytes {start}-{end}/{total}"})


class TextChangeBody(BaseModel):
    package_id: str
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    note: str = ""


class ThumbnailChangeBody(BaseModel):
    package_id: str
    thumbnail_id: str
    note: str = ""


class NewArtBody(BaseModel):
    package_id: str
    note: str


class ReplaceSongsBody(BaseModel):
    song_ids: list[str]
    note: str


class ReuseArtBody(BaseModel):
    from_package_id: str


class CancelBody(BaseModel):
    reason: str = ""


class SongsDoneBody(BaseModel):
    case_id: str = Field(description="the songs hold of the one project to continue")


SONG_UPLOAD_LIMIT: Final[int] = 512 * 1024 * 1024
"""The largest song upload (WAV or M4A) the Studio reads."""
IMAGE_UPLOAD_LIMIT: Final[int] = 50 * 1024 * 1024
"""The largest picture upload the Studio reads."""
_NO_STORE: Final[dict[str, str]] = {"Cache-Control": "no-store"}
"""For pictures served under a fixed address: after a new import or a remake the same
address holds a new image, which the browser must not show from its cache (owner
2026-12-20)."""
PLAYLIST_UPLOAD_LIMIT: Final[int] = 4 * 1024 * 1024 * 1024
"""The largest playlist upload (every song of a project in one file), streamed to disk."""


def _too_large(limit: int) -> HTTPException:
    return HTTPException(status_code=413, detail=ErrorShape(
        code="upload_too_large", field_paths=[],
        message=f"the file is larger than {limit // (1024 * 1024)} MB").model_dump())


async def _upload(request: Request, limit: int) -> bytes:
    """The request body, refused (413) by its Content-Length before it is read, and while
    it is read when it has none or it lies (review 2026-11-26, P2)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise _too_large(limit)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise _too_large(limit)
    return bytes(body)


async def _upload_to(request: Request, limit: int, target: Path) -> None:
    """The request body written to ``target`` as it arrives (a playlist can be larger
    than memory should hold), refused (413) like :func:`_upload`."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise _too_large(limit)
    size = 0
    with target.open("wb") as out:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise _too_large(limit)
            out.write(chunk)


def _studio_routes(app: FastAPI, studio: Studio, require_token: Any) -> None:
    """The Studio (``dashboard.studio``): reads are open like the views, every write
    needs the service token."""

    @app.exception_handler(SourceUnavailable)
    async def source_unavailable(request: Request, exc: SourceUnavailable) -> JSONResponse:
        # A source that cannot answer is a 503 with its reason, as the views report it,
        # not a plain 500 (review 2026-11-26, P2).
        return JSONResponse(status_code=503, content={"detail": ErrorShape(
            code="source_unavailable", field_paths=[exc.source],
            message=exc.reason).model_dump()})

    def guarded(call: Callable[[], Any]) -> Any:
        try:
            return call()
        except ActionRefused as refused:
            raise _http(refused) from None

    async def guarded_async(call: Callable[[], Awaitable[Any]]) -> Any:
        try:
            return await call()
        except ActionRefused as refused:
            raise _http(refused) from None

    @app.get("/api/studio")
    async def studio_overview() -> dict[str, Any]:
        return {"data_source": LIVE_DATA_SOURCE,
                **await asyncio.to_thread(guarded, studio.overview)}

    @app.get("/api/studio/start-options")
    async def studio_start_options() -> dict[str, Any]:
        return {"data_source": LIVE_DATA_SOURCE,
                **await asyncio.to_thread(guarded, studio.start_options)}

    @app.get("/api/studio/projects")
    async def studio_projects() -> dict[str, Any]:
        """Every project, newest first, and what the dashboard is working on."""
        return {"data_source": LIVE_DATA_SOURCE,
                "projects": await asyncio.to_thread(guarded, studio.projects)}

    @app.get("/api/studio/projects/{number}")
    async def studio_project(number: int) -> dict[str, Any]:
        return {"data_source": LIVE_DATA_SOURCE,
                **await asyncio.to_thread(guarded, lambda: studio.project(number))}

    @app.post("/api/studio/projects/{number}/cancel", dependencies=[Depends(require_token)])
    async def studio_cancel(number: int, body: CancelBody) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(
            lambda: studio.cancel_project(number, body.reason))
        return result

    @app.post("/api/studio/projects/{number}/replace-songs",
              dependencies=[Depends(require_token)])
    async def studio_project_songs(number: int, body: ReplaceSongsBody) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(
            lambda: studio.replace_project_songs(number, body.song_ids, body.note))
        return result

    @app.post("/api/studio/holds/{case_id}/retry", dependencies=[Depends(require_token)])
    async def studio_retry(case_id: str) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(lambda: studio.retry_hold(case_id))
        return result

    @app.get("/api/studio/songs/{stem}/audio")
    async def studio_song_audio(stem: str, request: Request) -> Response:
        path = await asyncio.to_thread(guarded, lambda: studio.song_file(stem))
        data = await asyncio.to_thread(path.read_bytes)
        return _range(request, data, "audio/wav")

    @app.post("/api/studio/start", dependencies=[Depends(require_token)])
    async def studio_start(body: StudioStartBody) -> dict[str, Any]:
        return {"started": await guarded_async(
            lambda: studio.start_run(body.music, body.subgenre, body.length,
                                     body.request_id, use_brief=body.use_brief,
                                     theme=body.theme))}

    @app.put("/api/studio/songs/{stem}", dependencies=[Depends(require_token)])
    async def studio_song(stem: str, request: Request) -> dict[str, Any]:
        data = await _upload(request, SONG_UPLOAD_LIMIT)
        # In a thread: an M4A is decoded by ffmpeg, which takes seconds.
        saved: dict[str, Any] = await asyncio.to_thread(
            guarded, lambda: studio.save_song(stem, data))
        return saved

    @app.put("/api/studio/playlist", dependencies=[Depends(require_token)])
    async def studio_playlist(request: Request, stems: str) -> dict[str, Any]:
        """One file with the songs ``stems`` (comma-separated, in order), split and saved."""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "playlist.upload"
            await _upload_to(request, PLAYLIST_UPLOAD_LIMIT, source)
            saved: dict[str, Any] = await asyncio.to_thread(guarded, lambda: studio.save_playlist(
                [s for s in stems.split(",") if s], source))
        return saved

    @app.post("/api/studio/songs/done", dependencies=[Depends(require_token)])
    async def studio_songs_done(body: SongsDoneBody) -> dict[str, Any]:
        return {"resumed": await guarded_async(lambda: studio.songs_done(body.case_id))}

    @app.get("/api/studio/thumbnails/{package_id}/{letter}")
    def studio_art(package_id: str, letter: str) -> Response:
        data, kind = guarded(lambda: studio.art_file(package_id, letter))
        return Response(content=data, media_type=kind, headers=_NO_STORE)

    @app.put("/api/studio/thumbnails/{package_id}/{letter}",
             dependencies=[Depends(require_token)])
    async def studio_art_upload(package_id: str, letter: str,
                                request: Request) -> dict[str, Any]:
        data = await _upload(request, IMAGE_UPLOAD_LIMIT)
        saved: dict[str, Any] = await asyncio.to_thread(
            guarded, lambda: studio.save_art(package_id, letter, data))
        return saved

    @app.post("/api/studio/thumbnails/{package_id}/import",
              dependencies=[Depends(require_token)])
    async def studio_art_import(package_id: str,
                                body: StudioArtImportBody | None = None) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(
            lambda: studio.import_thumbnails(package_id, pick=body.pick if body else None))
        return result

    @app.get("/api/studio/packages/{package_id}/video")
    async def studio_video(package_id: str) -> Response:
        # A file per checksum, served by FileResponse with its own range support
        # (review 2026-11-26 #21).
        path = await asyncio.to_thread(guarded, lambda: studio.video_file(package_id))
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/studio/packages/{package_id}/thumbnails/{variant}")
    async def studio_thumbnail(package_id: str, variant: str) -> Response:
        data = await asyncio.to_thread(guarded, lambda: studio.thumbnail(package_id, variant))
        return Response(content=data, media_type="image/png" if data[1:4] == b"PNG"
                        else "image/jpeg", headers=_NO_STORE)

    @app.post("/api/studio/approvals/{case_id}/approve", dependencies=[Depends(require_token)])
    async def studio_approve(case_id: str,
                             body: ApproveBody | None = None) -> dict[str, Any]:
        shown = None if body is None else body.video_checksums
        result: dict[str, Any] = await guarded_async(lambda: studio.approve(case_id, shown))
        return result

    @app.post("/api/studio/approvals/{case_id}/changes/text",
              dependencies=[Depends(require_token)])
    async def studio_change_text(case_id: str, body: TextChangeBody) -> dict[str, Any]:
        result: dict[str, Any] = await asyncio.to_thread(guarded, lambda: studio.edit_text(
            case_id, body.package_id, title=body.title, description=body.description,
            tags=body.tags, note=body.note))
        return result

    @app.post("/api/studio/approvals/{case_id}/changes/thumbnail",
              dependencies=[Depends(require_token)])
    async def studio_change_thumbnail(case_id: str,
                                      body: ThumbnailChangeBody) -> dict[str, Any]:
        result: dict[str, Any] = await asyncio.to_thread(guarded, lambda: studio.choose_thumbnail(
            case_id, body.package_id, body.thumbnail_id, body.note))
        return result

    @app.get("/api/studio/art-library/{package_id}/{rel:path}")
    def studio_library_file(package_id: str, rel: str) -> Response:
        data, kind = guarded(lambda: studio.library_file(package_id, rel))
        return Response(content=data, media_type=kind, headers=_NO_STORE)

    @app.put("/api/studio/art-library/{package_id}", dependencies=[Depends(require_token)])
    async def studio_library_upload(package_id: str, request: Request) -> dict[str, Any]:
        data = await _upload(request, IMAGE_UPLOAD_LIMIT)
        added: dict[str, Any] = await asyncio.to_thread(
            guarded, lambda: studio.add_to_library(package_id, data))
        return added

    @app.post("/api/studio/approvals/{case_id}/changes/swap-art",
              dependencies=[Depends(require_token)])
    async def studio_swap_art(case_id: str, body: SwapArtBody) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(lambda: studio.swap_art(
            case_id, body.package_id, body.choices, body.note))
        return result

    @app.post("/api/studio/approvals/{case_id}/changes/new-art",
              dependencies=[Depends(require_token)])
    async def studio_change_art(case_id: str, body: NewArtBody) -> dict[str, Any]:
        result: dict[str, Any] = await asyncio.to_thread(guarded, lambda: studio.request_new_art(
            case_id, body.package_id, body.note))
        return result

    @app.post("/api/studio/approvals/{case_id}/changes/replace-songs",
              dependencies=[Depends(require_token)])
    async def studio_change_songs(case_id: str, body: ReplaceSongsBody) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(
            lambda: studio.replace_songs(case_id, body.song_ids, body.note))
        return result

    @app.post("/api/studio/thumbnails/{package_id}/reuse", dependencies=[Depends(require_token)])
    async def studio_reuse_art(package_id: str, body: ReuseArtBody) -> dict[str, Any]:
        result: dict[str, Any] = await asyncio.to_thread(
            guarded, lambda: studio.reuse_art(package_id, body.from_package_id))
        return result

    @app.post("/api/studio/approvals/{case_id}/reject", dependencies=[Depends(require_token)])
    async def studio_reject(case_id: str) -> dict[str, Any]:
        result: dict[str, Any] = await guarded_async(lambda: studio.reject(case_id))
        return result


class ListeningLabelBody(BaseModel):
    pair_id: str = Field(max_length=64)
    a: str = Field(pattern=r"^[0-9a-f]{64}$", description="song A's SHA-256")
    b: str = Field(pattern=r"^[0-9a-f]{64}$", description="song B's SHA-256")
    overall: str = Field(description="similar or different")
    aspects: dict[str, str] = Field(
        description="rhythm, melody, instrumentation, structure: similar, different or unsure")


def _listening_routes(app: FastAPI, listening: ListeningReview, require_token: Any) -> None:
    """The Studio's listening page (``dashboard.listening``, variety plan phase 3)."""

    def guarded(call: Callable[[], Any]) -> Any:
        try:
            return call()
        except ActionRefused as refused:
            raise _http(refused) from None

    @app.get("/api/studio/listening")
    async def listening_queue() -> dict[str, Any]:
        return {"data_source": LIVE_DATA_SOURCE,
                **await asyncio.to_thread(guarded, listening.queue)}

    @app.get("/api/studio/listening/audio/{sha256}")
    async def listening_audio(sha256: str, request: Request) -> Response:
        data = await asyncio.to_thread(guarded, lambda: listening.audio(sha256))
        return _range(request, data, "audio/wav")

    @app.post("/api/studio/listening/labels", dependencies=[Depends(require_token)])
    async def listening_label(body: ListeningLabelBody) -> dict[str, Any]:
        result: dict[str, Any] = await asyncio.to_thread(guarded, lambda: listening.label(
            body.pair_id, body.a, body.b, body.overall, body.aspects))
        return result


def build_live_components(
    platform: Settings | None,
    *,
    reviewers_file: str | Path | None,
    service_urls_env: dict[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    signaller: PipelineSignaller | None = None,
    clock: Clock | None = None,
) -> tuple[LiveDashboard, ExceptionActions]:
    """Wire the live dashboard from configuration.

    ``platform=None`` (settings unavailable) leaves the database, the phase APIs and
    Temporal unconfigured: every panel reports unavailable and every action is refused.
    A reviewer file that cannot be read or validated raises: a misconfigured directory
    is an error at startup, never an empty (or open) one.
    """
    from ..db import build_engine
    from ..service_urls import LOOPBACK_HOST, service_urls

    reviewers = None if reviewers_file is None else ReviewerConfig.from_json_file(reviewers_file)
    factory = None
    if platform is not None:
        factory = sessionmaker(bind=build_engine(platform))
    urls = service_urls(env=service_urls_env, default_host=LOOPBACK_HOST)
    token = None
    if platform is not None and platform.service_token is not None:
        token = platform.service_token.get_secret_value()
    database = ReadOnlyDatabase(factory)
    apis = PhaseApis(urls, token=token, transport=transport)
    live = LiveDashboard(database, apis, reviewers=reviewers, clock=clock)
    resolved_signaller = signaller
    if resolved_signaller is None and platform is not None:
        resolved_signaller = TemporalSignaller(platform)
    actions = ExceptionActions(factory, reviewers=reviewers, signaller=resolved_signaller,
                               clock=clock)
    return live, actions


# ================================================================================= demo


class PipelineRunRequest(BaseModel):
    mode: str = "full"


class QAResolveRequest(BaseModel):
    case_id: str
    resolution: str = "CLEARED_BY_OVERRIDE"
    notes: str = ""


def _items(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"data_source": DEMO_DATA_SOURCE, "items": items}


def create_demo_app(
    service: DashboardService | None = None,
    orchestrator: DemoOrchestrator | None = None,
    *,
    platform: Settings | None = None,
) -> FastAPI:
    """The demo dashboard (``--demo``). ``platform=None`` keeps every mutating route closed."""
    app = _base_app(
        "PLM Control Deck (demo data)",
        "Fixed demo data and a scripted pipeline playback, served only behind --demo. "
        "It does not read or drive the pipeline.",
        DEMO_DATA_SOURCE,
    )
    srv = service or DashboardService()
    orch = orchestrator or DemoOrchestrator()
    require_token = require_service_token(platform, surface="dashboard")

    @app.get("/api/stats")
    def get_stats() -> dict[str, Any]:
        return {**srv.get_stats(), "data_source": DEMO_DATA_SOURCE}

    @app.get("/api/arms")
    def get_arms() -> dict[str, Any]:
        return _items(srv.get_arms())

    @app.get("/api/candidates")
    def get_candidates() -> dict[str, Any]:
        return _items(srv.get_candidates())

    @app.get("/api/audio/{candidate_id}")
    def get_audio(candidate_id: str) -> Response:
        wav_bytes = srv.generate_audio_wav(candidate_id)
        return Response(content=wav_bytes, media_type="audio/wav")

    @app.get("/api/releases")
    def get_releases() -> dict[str, Any]:
        return _items(srv.get_releases())

    @app.post("/api/pipeline/run", dependencies=[Depends(require_token)])
    async def run_pipeline(payload: PipelineRunRequest | None = None) -> dict[str, Any]:
        mode = payload.mode if payload else "full"
        run_id = await orch.start_run(mode=mode)
        return {"run_id": run_id, "status": "started", "mode": mode,
                "data_source": DEMO_DATA_SOURCE}

    @app.get("/api/pipeline/events")
    async def stream_events() -> StreamingResponse:
        async def event_generator() -> AsyncGenerator[str, None]:
            async for ev in orch.subscribe():
                yield f"data: {json.dumps(ev)}\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/qa/resolve", dependencies=[Depends(require_token)])
    def resolve_qa(payload: QAResolveRequest) -> dict[str, Any]:
        try:
            resolved = srv.resolve_qa_case(
                case_id=payload.case_id,
                resolution=payload.resolution,
                notes=payload.notes,
            )
        except UnknownCaseError:
            raise HTTPException(
                status_code=404,
                detail=ErrorShape(
                    code="unknown_case",
                    field_paths=["case_id"],
                    message=f"no quarantined case {payload.case_id!r}",
                ).model_dump(),
            ) from None
        return {**resolved, "data_source": DEMO_DATA_SOURCE}

    _serve_static(app, DEMO_STATIC_DIR)
    return app


def create_app(
    *,
    demo: bool = False,
    platform: Settings | None = None,
    reviewers_file: str | Path | None = None,
) -> FastAPI:
    """The dashboard the CLI serves: live unless ``demo`` is set explicitly."""
    if demo:
        return create_demo_app(platform=platform)
    from ..service_urls import LOOPBACK_HOST, service_urls

    live, actions = build_live_components(platform, reviewers_file=reviewers_file)
    urls = service_urls(default_host=LOOPBACK_HOST)
    token = (None if platform is None or platform.service_token is None
             else platform.service_token.get_secret_value())
    studio = build_studio(platform, live, actions, PhaseApis(urls, token=token), urls)
    return create_live_app(live, actions, platform=platform, studio=studio,
                           listening=build_listening(platform))
