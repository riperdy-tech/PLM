"""Per-song audio features, measured once per recording (variety plan 1.3, 2026-11-28).

One :class:`SongAudioFeatures` per WAV SHA-256 and :data:`EXTRACTOR_VERSION`, stored in
``media.song_audio_features`` when P4 imports a song (and once for every older song by
``plm media backfill-song-features``). Everything is measured from one decode of the
recording (``pcm``), at 11025 Hz mono:

* ``texture`` (192): P6's four-snapshot spectral signature (:mod:`.features`);
* ``rhythm`` (32), ``pitch_motion`` (96), ``energy_shape`` (16): the contrast probe's
  onset, pitch-class-by-section and energy-trajectory vectors (:mod:`.contrast_probe`);
* ``mfcc_mean`` / ``mfcc_std`` (13 each): mel-cepstrum over 40 mel bands, mean and spread;
* ``chroma`` (12): the song's mean pitch-class profile, unit-normalised;
* scalars: spectral centroid / rolloff (85 %) as a fraction of Nyquist and spectral
  flatness, each mean and spread over the audible frames; onset density (onsets per
  second); BPM, energy (``energy_mean``) and duration; ``camelot`` key.

Every unknown is ``None`` with its reason in :attr:`SongAudioFeatures.unknown`, never 0.

:func:`distance_matrix` turns features into one number per pair, 0 (same) .. 1: a weighted
mean of per-block distances (:data:`DISTANCE_WEIGHTS`) over the blocks both songs have.
These are signal-processing proxies, not melody recognition or rights clearance. The
default weights are untuned; a tuned sound policy (:mod:`..playlist.sound_policy`, fitted
to the owner's listening labels) may replace them once there are enough labels.
"""

from __future__ import annotations

import hashlib
import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import gcd
from typing import Any, Final

import numpy as np
import numpy.typing as npt
import soundfile as sf  # type: ignore[import-untyped]
from scipy.fft import dct  # type: ignore[import-untyped]
from scipy.signal import resample_poly  # type: ignore[import-untyped]

from .contrast_probe import contrast_vectors
from .features import TrackFeatures, measure_features

__all__ = [
    "DISTANCE_WEIGHTS",
    "EXTRACTOR_VERSION",
    "SCALARS",
    "VECTOR_SIZES",
    "SongAudioFeatures",
    "block_distance_matrices",
    "block_distances",
    "centroid",
    "decode_pcm",
    "distance_matrix",
    "measure_song_features",
    "song_distance",
    "video_sound_fingerprint",
]

FloatArray = npt.NDArray[np.float64]
EXTRACTOR_VERSION: Final[str] = "song-features-v1"
_RATE: Final[int] = 11025
_FRAME: Final[int] = 2048
_HOP: Final[int] = 512
_MEL_BANDS: Final[int] = 40
_MFCC: Final[int] = 13
_MAX_SECONDS: Final[int] = 900
_AUDIBLE_DB: Final[float] = -60.0
"""Frames this far below the loudest frame are left out of the spectral summaries."""

VECTOR_SIZES: Final[Mapping[str, int]] = {
    "texture": 192, "rhythm": 32, "pitch_motion": 96, "energy_shape": 16,
    "mfcc_mean": _MFCC, "mfcc_std": _MFCC, "chroma": 12,
}
SCALARS: Final[tuple[str, ...]] = (
    "spectral_centroid_mean", "spectral_centroid_std", "spectral_rolloff_mean",
    "spectral_rolloff_std", "spectral_flatness_mean", "spectral_flatness_std",
    "onset_density", "bpm", "energy", "duration_seconds",
)
DISTANCE_WEIGHTS: Final[Mapping[str, float]] = {
    "texture": 0.20, "mfcc": 0.20, "rhythm": 0.15, "pitch_motion": 0.15,
    "chroma": 0.10, "spectral": 0.10, "energy_shape": 0.05, "tempo": 0.05,
}
_CONTRAST_NAMES: Final[Mapping[str, str]] = {
    "rhythm_onset_proxy": "rhythm", "pitch_class_motion_proxy": "pitch_motion",
    "energy_arc_proxy": "energy_shape",
}
_UNIT_BLOCKS: Final[tuple[str, ...]] = ("rhythm", "pitch_motion", "chroma", "energy_shape")


