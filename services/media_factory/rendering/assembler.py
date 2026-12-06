"""Media package assembly (P6 §5, §8, §28, Rulings R7, R9, ADR-0028, R4).

From P5's per-track C5 manifests to a C6 media package, in this order, each step
refusing with a reason code rather than guessing:

1. clearance and lineage (R7, R8): every track cleared, one lineage;
2. the source audio of every track, fetched by ``artifact_uri`` and verified against
   ``artifact_sha256`` (a mismatch fails closed);
3. sequencing features measured from those bytes (:mod:`..audio.features`);
4. selection and order by beam search, landing inside the declared playlist range
   (:mod:`..playlist.sequencer`);
5. chapters compiled from the final timeline and validated against YouTube's rules;
6. the render: audio master, still video master, both stored, then post-render
   QA via ffprobe and a loudness meter (:mod:`.renderer`);
7. thumbnails A/B/C drawn and stored (:mod:`..artwork.generator`);
8. the package, ``ready_for_publish`` only when the render passed QA, else ``failed``
   with the QA reason codes in its render report.

Every URI and checksum in the package is what the artifact store returned for bytes P6
produced and stored.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from plm_contracts.seams.c3 import DurationRangeSeconds
from plm_contracts.seams.c5 import ReleaseManifestPayload
from plm_platform.clock import Clock

from ..artifacts import ArtifactStore
from ..artwork.generator import generate_thumbnails
from ..audio.features import (
    DEFAULT_FEATURE_POLICY,
    FeatureExtractionPolicy,
    TrackFeatures,
    measure_features,
)
from ..audio.song_features import decode_pcm, measure_song_features
from ..domain.enums import PackageStatus, TransitionType
from ..domain.models import (
    MediaPackage,
    PlaylistSession,
    PlaylistTrack,
    RenderJob,
    ThumbnailVariant,
    VisualAsset,
    VisualSession,
)
from ..metadata.chapters import require_valid_chapters
from ..metadata.compiler import compile_metadata_and_chapters
from ..metadata.packaging import title_skeleton
from ..playlist.assembler import assemble_playlist, check_clearance
from ..playlist.catalog import (
    CatalogAlbum,
    check_catalog_texture,
    check_compilation_sources,
)
from ..playlist.diversity import check_album_texture
from ..playlist.sequencer import DEFAULT_SEQUENCING_POLICY, SequencingPolicy
from ..playlist.sound_variance import (
    DEFAULT_SONG_CONTRAST_POLICY,
    PastVideo,
    SongContrastPolicy,
    check_sound_variance,
    nearest_past_songs,
)
from ..playlist.variation import (
    DEFAULT_VARIATION_POLICY,
    VariationPolicy,
    check_upload_variation,
    published_title,
    variation_fingerprint,
)
from ..visuals.planner import BrandProfile, plan_visual_session
from .profiles import RenderProfile, render_profile
from .renderer import MediaRenderer, RenderExecutionResult
from .toolchain import MediaToolchain

__all__ = ["PACKAGING_VERSION", "PLACEHOLDER_THUMBNAIL", "AssemblyPipelineResult",
           "PackageAlreadyAssembled", "assemble_media_package"]

PLACEHOLDER_THUMBNAIL = "placeholder"
"""The one thumbnail of a package waiting for the owner's art: its video background."""

PACKAGING_VERSION = "pack-v7"
"""How a package is presented: thumbnails, video background and mastering. Part of the
package version (with the sequencing version), so a presentation change gives the same
release a new package id and re-renders it instead of replaying the stored one.
v2 (2026-11-04): thumbnails show the scene line, the scene fills the video, -2 dBTP.
v3 (2026-11-04): the AAC encode drops ``+bitexact`` (2 dB true-peak overshoot), -2.5 dBTP.
v5 (2026-11-04): QA true-peak ceiling back to 0 dBTP (v4's re-encode trim reverted).
v6 (2026-11-17): AAC at 384k, not 192k (a 1 ms drum hit encoded to +1.3 dBTP at 192k).
v7 (2026-11-17): titles lead with function, genre and length; no scene line (owner)."""


