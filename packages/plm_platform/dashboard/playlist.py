"""One long audio file with every song of a project, split back into its songs.

Owner, 2026-12-04: the songs of a project arrive as one playlist file, in the order of
the project's songs. The split finds the quiet gaps between songs (every 50 ms window
under :data:`SILENCE_DB` for at least :data:`MIN_GAP_SECONDS`, never at the very start
or end) and cuts in the middle of the ``count - 1`` longest ones. A WAV is cut sample for
sample in its own format, nothing resampled or re-encoded; any other file (an M4A) is
first decoded to a 16-bit WAV by ffmpeg, as a single M4A song is.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = ["Piece", "PlaylistError", "find_cuts", "split_playlist"]

SILENCE_DB: Final[float] = -50.0
MIN_GAP_SECONDS: Final[float] = 0.4
MIN_SONG_SECONDS: Final[float] = 30.0
WINDOW_SECONDS: Final[float] = 0.05

_DTYPES: Final[dict[str, str]] = {"PCM_16": "int16", "PCM_24": "int32", "PCM_32": "int32",
                                  "FLOAT": "float32", "DOUBLE": "float64"}


class PlaylistError(ValueError):
    """The file cannot be split into the asked number of songs (the message says why)."""


@dataclass(frozen=True, slots=True)
class Piece:
    path: Path
    seconds: float


def _as_wav(source: Path, folder: Path) -> Path:
    with source.open("rb") as f:
        head = f.read(12)
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return source
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise PlaylistError("ffmpeg is not installed, so only a WAV playlist can be read")
    target = folder / "playlist.wav"
    done = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(source), "-vn",
         "-map_metadata", "-1", "-c:a", "pcm_s16le", str(target)],
        capture_output=True, check=False, timeout=900)
    if done.returncode != 0 or not target.is_file():
        raise PlaylistError("ffmpeg could not read the file: "
                            + done.stderr.decode(errors="replace")[:200])
    return target


def _window_levels(wav: Path) -> tuple[list[float], int, int]:
    """dBFS of every 50 ms window (all channels), the window length and the sample rate."""
    import numpy as np
    import soundfile as sf  # type: ignore[import-untyped]

    rate = sf.info(str(wav)).samplerate
    window = max(1, round(rate * WINDOW_SECONDS))
    levels: list[float] = []
    for block in sf.blocks(str(wav), blocksize=window, dtype="float32", always_2d=True):
        rms = float(np.sqrt(np.mean(np.square(block)))) if block.size else 0.0
        levels.append(20 * np.log10(rms) if rms > 0 else -200.0)
    return levels, window, rate


def find_cuts(levels: list[float], count: int, *, window: int, rate: int) -> list[int]:
    """The frames to cut at for ``count`` songs: the middle of the ``count - 1`` longest
    quiet gaps, in order."""
    gaps: list[tuple[int, int]] = []  # (first window, windows long)
    start = None
    for index, level in enumerate([*levels, 0.0]):  # a loud end closes the last run
        if level < SILENCE_DB:
            start = index if start is None else start
            continue
        if start is not None and start > 0 and index < len(levels):
            gaps.append((start, index - start))
        start = None
    least = max(1, round(MIN_GAP_SECONDS / WINDOW_SECONDS))
    gaps = [g for g in gaps if g[1] >= least]
    if len(gaps) < count - 1:
        raise PlaylistError(
            f"found {len(gaps)} quiet gap(s) between songs, but {count} songs need "
            f"{count - 1}: is every song in the file, with a short silence between them?")
    chosen = sorted(sorted(gaps, key=lambda g: g[1], reverse=True)[:count - 1])
    cuts = [(first + length // 2) * window for first, length in chosen]
    edges = [0, *cuts, len(levels) * window]
    short = [n + 1 for n in range(count) if (edges[n + 1] - edges[n]) / rate < MIN_SONG_SECONDS]
    if short:
        raise PlaylistError(
            f"song {short[0]} would be under {MIN_SONG_SECONDS:.0f} seconds: the file does "
            f"not look like {count} songs in a row")
    return cuts


def split_playlist(source: Path, count: int, folder: Path) -> list[Piece]:
    """Cut ``source`` into ``count`` WAVs in ``folder`` (``song-01.wav``...), in order."""
    import soundfile as sf

    if count < 1:
        raise PlaylistError("no song to fill")
    wav = _as_wav(source, folder)
    try:
        info = sf.info(str(wav))
    except RuntimeError as exc:
        raise PlaylistError(f"the file is not readable audio: {exc}") from exc
    levels, window, rate = _window_levels(wav)
    cuts = find_cuts(levels, count, window=window, rate=rate) if count > 1 else []
    edges = [0, *cuts, info.frames]
    dtype = _DTYPES.get(info.subtype, "float32")
    pieces = []
    for n in range(count):
        target = folder / f"song-{n + 1:02d}.wav"
        data, _ = sf.read(str(wav), start=edges[n], stop=edges[n + 1], dtype=dtype,
                          always_2d=True)
        sf.write(str(target), data, info.samplerate, subtype=info.subtype, format="WAV")
        pieces.append(Piece(target, (edges[n + 1] - edges[n]) / info.samplerate))
    return pieces