@dataclass(frozen=True, slots=True)
class SongAudioFeatures:
    """One recording's measured features (see the module docstring)."""

    sha256: str
    extractor_version: str
    vectors: Mapping[str, tuple[float, ...] | None]
    scalars: Mapping[str, float | None]
    camelot: str | None
    unknown: Mapping[str, str] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        """The stored form (``features_json``), rounded to 6 decimals."""
        return {
            "vectors": {name: None if (v := self.vectors.get(name)) is None
                        else [round(x, 6) for x in v] for name in VECTOR_SIZES},
            "scalars": {name: None if (s := self.scalars.get(name)) is None
                        else round(s, 6) for name in SCALARS},
            "camelot": self.camelot,
            "unknown": dict(sorted(self.unknown.items())),
        }

    @classmethod
    def from_json(cls, sha256: str, extractor_version: str,
                  data: Mapping[str, Any]) -> SongAudioFeatures:
        """Read a stored row back; a malformed value becomes unknown, never a number."""
        unknown = dict(data.get("unknown") or {})
        raw_vectors = data.get("vectors") or {}
        vectors: dict[str, tuple[float, ...] | None] = {}
        for name, size in VECTOR_SIZES.items():
            value = raw_vectors.get(name) if isinstance(raw_vectors, Mapping) else None
            if value is None:
                vectors[name] = None
            elif (isinstance(value, list) and len(value) == size
                  and all(_is_number(x) for x in value)):
                vectors[name] = tuple(float(x) for x in value)
            else:
                vectors[name] = None
                unknown[name] = "invalid_stored_vector"
        raw_scalars = data.get("scalars") or {}
        scalars: dict[str, float | None] = {}
        for name in SCALARS:
            value = raw_scalars.get(name) if isinstance(raw_scalars, Mapping) else None
            scalars[name] = float(value) if isinstance(value, int | float) and _is_number(
                value) else None
        camelot = data.get("camelot")
        return cls(sha256=sha256, extractor_version=extractor_version, vectors=vectors,
                   scalars=scalars, camelot=camelot if isinstance(camelot, str) else None,
                   unknown=unknown)


def _is_number(value: object) -> bool:
    return (isinstance(value, int | float) and not isinstance(value, bool)
            and math.isfinite(value))


def _unmeasured(sha256: str, reason: str) -> SongAudioFeatures:
    return SongAudioFeatures(
        sha256=sha256, extractor_version=EXTRACTOR_VERSION,
        vectors=dict.fromkeys(VECTOR_SIZES), scalars=dict.fromkeys(SCALARS), camelot=None,
        unknown={"all": reason})


def decode_pcm(audio: bytes) -> tuple[FloatArray, int] | None:
    """``(frames, channels)`` float64 samples and the rate, or ``None`` if undecodable."""
    try:
        samples, rate = sf.read(io.BytesIO(audio), dtype="float64", always_2d=True)
    except (RuntimeError, ValueError, TypeError, sf.LibsndfileError):
        return None
    return samples, int(rate)


def _unit(values: FloatArray) -> tuple[float, ...] | None:
    norm = float(np.linalg.norm(values))
    if not math.isfinite(norm) or norm <= 1e-12:
        return None
    return tuple((values / norm).tolist())


def _mel_filterbank(rate: int, size: int, bands: int) -> FloatArray:
    def mel(hz: FloatArray) -> FloatArray:
        return 2595.0 * np.log10(1.0 + hz / 700.0)

    def hz(m: FloatArray) -> FloatArray:
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    freqs = np.fft.rfftfreq(size, 1.0 / rate)
    edges = hz(np.linspace(mel(np.array(40.0)), mel(np.array(rate / 2.0)), bands + 2))
    bank = np.zeros((bands, len(freqs)))
    for i in range(bands):
        lo, mid, hi = edges[i], edges[i + 1], edges[i + 2]
        rising = (freqs - lo) / (mid - lo)
        falling = (hi - freqs) / (hi - mid)
        bank[i] = np.maximum(0.0, np.minimum(rising, falling))
    return bank