class PackageAlreadyAssembled(Exception):
    """The package this request resolves to exists already; nothing was rendered."""

    def __init__(self, package: MediaPackage) -> None:
        self.package = package
        super().__init__(package.media_package_id)


@dataclass(frozen=True)
class AssemblyPipelineResult:
    """Complete product of the media factory assembly pipeline."""

    media_package: MediaPackage
    playlist_session: PlaylistSession
    playlist_tracks: list[PlaylistTrack]
    visual_session: VisualSession
    visual_assets: list[VisualAsset]
    thumbnail_variants: list[ThumbnailVariant]
    render_job: RenderJob
    render_result: RenderExecutionResult


class _FetchOnRead(Mapping[str, bytes]):
    """Recording bytes by candidate id, fetched and verified on every read, never kept."""

    def __init__(self, store: ArtifactStore,
                 manifests: Mapping[str, ReleaseManifestPayload]) -> None:
        self._store = store
        self._manifests = dict(manifests)

    def __getitem__(self, candidate_id: str) -> bytes:
        manifest = self._manifests[candidate_id]
        return self._store.fetch_verified(manifest.artifact_uri, manifest.artifact_sha256)

    def __iter__(self) -> Iterator[str]:
        return iter(self._manifests)

    def __len__(self) -> int:
        return len(self._manifests)


