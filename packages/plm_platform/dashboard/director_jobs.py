"""What the director's Phase 2 steps share (variety plan 2026-11-28 §2.3, §2.6, §2.7).

Each step runs once per thing it writes about (a package, a hold) on the
:class:`~.director.Director`'s background runner and its log, and stores its answer once
as a JSON file under the director's folder (the folder of ``data/director/log.jsonl``),
so a restarted Studio replays it instead of asking Claude again.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .director import Director, DirectorUnavailable, _write_atomic

__all__ = ["failure_reason", "read_once", "retry_if_transient", "start_once", "store_once",
           "stored_path"]


def stored_path(director: Director | None, kind: str, name: str) -> Path | None:
    """``<director folder>/<kind>/<name>.json``; ``None`` when the director is off or keeps
    no log (nothing could be stored, so nothing is asked)."""
    if director is None or not director.enabled or director.log_path is None:
        return None
    return director.log_path.parent / kind / f"{name}.json"


def read_once(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def store_once(path: Path, record: dict[str, Any]) -> bool:
    """Write ``record`` unless the file exists (stored once); whether it was written."""
    if path.is_file():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, json.dumps(record, indent=1, ensure_ascii=False) + "\n")
    return True


def start_once(director: Director, key: str, job: Callable[[], None]) -> bool:
    """Run ``job`` in the director's background once per process for ``key``; the
    director shows ``key`` as writing until it ends."""
    def run() -> None:
        try:
            job()
        finally:
            with director._lock:
                director._running.discard(key)

    return director._start(key, run)


def failure_reason(exc: BaseException) -> str:
    return (f"{exc.reason}: {exc.detail}" if isinstance(exc, DirectorUnavailable)
            else f"{type(exc).__name__}: {exc}")[:300]


def retry_if_transient(director: Director, key: str, exc: BaseException) -> bool:
    """A failure Claude may not repeat (timeout, usage limit, CLI missing, daily cap) is
    not stored: the job is asked again on a later pass, as the director's own requests
    are (variety plan 1.7). Whether it was transient."""
    from .director import TRANSIENT

    if isinstance(exc, DirectorUnavailable) and exc.reason in TRANSIENT:
        director._retry_later(key)
        return True
    return False