def _spectral(signal: FloatArray, unknown: dict[str, str]
              ) -> tuple[dict[str, tuple[float, ...] | None], dict[str, float | None]]:
    """MFCC, chroma, centroid / rolloff / flatness and onset density, in bounded batches."""
    vectors: dict[str, tuple[float, ...] | None] = dict.fromkeys(
        ("mfcc_mean", "mfcc_std", "chroma"))
    scalars: dict[str, float | None] = dict.fromkeys(
        ("spectral_centroid_mean", "spectral_centroid_std", "spectral_rolloff_mean",
         "spectral_rolloff_std", "spectral_flatness_mean", "spectral_flatness_std",
         "onset_density"))
    if len(signal) < _FRAME * 4:
        unknown["spectral"] = "too_short"
        return vectors, scalars
    frames = np.lib.stride_tricks.sliding_window_view(signal, _FRAME)[::_HOP]
    window = np.hanning(_FRAME)
    freqs = np.fft.rfftfreq(_FRAME, 1.0 / _RATE)
    nyquist = _RATE / 2.0
    bank = _mel_filterbank(_RATE, _FRAME, _MEL_BANDS)
    tonal = (freqs >= 80.0) & (freqs <= 2100.0)
    pitch_class = np.rint(69 + 12 * np.log2(freqs[tonal] / 440.0)).astype(int) % 12
    totals, centroids, rolloffs, flatness, mfccs, flux = [], [], [], [], [], []
    chroma = np.zeros(12)
    previous: FloatArray | None = None
    for start in range(0, len(frames), 256):
        magnitude = np.abs(np.fft.rfft(frames[start:start + 256] * window, axis=1))
        power = magnitude ** 2
        total = power.sum(axis=1)
        safe = np.maximum(total, 1e-20)
        totals.append(total)
        centroids.append((power * freqs).sum(axis=1) / safe / nyquist)
        reached = np.cumsum(power, axis=1) >= 0.85 * total[:, None]
        rolloffs.append(freqs[np.argmax(reached, axis=1)] / nyquist)
        flatness.append(np.exp(np.log(power + 1e-20).mean(axis=1))
                        / np.maximum(power.mean(axis=1), 1e-20))
        mel_power = power @ bank.T
        mfccs.append(dct(np.log(mel_power + 1e-10), type=2, norm="ortho", axis=1)[:, :_MFCC])
        chroma += np.bincount(pitch_class, weights=magnitude[:, tonal].sum(axis=0),
                              minlength=12)
        log_magnitude = np.log1p(magnitude)
        stacked = log_magnitude if previous is None else np.vstack([previous, log_magnitude])
        flux.append(np.maximum(np.diff(stacked, axis=0), 0.0).sum(axis=1))
        previous = log_magnitude[-1:]
    total_all = np.concatenate(totals)
    loudest = float(total_all.max())
    if loudest <= 1e-20:
        unknown["spectral"] = "silent"
        return vectors, scalars
    audible = total_all >= loudest * 10 ** (_AUDIBLE_DB / 10)
    for name, parts in (("spectral_centroid", centroids), ("spectral_rolloff", rolloffs),
                        ("spectral_flatness", flatness)):
        values = np.concatenate(parts)[audible]
        scalars[f"{name}_mean"] = float(values.mean())
        scalars[f"{name}_std"] = float(values.std())
    cepstrum = np.concatenate(mfccs)[audible]
    vectors["mfcc_mean"] = tuple(cepstrum.mean(axis=0).tolist())
    vectors["mfcc_std"] = tuple(cepstrum.std(axis=0).tolist())
    vectors["chroma"] = _unit(chroma)
    if vectors["chroma"] is None:
        unknown["chroma"] = "no_tonal_content"
    envelope = np.concatenate(flux)
    scalars["onset_density"] = _onset_density(envelope, len(signal) / _RATE)
    return vectors, scalars