def assemble_media_package(
    *,
    track_manifests: Sequence[ReleaseManifestPayload],
    brand_profile: BrandProfile,
    duration_range: DurationRangeSeconds,
    visual_profile: str,
    playlist_concept: str,
    store: ArtifactStore,
    toolchain: MediaToolchain,
    render_profile_name: str | RenderProfile = "yt_longform_1080p_v1",
    sequencing_policy: SequencingPolicy = DEFAULT_SEQUENCING_POLICY,
    song_contrast_policy: SongContrastPolicy = DEFAULT_SONG_CONTRAST_POLICY,
    feature_policy: FeatureExtractionPolicy = DEFAULT_FEATURE_POLICY,
    transition_type: TransitionType = TransitionType.SHORT_CROSSFADE,
    transition_duration_seconds: float = 2.0,
    existing: Callable[[str], MediaPackage | None] | None = None,
    catalog_albums: Sequence[CatalogAlbum] | None = None,
    catalog_loader: Callable[[], Sequence[CatalogAlbum]] | None = None,
    song_history_loader: Callable[[], Sequence[PastVideo] | None] | None = None,
    variation_loader: Callable[[], Sequence[CatalogAlbum]] | None = None,
    track_name_loader: Callable[[], Mapping[str, str]] | None = None,
    variation_policy: VariationPolicy = DEFAULT_VARIATION_POLICY,
    before_render: Callable[[str, str, str], str] | None = None,
    render_attempt: int = 1,
    session_compilation: bool = False,
    subgenre: str | None = None,
    drawn_thumbnails: bool = True,
    clock: Clock,
) -> AssemblyPipelineResult:
    """Assemble, render and package P5's cleared tracks (R7, R9, ADR-0028, R4).

    ``duration_range`` (P3's declared playlist range), ``visual_profile`` and
    ``playlist_concept`` come from P3's playlist, visual and title specs; they have no
    defaults here. ``existing`` looks
    a package id up: when the request resolves to a package already assembled,
    :class:`PackageAlreadyAssembled` is raised before anything is rendered.
    ``session_compilation`` re-assembles released tracks of several experiments into one
    long session video under its own lineage (ADR-0044 revision). ``subgenre`` (P3's
    sub-style) names the genre the titles carry. Without ``drawn_thumbnails`` (the
    owner's art inbox: the owner's images replace P6's at import) nothing is drawn: the
    stored video background is the package's one placeholder thumbnail, as C6 needs one.
    ``song_history_loader`` gives the songs of the brand's last uploaded videos for the
    song-level sound warning (``None`` from it: the history could not be read).
    ``variation_loader`` gives the upload variation check its history (the service:
    channel memory, the brand's uploads and runs in flight); without it the catalog's
    packages are compared, as before. ``track_name_loader`` gives the song names the
    brand's videos already show (name -> song id), which no other song gets.
    ``sequencing_policy`` and ``song_contrast_policy`` carry a tuned sound policy's
    thresholds when one is loaded (:mod:`..playlist.sound_policy`).
    """
    profile = (render_profile_name if isinstance(render_profile_name, RenderProfile)
               else render_profile(render_profile_name))
    brand_id = brand_profile.brand_id
    planned_at = clock.now()

    # 1-2. Clearance first, so nothing uncleared is even fetched; then verified bytes.
    check_clearance(track_manifests, session_compilation=session_compilation)
    # 3-4. Measured features (one recording in memory at a time), then selection and
    # order. Holding every offered recording at once made memory grow with the supply
    # (R5: about 60 cleared tracks for one long playlist, and the render OOM-killed).
    # One decode per recording for both the sequencing and the per-song features.
    features: dict[str, TrackFeatures] = {}
    for manifest in track_manifests:
        audio = store.fetch_verified(manifest.artifact_uri, manifest.artifact_sha256)
        pcm = decode_pcm(audio)
        track = measure_features(manifest.candidate_id, audio, feature_policy, pcm=pcm)
        sound = None if pcm is None else measure_song_features(
            audio, pcm=pcm, sha256=manifest.artifact_sha256,
            track=track if feature_policy == DEFAULT_FEATURE_POLICY else None)
        features[manifest.candidate_id] = replace(track, sound=sound)
        del audio, pcm
    playlist_res = assemble_playlist(
        manifests=track_manifests,
        features=features,
        brand_id=brand_id,
        duration_range=duration_range,
        transition_type=transition_type,
        transition_duration_seconds=transition_duration_seconds,
        policy=sequencing_policy,
        session_compilation=session_compilation,
        taken_names=track_name_loader() if track_name_loader is not None else None,
        now=planned_at,
    )
    playlist_session = playlist_res.session
    tracks = playlist_res.tracks
    lineage = playlist_res.lineage
    rel_id = playlist_session.release_manifest_id
    package_version = f"{sequencing_policy.version}+{PACKAGING_VERSION}"
    package_id = MediaPackage.derive_id(rel_id, brand_id, package_version, profile.name)
    if existing is not None:
        found = existing(package_id)
        if found is not None:
            raise PackageAlreadyAssembled(found)

    # 5. Chapters from the final timeline, validated before any render cost is spent.
    meta_res = compile_metadata_and_chapters(
        tracks=tracks,
        brand_name=brand_profile.brand_name,
        playlist_concept=playlist_concept,
        # Every recording in this pipeline is AI-generated, so the disclosure is always
        # on (ADR-0044), whatever a P5 manifest declares.
        ai_disclosure_required=True,
    )
    require_valid_chapters(meta_res.chapter_objects, playlist_res.total_duration_seconds)

    # Every known format/timeline error has precedence. Then refuse a likely
    # near-copy album before spending render resources or writing artifacts.
    selected_ids = [track.song_id for track in tracks]
    texture_report = check_album_texture(selected_ids, features)
    checksums = {item.candidate_id: item.artifact_sha256 for item in track_manifests}
    if catalog_loader is not None and catalog_albums is not None:
        raise ValueError("provide either a catalog loader or catalog albums, not both")
    # Lazy lookup is essential: a replay of an already assembled package must
    # succeed even when unrelated historical albums need remediation.
    recorded = catalog_loader() if catalog_loader is not None else catalog_albums
    if session_compilation:
        catalog_report = check_compilation_sources(
            selected_ids, features, checksums,
            history=recorded if recorded is not None else ())
    else:
        catalog_report = check_catalog_texture(
            selected_ids, features, checksums,
            current_release_manifest_id=rel_id,
            history=recorded if recorded is not None else (),
        )
    # The assembly service supplies historical evidence; direct in-process calls
    # without a catalogue are explicitly marked as unverified.
    texture_report["evidence"] = catalog_report.pop("evidence")
    texture_report["catalog"] = {
        **catalog_report,
        "coverage": "complete" if recorded is not None else "not_configured",
    }
    # Owner 2026-11-09: no shared recording is not enough; a video must not sound like
    # the last ones either. A warning for the owner's review, never a block.
    texture_report["sound_variance"] = {
        **check_sound_variance(evidence.get("track_signatures")
                               if isinstance(evidence := texture_report["evidence"], dict)
                               else None,
                               current_release_manifest_id=rel_id,
                               history=recorded if recorded is not None else ()),
        "coverage": "complete" if recorded is not None else "not_configured",
    }
    # Variety plan 1.4: each song (and the album) against the last uploaded videos' songs
    # on the full features; a warning for the owner's review, never a block. A session
    # compilation reuses released songs on purpose.
    if session_compilation:
        texture_report["song_contrast"] = {"mode": "session_compilation"}
    else:
        past_songs = song_history_loader() if song_history_loader is not None else None
        texture_report["song_contrast"] = {
            **nearest_past_songs(
                {cid: sound for cid in selected_ids
                 if (sound := features[cid].sound) is not None},
                past_songs or (), current_release_manifest_id=rel_id,
                policy=song_contrast_policy),
            "coverage": ("not_configured" if song_history_loader is None
                         else "unavailable" if past_songs is None else "complete"),
        }
    # Packaging must not feel like the brand's last uploads (growth spec, rank 1): no
    # title may be a template fill of a recent one (the chapters above are the same),
    # nor repeat the format of a recent published title (variety plan 2026-11-28 §1.4).
    # A re-render of this release keeps its own titles.
    # The same packages the check compares: the last ``window`` that recorded titles.
    history = (variation_loader() if variation_loader is not None
               else recorded if recorded is not None else None)
    compared = [album for album in (history or ())
                if isinstance(album.variation, dict)
                and album.release_manifest_id != rel_id][:variation_policy.window]
    recent_titles = [title for album in compared
                     for title in [*((album.variation or {}).get("titles") or ()),
                                   published_title(album.variation or {})]
                     if isinstance(title, str)]
    recent_skeletons = {title_skeleton(shown) for album in
                        compared[:variation_policy.title_skeleton_window]
                        if (shown := published_title(album.variation or {}))}
    meta_res = compile_metadata_and_chapters(
        tracks=tracks, brand_name=brand_profile.brand_name, playlist_concept=playlist_concept,
        ai_disclosure_required=True, visual_world=visual_profile, subgenre=subgenre,
        seed=package_id, recent_titles=recent_titles, recent_skeletons=recent_skeletons)
    # The concept compared with recent packages is the first title (the scene alone
    # repeats whenever a world comes back).
    variation = variation_fingerprint(
        concept=str(meta_res.metadata_candidates[0]["title"]), visual_world=visual_profile,
        experiment_id=lineage.experiment_id,
        titles=[str(c["title"]) for c in meta_res.metadata_candidates],
        policy=variation_policy)
    variation["hooks"] = list(meta_res.hooks)
    variation["playlist_concept"] = playlist_concept  # P3's concept (plan §1.5)
    variation_report = {
        **variation,
        **check_upload_variation(variation, current_release_manifest_id=rel_id,
                                 history=history or (), policy=variation_policy),
        "coverage": "complete" if history is not None else "not_configured",
    }

    # 6. Visual plan and render.
    visual_res = plan_visual_session(
        playlist_session_id_str=playlist_session.id,
        brand_profile=brand_profile,
        visual_profile=visual_profile,
        render_profile=profile,
        total_duration_seconds=playlist_res.total_duration_seconds,
        now=planned_at,
    )
    visual_session = visual_res.visual_session
    # P6's own thumbnails show the scene, so it is part of the render's input identity.
    headline = meta_res.hooks[0]
    presentation = f"{playlist_concept}|{headline}"
    by_candidate = {m.candidate_id: m for m in track_manifests}
    renderer = MediaRenderer(toolchain=toolchain, store=store, profile=profile)
    claim_namespace: str | None = None
    if before_render is not None:
        # Commit the durable job and its single-worker claim before FFmpeg or
        # any output-blob write. This fingerprint is the renderer's exact
        # metadata identity, using hashes of sources verified during feature
        # extraction, without loading all selected audio a second time.
        claim_namespace = before_render(
            package_id, profile.name,
            renderer.input_manifest_hash(
                playlist_session, visual_session, playlist_concept=presentation,
            ),
        )
    render_res = renderer.render(
        media_package_id_str=package_id,
        playlist=playlist_session,
        visual_session=visual_session,
        brand=brand_profile,
        # Only the recordings the sequence selected, fetched (and verified) again on each
        # read, so the render holds one recording at a time.
        sources=_FetchOnRead(store, {t.song_id: by_candidate[t.song_id] for t in tracks}),
        required_window_seconds=playlist_res.sequence.window,
        claim_namespace=claim_namespace,
        attempt=render_attempt,
        playlist_concept=presentation,
        clock=clock,
    )
    visual_session.assets = list(render_res.visual_assets)
    visual_session.status = "rendered" if render_res.passed else "failed"
    packaged_at = clock.now()

    # 7. Thumbnails.
    if drawn_thumbnails:
        thumbnail_variants = generate_thumbnails(
            media_package_id_str=package_id,
            brand_profile=brand_profile,
            playlist_concept=playlist_concept,
            store=store,
            claim_namespace=claim_namespace,
            visual_world=visual_profile,
            headline=headline,
            now=packaged_at,
        )
    else:
        background = render_res.visual_assets[0]
        thumbnail_variants = [ThumbnailVariant.create(
            media_package_id_str=package_id, variant_key=PLACEHOLDER_THUMBNAIL,
            source_assets=[f"visual_asset:{background.id}"], uri=background.uri,
            checksum=background.checksum, text_payload=headline,
            width=background.width, height=background.height,
            layout_version="video_background", now=packaged_at,
        )]

    # 8. Short-form source descriptors (clip extraction itself is not rendered yet).
    short_source_assets = [
        {
            "clip_id": f"short_{t.song_id}_01",
            "source_track_id": t.song_id,
            "start_seconds": t.start_offset_seconds,
            "duration_seconds": min(30.0, t.end_offset_seconds - t.start_offset_seconds),
            "aspect_ratio": "9:16",
            "resolution": "1080x1920",
            "recommended_hook": f"Best moment of {t.title}",
        }
        for t in tracks[:3]
    ]
    thumbnails_c6 = [
        {"id": tv.variant_key, "uri": tv.uri, "checksum": tv.checksum,
         "width": tv.width, "height": tv.height}
        for tv in thumbnail_variants
    ]
    render_report = {
        **render_res.render_report,
        "sequencing": playlist_res.sequence.report,
        "album_texture": texture_report,
        "variation": variation_report,
        "chapters": {"rules": "yt-chapters-v1", "count": len(meta_res.chapters)},
    }
    media_package = MediaPackage.create(
        release_manifest_id=rel_id,
        experiment_id=lineage.experiment_id,
        content_arm_id=lineage.content_arm_id,
        brand_id=brand_id,
        playlist_session_id=playlist_session.id,
        visual_session_id=visual_session.id,
        video_master_uri=render_res.video_master_uri,
        video_checksum=render_res.video_checksum,
        video_duration_seconds=render_res.duration_seconds,
        render_profile=profile.name,
        audio_master_uri=render_res.audio_master_uri,
        audio_checksum=render_res.audio_checksum,
        thumbnails=thumbnails_c6,
        tracklist=meta_res.tracklist,
        chapters=meta_res.chapters,
        metadata_candidates=meta_res.metadata_candidates,
        short_source_assets=short_source_assets,
        render_report=render_report,
        lineage=lineage,
        package_version=package_version,
        status=PackageStatus.READY_FOR_PUBLISH if render_res.passed else PackageStatus.FAILED,
        now=packaged_at,
    )
    if media_package.media_package_id != package_id:
        raise RuntimeError("the package id derivation diverged from the rendered id")

    return AssemblyPipelineResult(
        media_package=media_package,
        playlist_session=playlist_session,
        playlist_tracks=tracks,
        visual_session=visual_session,
        visual_assets=list(render_res.visual_assets),
        thumbnail_variants=thumbnail_variants,
        render_job=render_res.render_job,
        render_result=render_res,
    )