def _onset_density(flux: FloatArray, seconds: float) -> float:
    """Onsets per second: local maxima of the spectral flux above a robust threshold
    (and at least twice the typical flux, so a sustained sound has none), at least 0.1 s
    apart."""
    if len(flux) < 3 or seconds <= 0 or float(flux.max()) <= 0:
        return 0.0
    median = float(np.median(flux))
    spread = float(np.median(np.abs(flux - median)))
    threshold = max(median + 3.0 * spread, 0.2 * float(flux.max()), 2.0 * median)
    peaks = np.flatnonzero((flux[1:-1] > flux[:-2]) & (flux[1:-1] >= flux[2:])
                           & (flux[1:-1] > threshold)) + 1
    gap = max(1, round(0.1 * _RATE / _HOP))
    count, last = 0, -gap
    for peak in peaks:
        if peak - last >= gap:
            count += 1
            last = int(peak)
    return count / seconds


def measure_song_features(audio: bytes, *, pcm: tuple[FloatArray, int] | None = None,
                          sha256: str | None = None,
                          track: TrackFeatures | None = None) -> SongAudioFeatures:
    """Measure one recording from a single decode.

    ``pcm`` is the recording already decoded (as :func:`decode_pcm` returns it); ``audio``
    is then only hashed, unless ``sha256`` is given too. ``track`` is P6's
    :func:`~.features.measure_features` result for the same decode, reused for BPM, key,
    energy and the texture signature instead of measuring them twice."""
    digest = sha256 or hashlib.sha256(audio).hexdigest()
    decoded = pcm if pcm is not None else decode_pcm(audio)
    if decoded is None:
        return _unmeasured(digest, "undecodable")
    samples, rate = decoded
    if rate < 8000 or rate > 192000 or not 1 <= samples.shape[1] <= 8:
        return _unmeasured(digest, "unsupported_rate_or_channels")
    if len(samples) < rate or len(samples) / rate > _MAX_SECONDS:
        return _unmeasured(digest, "unsupported_length")
    if not np.all(np.isfinite(samples)):
        return _unmeasured(digest, "nonfinite_pcm")
    if track is None:
        track = measure_features(digest, b"", pcm=(samples, rate))
    mono = samples.mean(axis=1)
    scale = gcd(rate, _RATE)
    signal = np.asarray(resample_poly(mono, _RATE // scale, rate // scale), dtype=np.float64)

    unknown: dict[str, str] = {}
    contrast, contrast_unknown = contrast_vectors(signal)
    vectors: dict[str, tuple[float, ...] | None] = {
        _CONTRAST_NAMES[name]: value for name, value in contrast.items()}
    unknown.update({_CONTRAST_NAMES[name]: why for name, why in contrast_unknown.items()})
    spectral_vectors, scalars = _spectral(signal, unknown)
    vectors.update(spectral_vectors)
    vectors["texture"] = track.texture_signature
    for name in ("bpm", "key", "energy", "texture"):
        if name in track.unknown_reasons:
            unknown[name] = track.unknown_reasons[name]
    scalars.update({"bpm": track.bpm, "energy": track.energy_mean,
                    "duration_seconds": len(samples) / rate})
    return SongAudioFeatures(
        sha256=digest, extractor_version=EXTRACTOR_VERSION,
        vectors={name: vectors.get(name) for name in VECTOR_SIZES},
        scalars={name: scalars.get(name) for name in SCALARS},
        camelot=track.camelot, unknown=unknown)


# --- distances -----------------------------------------------------------------------

def _stack(songs: Sequence[SongAudioFeatures], name: str
           ) -> tuple[FloatArray, npt.NDArray[np.bool_]]:
    size = VECTOR_SIZES[name]
    values = np.zeros((len(songs), size))
    known = np.zeros(len(songs), dtype=bool)
    for i, song in enumerate(songs):
        vector = song.vectors.get(name)
        if vector is not None and len(vector) == size:
            values[i] = vector
            known[i] = True
    return values, known


def _cosine_matrix(values: FloatArray) -> FloatArray:
    norms = np.linalg.norm(values, axis=1)
    safe = np.where(norms > 1e-12, norms, 1.0)
    unit = values / safe[:, None]
    result: FloatArray = np.clip(unit @ unit.T, -1.0, 1.0)
    return result


def _relative(values: list[float | None]) -> tuple[FloatArray, npt.NDArray[np.bool_]]:
    """Pairwise ``|a - b| / max(a, b)`` of nonnegative scalars (0 when both are 0)."""
    known = np.array([v is not None for v in values])
    array = np.array([0.0 if v is None else max(0.0, v) for v in values])
    biggest = np.maximum(array[:, None], array[None, :])
    gap = np.abs(array[:, None] - array[None, :])
    return np.where(biggest > 0, gap / np.where(biggest > 0, biggest, 1.0), 0.0), known


def _tempo_gap(values: list[float | None]) -> tuple[FloatArray, npt.NDArray[np.bool_]]:
    """Relative BPM distance with half and double time counted as equal."""
    known = np.array([v is not None and v > 0 for v in values])
    array = np.array([v if v is not None and v > 0 else 1.0 for v in values])
    a, b = array[:, None], array[None, :]
    gap = np.minimum.reduce([np.abs(a - b) / np.minimum(a, b),
                             np.abs(2 * a - b) / np.minimum(2 * a, b),
                             np.abs(a - 2 * b) / np.minimum(a, 2 * b)])
    return gap, known


def _both(known: npt.NDArray[np.bool_]) -> npt.NDArray[np.bool_]:
    return known[:, None] & known[None, :]


def block_distance_matrices(songs: Sequence[SongAudioFeatures]
                            ) -> dict[str, tuple[FloatArray, npt.NDArray[np.bool_]]]:
    """Per block of :data:`DISTANCE_WEIGHTS`: the pairwise distances (0 .. 1) and where
    both songs have that block."""
    blocks: dict[str, tuple[FloatArray, npt.NDArray[np.bool_]]] = {}
    texture, known = _stack(songs, "texture")
    blocks["texture"] = (1.0 - np.clip(texture @ texture.T / 4.0, 0.0, 1.0), _both(known))
    for name in _UNIT_BLOCKS:
        values, known = _stack(songs, name)
        blocks[name] = (1.0 - np.clip(_cosine_matrix(values), 0, 1), _both(known))
    means, known_mean = _stack(songs, "mfcc_mean")
    spreads, known_spread = _stack(songs, "mfcc_std")
    # c0 is loudness; a mastering level is not a different song.
    cepstral = ((1.0 - _cosine_matrix(means[:, 1:])) / 2.0
                + (1.0 - np.clip(_cosine_matrix(spreads[:, 1:]), 0, 1))) / 2.0
    blocks["mfcc"] = (cepstral, _both(known_mean & known_spread))
    spectral_parts = [_relative([s.scalars.get(name) for s in songs])
                      for name in ("spectral_centroid_mean", "spectral_rolloff_mean",
                                   "spectral_flatness_mean")]
    spectral_known = np.logical_and.reduce([k for _, k in spectral_parts])
    spectral_gap: FloatArray = np.mean([gap for gap, _ in spectral_parts], axis=0)
    blocks["spectral"] = (spectral_gap, _both(spectral_known))
    onset_gap, onset_known = _relative([s.scalars.get("onset_density") for s in songs])
    bpm_gap, bpm_known = _tempo_gap([s.scalars.get("bpm") for s in songs])
    both_onset = _both(onset_known)
    both_bpm = _both(bpm_known)
    tempo_count = both_onset.astype(float) + both_bpm.astype(float)
    tempo = (np.where(both_onset, np.minimum(1.0, onset_gap / 0.5), 0.0)
             + np.where(both_bpm, np.minimum(1.0, bpm_gap / 0.5), 0.0))
    blocks["tempo"] = (np.where(tempo_count > 0, tempo / np.maximum(tempo_count, 1.0), 0.0),
                       tempo_count > 0)
    return blocks


def distance_matrix(songs: Sequence[SongAudioFeatures], *,
                    weights: Mapping[str, float] | None = None) -> FloatArray:
    """Pairwise sound distance, 0 (same) .. 1; ``nan`` where two songs share no block.

    ``weights`` replaces :data:`DISTANCE_WEIGHTS` (a tuned sound policy's block
    weights); the distance is the weighted mean over the blocks both songs have."""
    use = DISTANCE_WEIGHTS if weights is None else weights
    n = len(songs)
    total = np.zeros((n, n))
    weight = np.zeros((n, n))
    for name, (distances, both) in block_distance_matrices(songs).items():
        block_weight = float(use.get(name, 0.0))
        total += np.where(both, block_weight * distances, 0.0)
        weight += np.where(both, block_weight, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        result: FloatArray = np.where(weight > 0, np.clip(total / weight, 0.0, 1.0), np.nan)
    same = np.array([[a.sha256 == b.sha256 for b in songs] for a in songs])
    return np.where(same, 0.0, result)


def block_distances(a: SongAudioFeatures, b: SongAudioFeatures) -> dict[str, float | None]:
    """The two songs' distance per block (``None``: one of them lacks it)."""
    return {name: float(distances[0, 1]) if both[0, 1] else None
            for name, (distances, both) in block_distance_matrices([a, b]).items()}


def song_distance(a: SongAudioFeatures, b: SongAudioFeatures, *,
                  weights: Mapping[str, float] | None = None) -> float | None:
    """The sound distance of two songs (see :func:`distance_matrix`); ``None`` if unknown."""
    value = float(distance_matrix([a, b], weights=weights)[0, 1])
    return None if math.isnan(value) else value


# --- a video's fingerprint -----------------------------------------------------------

def centroid(songs: Sequence[SongAudioFeatures], *, name: str = "centroid"
             ) -> SongAudioFeatures:
    """The mean of the songs' features, comparable with :func:`distance_matrix`: unit
    blocks are re-normalised; a block or scalar no song has stays unknown."""
    vectors: dict[str, tuple[float, ...] | None] = {}
    for block in VECTOR_SIZES:
        values, known = _stack(songs, block)
        if not known.any():
            vectors[block] = None
            continue
        mean = values[known].mean(axis=0)
        if block == "texture":
            parts = [_unit(mean[i * 48:(i + 1) * 48]) for i in range(4)]
            vectors[block] = (None if any(p is None for p in parts)
                              else tuple(x for p in parts if p is not None for x in p))
        elif block in _UNIT_BLOCKS:
            vectors[block] = _unit(mean)
        else:
            vectors[block] = tuple(mean.tolist())
    scalars: dict[str, float | None] = {}
    for scalar in SCALARS:
        known_values = [v for s in songs if (v := s.scalars.get(scalar)) is not None]
        scalars[scalar] = sum(known_values) / len(known_values) if known_values else None
    digest = hashlib.sha256("|".join(sorted(s.sha256 for s in songs)).encode()).hexdigest()
    return SongAudioFeatures(sha256=f"{name}:{digest}", extractor_version=EXTRACTOR_VERSION,
                             vectors=vectors, scalars=scalars, camelot=None)


def video_sound_fingerprint(songs: Mapping[str, SongAudioFeatures]) -> dict[str, Any]:
    """A video's sound: the mean and spread of its songs' features, plus the song-to-song
    similarity matrix (``1 - distance``, rows and columns in ``songs`` id order)."""
    ids = sorted(songs)
    ordered = [songs[i] for i in ids]
    spread: dict[str, Any] = {}
    for block in VECTOR_SIZES:
        values, known = _stack(ordered, block)
        spread[block] = (None if not known.any()
                         else [round(x, 6) for x in values[known].std(axis=0).tolist()])
    for scalar in SCALARS:
        known_values = [v for s in ordered if (v := s.scalars.get(scalar)) is not None]
        spread[scalar] = (None if not known_values
                          else round(float(np.std(known_values)), 6))
    matrix = distance_matrix(ordered)
    mean = centroid(ordered).to_json()
    return {
        "extractor_version": EXTRACTOR_VERSION,
        "songs": ids,
        "mean": {**mean["vectors"], **mean["scalars"]},
        "spread": spread,
        "similarity": [[None if math.isnan(d) else round(1.0 - float(d), 4) for d in row]
                       for row in matrix],
    }
