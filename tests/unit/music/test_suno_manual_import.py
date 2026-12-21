"""Owner-made Suno songs are imported from the inbox, never fetched from Suno (R6, D10).

In-process: the engine and the FastAPI routes over SQLite with WAV files in ``tmp_path``,
and the pipeline's generate step over fake phase clients. Proves that a plan waits,
without any attempt or guard decision, until every song it still needs is in the inbox
as a usable WAV (with lyrics for a vocal track); that the wait writes the prompt sheet,
answers 409 ``manual_audio_awaited`` unrecorded under the key, and holds the pipeline as
``MANUAL_AUDIO_AWAITED`` after every plan ran; and that an import goes through the guard
as ``music.import`` and records Suno identity, the owner's declared tier and the manual
human contribution. It does not prove Suno's real downloads or the owner's plan.
"""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from music_factory.api.app import create_app
from music_factory.api.events import (
    MANUAL_HUMAN_CONTRIBUTION,
    build_candidate_ready_event,
)
from music_factory.config import default_provider_for, load_music_factory_settings
from music_factory.domain.enums import PlanStatus
from music_factory.generation.engine import GenerationEngine
from music_factory.generation.planner import plan_generation
from music_factory.ingestion.p3_adapter import adapt_track_spec
from music_factory.providers.suno_manual import (
    IMPORT_CAPABILITY,
    MANUAL_MODEL_ID,
    SunoManualAdapter,
    SunoManualSettings,
    load_suno_manual_settings,
)
from music_factory.storage.artifacts import InMemoryArtifactStorage
from music_factory.storage.repositories import list_generation_attempts
from plm_contracts import CommercialUseEligibility, ExecutionPolicy, ProviderMode
from plm_contracts.seams.c3 import TrackSpecPayload
from plm_platform.clock import FixedClock
from plm_platform.config import SERVICE_TOKEN_HEADER, load_settings
from plm_platform.exceptions import load_hold_class_policy
from plm_platform.execution import (
    ExecutionSettings,
    ExternalWriteGuard,
    WriteAuthorization,
)
from plm_platform.pipeline.http import HttpPhaseSteps
from plm_platform.pipeline.phase_client import MANUAL_AUDIO_HOLD_REASON, ExternalWriteRefused
from plm_platform.pipeline.types import StepRequest
from plm_platform.temporal import Phase

from tests.support.music_db import create_music_engine, music_db_session, music_session
from tests.support.seams import lineage_fields, track_spec_fields

NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
TOKEN = "music-seam-token"
HEADERS = {SERVICE_TOKEN_HEADER: TOKEN}
ENV = {
    "DATABASE_URL": "postgresql://plm:x@127.0.0.1:9/plm",
    "POSTGRES_PASSWORD": "x",
    "MINIO_ENDPOINT": "127.0.0.1:9",
    "MINIO_ROOT_USER": "plm",
    "MINIO_ROOT_PASSWORD": "x",
    "MINIO_BUCKET": "plm-media",
    "TEMPORAL_HOST": "127.0.0.1:9",
    "PLM_SERVICE_TOKEN": TOKEN,
}


def _spec(track_spec_id: str = "trk_manual_01") -> dict[str, Any]:
    fields = track_spec_fields(
        track_spec_id=track_spec_id, requested_duration=20,
        duration_range={"min_seconds": 1, "max_seconds": 30}, candidate_target=2,
        lineage=lineage_fields(experiment_id="exp_manual_01"),
        provider_policy={"allowed_providers": ["suno"]},
    )
    return TrackSpecPayload.build(**fields).to_wire()


def _wav(seconds: float = 1.0, tone: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(bytes([tone % 256, 0]) * 2 * int(44100 * seconds))
    return buffer.getvalue()


def _guard() -> ExternalWriteGuard:
    return ExternalWriteGuard(
        ExecutionSettings(policies={IMPORT_CAPABILITY: ExecutionPolicy.LIVE}),
        authorizations=[WriteAuthorization(IMPORT_CAPABILITY, granted_by="owner",
                                           granted_at=NOW)],
    )


def _adapter(inbox: Path, *, tier: str | None = "pro") -> SunoManualAdapter:
    return SunoManualAdapter(SunoManualSettings(
        inbox=inbox, plan_tier=tier, account_ref="suno-account:owner" if tier else None,
        model_version="v4.5",
    ))


def _stems(inbox: Path) -> list[str]:
    """The file stems the prompt sheet asks for, in order."""
    sheet = (inbox / "trk_manual_01.prompts.txt").read_text(encoding="utf-8")
    return [line.removeprefix("Save as: ").removesuffix(".wav")
            for line in sheet.splitlines() if line.startswith("Save as: ")]


def _drop(inbox: Path, stem: str, *, tone: int, lyrics: bool = True) -> None:
    (inbox / f"{stem}.wav").write_bytes(_wav(tone=tone))
    if lyrics:
        (inbox / f"{stem}.lyrics.txt").write_text("la la la\n", encoding="utf-8")


def _execute(inbox: Path, session: Any, *,
             tier: str | None = "pro") -> tuple[Any, Any]:
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                              write_guard=_guard())
    result = engine.execute_plan(session, plan=plan, variants=variants, spec=spec,
                                 provider_adapter=_adapter(inbox, tier=tier))
    return result, plan


# -- waiting -----------------------------------------------------------------------------


def test_an_empty_inbox_writes_the_prompt_sheet_and_attempts_nothing(tmp_path: Path) -> None:
    with music_db_session() as session:
        result, plan = _execute(tmp_path, session)
        assert list_generation_attempts(session, plan.plan_id) == []
    assert result.status is PlanStatus.RUNNING
    assert result.write_decisions == []
    stems = _stems(tmp_path)
    assert len(stems) == 2 and len(set(stems)) == 2
    assert all(stem.startswith("trk_manual_01-") for stem in stems)
    assert sorted(result.awaiting_audio) == sorted(
        [f"{s}.wav is missing" for s in stems]
        + [f"{s}.lyrics.txt is missing (the lyrics as sung)" for s in stems])
    sheet = (tmp_path / "trk_manual_01.prompts.txt").read_text(encoding="utf-8")
    assert "model v4.5" in sheet and "Instrumental: no" in sheet
    assert "Length: about 20 seconds" in sheet


@pytest.mark.parametrize("problem", ["one_missing", "not_wav", "same_audio", "no_lyrics"])
def test_nothing_is_imported_until_every_song_is_usable(tmp_path: Path, problem: str) -> None:
    with music_db_session() as session:
        _execute(tmp_path, session)  # writes the sheet
        first, second = _stems(tmp_path)
        _drop(tmp_path, first, tone=1)
        if problem == "not_wav":
            (tmp_path / f"{second}.wav").write_bytes(b"ID3\x04 an mp3 download")
            (tmp_path / f"{second}.lyrics.txt").write_text("la", encoding="utf-8")
        elif problem == "same_audio":
            _drop(tmp_path, second, tone=1)
        elif problem == "no_lyrics":
            _drop(tmp_path, second, tone=2, lyrics=False)
        result, plan = _execute(tmp_path, session)
        assert list_generation_attempts(session, plan.plan_id) == []
    assert result.write_decisions == []
    expected = {
        "one_missing": f"{second}.wav is missing",
        "not_wav": f"{second}.wav is not a WAV file (download it as WAV)",
        "same_audio": f"{second}.wav is the same audio as {first}.wav",
        "no_lyrics": f"{second}.lyrics.txt is missing (the lyrics as sung)",
    }[problem]
    assert expected in result.awaiting_audio


# -- importing ---------------------------------------------------------------------------


def test_usable_files_import_as_suno_through_the_import_guard(tmp_path: Path) -> None:
    with music_db_session() as session:
        _execute(tmp_path, session)
        for tone, stem in enumerate(_stems(tmp_path), start=1):
            _drop(tmp_path, stem, tone=tone)
        result, plan = _execute(tmp_path, session)
        attempts = list_generation_attempts(session, plan.plan_id)
        events = [build_candidate_ready_event(session, c.candidate_id)
                  for c in result.candidates]
    assert result.status is PlanStatus.COMPLETED and result.awaiting_audio == []
    assert [(d.capability, d.decision.value) for d in result.write_decisions] == \
        [(IMPORT_CAPABILITY, "execute")] * 2
    assert {(a.provider_id, a.model_id) for a in attempts} == {("suno", MANUAL_MODEL_ID)}
    assert {a.provider_job_id for a in attempts} == {
        f"manual:{art.sha256}" for art in result.artifacts}
    assert {a.model_version for a in attempts} == {"v4.5"}
    assert {a.lyrics_text for a in attempts} == {"la la la"}
    for event in events:
        assert event.generation_provenance.human_contribution == MANUAL_HUMAN_CONTRIBUTION
        assert event.rights is not None
        assert event.rights.commercial_use_status is CommercialUseEligibility.ELIGIBLE
        assert event.rights.plan_or_tier == "pro"
        assert event.rights.account_identity_ref == "suno-account:owner"


class _CrashingTerms(SunoManualAdapter):
    """Fails after its attempt is on record, as the 2026-11-01 rights overflow did."""

    def license_terms(self) -> Any:
        raise RuntimeError("rights snapshot did not fit")


def test_an_import_that_crashed_mid_way_is_imported_again(tmp_path: Path) -> None:
    spec = adapt_track_spec(_spec())
    plan, variants = plan_generation(spec, created_at=NOW)
    engine = GenerationEngine(clock=FixedClock(NOW), storage=InMemoryArtifactStorage(),
                              write_guard=_guard())
    settings = _adapter(tmp_path)._settings
    db = create_music_engine(static_pool=True)
    with music_session(db) as session:
        _execute(tmp_path, session)  # writes the sheet
        for tone, stem in enumerate(_stems(tmp_path), start=1):
            _drop(tmp_path, stem, tone=tone)
        # Two crashes in a row: more than the one retry a variant is allowed.
        for _ in range(2):
            with pytest.raises(RuntimeError):
                engine.execute_plan(session, plan=plan, variants=variants, spec=spec,
                                    provider_adapter=_CrashingTerms(settings),
                                    checkpoint=session.commit)
            session.rollback()
        result = engine.execute_plan(session, plan=plan, variants=variants, spec=spec,
                                     provider_adapter=_adapter(tmp_path),
                                     checkpoint=session.commit)
        attempts = list_generation_attempts(session, plan.plan_id)
    assert "provider_job_reconciliation_required" not in result.errors
    assert result.status is PlanStatus.COMPLETED and len(result.candidates) == 2
    # A crash stores nothing: the import reruns under the same ids.
    assert sorted(a.attempt_id for a in attempts) == sorted(
        f"gen_att_{plan.plan_id}_{v.variant_code}_0" for v in variants)


@pytest.mark.parametrize("tier", [None, "free"])
def test_without_a_declared_paid_tier_there_are_no_terms(tmp_path: Path,
                                                         tier: str | None) -> None:
    assert _adapter(tmp_path, tier=tier).license_terms() is None


def test_the_settings_come_from_env_and_the_inbox_selects_manual_suno(tmp_path: Path) -> None:
    settings = load_suno_manual_settings(
        env={"PLM_SUNO_MANUAL_INBOX": str(tmp_path), "PLM_SUNO_PLAN_TIER": "Premier",
             "PLM_SUNO_ACCOUNT_REF": "acct", "PLM_SUNO_MODEL_VERSION": "v5"},
        dotenv_path=tmp_path / "absent.env",
    )
    assert settings == SunoManualSettings(inbox=tmp_path, plan_tier="premier",
                                          account_ref="acct", model_version="v5")
    assert load_suno_manual_settings(env={}, dotenv_path=tmp_path / "absent.env") == \
        SunoManualSettings()
    real = ExecutionSettings(provider_modes={"music": ProviderMode.REAL})
    assert default_provider_for(real, manual_inbox=True) == "suno_manual"
    with pytest.raises(ValueError, match="needs an owner inbox"):
        default_provider_for(real)  # never the removed automated Suno client
    assert default_provider_for(ExecutionSettings(), manual_inbox=True) == "mock"


# -- the HTTP surface --------------------------------------------------------------------


def test_api_waits_unrecorded_then_imports_under_the_same_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from music_factory.storage.artifacts import MinioArtifactStorage

    from tests.support.fake_minio import FakeMinio

    monkeypatch.setenv("PLM_SUNO_MANUAL_INBOX", str(tmp_path))
    monkeypatch.setenv("PLM_SUNO_PLAN_TIER", "pro")
    monkeypatch.setenv("PLM_SUNO_ACCOUNT_REF", "acct")
    platform = load_settings(env=dict(ENV))
    engine = create_music_engine(static_pool=True)
    app = create_app(
        session_factory=lambda: music_session(engine),
        settings=load_music_factory_settings(platform=platform, default_provider="suno_manual"),
        storage=MinioArtifactStorage(platform, client=FakeMinio()),  # type: ignore[arg-type]
        write_guard=_guard(), clock=FixedClock(NOW),
    )
    client = TestClient(app)
    keyed = {**HEADERS, "Idempotency-Key": "exec-manual"}
    plan = client.post("/music/plans", json=_spec(), headers=HEADERS).json()
    url = f"/music/plans/{plan['plan_id']}/execute"

    waiting = client.post(url, json=_spec(), headers=keyed)
    assert waiting.status_code == 409
    detail = waiting.json()["detail"]
    assert detail["code"] == "external_write_awaiting_input"
    assert detail["message"] == "music.import not performed: manual_audio_awaited"
    assert len(detail["awaiting"]) == 4

    for tone, stem in enumerate(_stems(tmp_path), start=1):
        _drop(tmp_path, stem, tone=tone)
    done = client.post(url, json=_spec(), headers=keyed)
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert [w["capability"] for w in done.json()["external_writes"]] == \
        [IMPORT_CAPABILITY] * 2


# -- the pipeline ------------------------------------------------------------------------


class _FakeP3:
    def get(self, path: str, *, idempotency_key: str, params: Any = None) -> Any:
        return {"track_specs": [{"track_spec_id": "trk_a"}, {"track_spec_id": "trk_b"}]}


@dataclass
class _WaitingP4:
    executed: list[str] = field(default_factory=list)

    def post(self, path: str, *, idempotency_key: str, body: Any = None, **_: Any) -> Any:
        if path == "/music/plans":
            return {"plan_id": f"plan_{body['track_spec_id']}"}
        self.executed.append(path)
        raise ExternalWriteRefused(Phase.MUSIC, path, 409, "external_write_awaiting_input",
                                   "music.import not performed: manual_audio_awaited")


def test_pipeline_runs_every_plan_then_holds_for_the_owners_files() -> None:
    p4 = _WaitingP4()
    steps = HttpPhaseSteps({Phase.EXPERIMENTS: _FakeP3(), Phase.MUSIC: p4})  # type: ignore[dict-item]
    request = StepRequest(workflow_id="pipeline.d", directive_id="d", brand_id="b",
                          step="generate", idempotency_key="pipeline.d:generate",
                          requested_at=NOW, inputs={"policy_check": {"package_ids": ["pkg"]}})
    with pytest.raises(ExternalWriteRefused) as raised:
        steps._generate(request)
    assert p4.executed == ["/music/plans/plan_trk_a/execute", "/music/plans/plan_trk_b/execute"]
    assert raised.value.hold_reason_code == MANUAL_AUDIO_HOLD_REASON
    classified = load_hold_class_policy().classify(MANUAL_AUDIO_HOLD_REASON)
    assert classified.mapped and classified.rule.hold_class.value == "REVIEWABLE_QUARANTINE"


def test_styles_text_is_short_and_opens_with_the_genre() -> None:
    """Owner 2026-12-14, after reading Suno's guides: the genre first, then how the song
    sounds; what it looks like or how it unfolds, and mixing words, are left out. Outside
    review 2026-12-18 (Suno v6): genre, mood, BPM, key, instruments (drums, bass, colour,
    the soft lead last), groove, production and texture, "instrumental" last; no purpose
    words, no melody or energy described as restraint, no "no vocals"."""
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import suno_styles

    prompt = (
        "LOFI track. mood: calm, nostalgic, reflective. for study_focus. 75 BPM. "
        "instrumental, no vocals. harmonic key: F_major. production approach: tape_saturated. "
        "instrument palette: dusty_rhodes, vinyl_crackle, sidechain_kick. hook character: "
        "instrumental_riff. section structure: loop_progression. energy: low. foreground "
        "lead: dusty_rhodes. groove: restrained pulse with brief fills. melodic character: "
        "answering melody in a contrasting register. harmonic motion: open intervals and "
        "delayed resolutions. arrangement progression: gradual thinning toward the ending. "
        "Within the declared groove, leave space around the melody."
    )
    styles = suno_styles(GenerationRequest(
        track_spec_id="trk", experiment_id="exp", prompt=prompt, vocal_mode="instrumental"))

    assert styles == (
        "lofi, calm, nostalgic, reflective, 75 BPM, F major, sidechain kick, vinyl crackle, "
        "soft dusty rhodes, restrained pulse with brief fills, tape saturated production, "
        "space between phrases, short phrases with rests and light accents, instrumental")
    for left_out in ("hook", "structure", "harmony", "arrangement", "no vocals", "for ",
                     "energy", "answering melody"):
        assert left_out not in styles


@pytest.mark.parametrize(("subgenre", "tag"), [
    ("future_garage_focus", "deep future garage"),
    ("minimal_pulse", "minimal dub electronica"),
    ("restrained_retro_future", "downtempo analog electronica"),
    ("organic_electronic", "organic downtempo electronica"),
    ("new_style", "new style electronica"),
])
def test_a_focus_sub_style_opens_with_its_own_genre_and_drumless_songs_exclude_drums(
        subgenre: str, tag: str) -> None:
    """Outside review 2026-12-18: an authentic genre opens the text, never "focus
    music"; a song without drums says so in Exclude, never "no drums" in Styles."""
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import suno_exclude, suno_styles

    sub = subgenre.removesuffix("_focus").replace("_", " ")
    prompt = (f"mood: focused. texture: faint rain air. foreground lead: felt_piano. "
              f"instrument palette: warm_sub_bass, airy_synth_pad. groove: no drums, "
              f"free-time interlude. harmonic key: F_minor. 88 BPM. {sub} focus electronic. "
              f"for study_focus, focus. instrumental, no vocals. mix balance: background "
              f"listening, nothing that grabs attention.")
    request = GenerationRequest(track_spec_id="trk", experiment_id="exp", prompt=prompt,
                                vocal_mode="instrumental",
                                negative_prompt="catchy hook, punchy kick, sudden loud accents")
    styles = suno_styles(request)
    assert styles == (f"{tag}, focused, 88 BPM, F minor, warm sub bass, airy synth pad, "
                      "soft felt piano, free-time, faint rain air, instrumental")
    assert suno_exclude(request) == "vocals, singing, choir, drums, percussion, catchy hook"


def test_suno_lyrics_builds_tailored_bracket_structure_for_instrumentals() -> None:
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import suno_lyrics

    with_drums = GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="mood: focused. instrument palette: soft_garage_drums, warm_sub_bass, "
               "airy_synth_pad, celesta. groove: soft shuffled pulse. 90 BPM.")
    lyrics = suno_lyrics(with_drums)
    assert lyrics is not None
    lines = lyrics.splitlines()
    assert len(lines) == 6
    assert all(ln.startswith("[") and ln.endswith("]") for ln in lines)
    assert "[Bridge:" in lyrics and "soft garage drums" in lyrics

    drumless = GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="mood: calm. instrument palette: warm_sub_bass, felt_piano, soft_pad. "
               "groove: no drums, free-time interlude. 82 BPM.")
    dl_lyrics = suno_lyrics(drumless)
    assert dl_lyrics is not None
    assert "drum" not in dl_lyrics.lower() and "free-time" in dl_lyrics.lower()

    vocal = GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="vocal",
        prompt="mood: calm. 88 BPM.")
    assert suno_lyrics(vocal) is None


def test_suno_sheet_header_includes_sliders_and_lyrics_block(tmp_path: Path) -> None:
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import SunoManualAdapter, SunoManualSettings

    adapter = SunoManualAdapter(SunoManualSettings(inbox=tmp_path, model_version="v6"))
    req = GenerationRequest(
        track_spec_id="trk_l", experiment_id="exp", variant_code="v1",
        vocal_mode="instrumental", duration_seconds=180,
        prompt="mood: calm. instrument palette: warm_sub_bass, soft_pad. 86 BPM.")
    adapter.awaiting_audio([req])
    sheet = (tmp_path / "trk_l.prompts.txt").read_text(encoding="utf-8")
    assert "Weirdness 30%, Style Influence 60%, Variety OFF" in sheet
    assert "Turn Instrumental OFF" in sheet
    assert "Lyrics (bracket-only structure; paste into Lyrics):" in sheet
    assert "[Intro:" in sheet and "[Bridge:" in sheet and "[Outro:" in sheet


def test_a_value_that_already_names_its_kind_is_not_doubled() -> None:
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import suno_styles

    styles = suno_styles(GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="instrument palette: airy_synth_lead, glass_pad. foreground lead: "
               "airy_synth_lead. hook character: atmospheric_hook. energy: low"))
    assert styles == "glass pad, soft airy synth lead, instrumental"
    bare = suno_styles(GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="foreground lead: lead. hook character: hook"))
    assert bare == "soft lead, instrumental"


def test_the_mix_balance_is_left_out() -> None:
    """Outside review 2026-12-18: "background listening" and "nothing that grabs
    attention" made featureless pads; the groove words carry the restraint instead."""
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import suno_styles

    styles = suno_styles(GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="energy: low. mix balance: soft muted kick, warm round bass low in the mix, "
               "dynamic master with headroom, nothing that grabs attention."))
    assert styles == "instrumental"


def test_the_exclude_text_is_short_and_never_fights_the_styles() -> None:
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import EXCLUDE_MAX, suno_exclude

    negative = ("low quality, distorted audio, noise, harsh frequencies, sudden cutoffs, "
                "out of tune, catchy hook, prominent lead melody, punchy kick, booming or "
                "distorted bass, sudden loud accents, clipping, brickwall limiting, loud "
                "over-compressed master, vocals, singing, choir, rap, lyrics, voice")
    exclude = suno_exclude(GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="energy: low", negative_prompt=negative))
    assert exclude == "vocals, singing, choir, catchy hook, prominent lead melody, punchy kick"
    assert len(exclude.split(", ")) <= EXCLUDE_MAX
    assert suno_exclude(GenerationRequest(
        track_spec_id="trk", experiment_id="exp", vocal_mode="instrumental",
        prompt="energy: low", negative_prompt="low quality")) == "vocals, singing, choir"


def test_a_run_picks_suno_or_flow_music_per_plan_on_a_manual_deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dashboard's Start choice: ``provider`` on execute writes the prompt sheet for
    that tool into its own inbox, whatever the service default; anything but a manual
    import provider is refused, and a non-manual deployment cannot be switched."""
    from music_factory.storage.artifacts import MinioArtifactStorage

    from tests.support.fake_minio import FakeMinio

    suno, flow = tmp_path / "suno", tmp_path / "flow"
    suno.mkdir()
    flow.mkdir()
    monkeypatch.setenv("PLM_SUNO_MANUAL_INBOX", str(suno))
    monkeypatch.setenv("PLM_SUNO_PLAN_TIER", "pro")
    monkeypatch.setenv("PLM_SUNO_ACCOUNT_REF", "acct")
    monkeypatch.setenv("PLM_FLOW_MUSIC_MANUAL_INBOX", str(flow))
    monkeypatch.setenv("PLM_FLOW_MUSIC_PLAN_TIER", "google_ai_pro")
    monkeypatch.setenv("PLM_FLOW_MUSIC_ACCOUNT_REF", "acct")
    platform = load_settings(env=dict(ENV))

    def client_for(default: str) -> TestClient:
        engine = create_music_engine(static_pool=True)
        return TestClient(create_app(
            session_factory=lambda: music_session(engine),
            settings=load_music_factory_settings(platform=platform, default_provider=default),
            storage=MinioArtifactStorage(platform, client=FakeMinio()),  # type: ignore[arg-type]
            write_guard=_guard(), clock=FixedClock(NOW)))

    client = client_for("flow_music_manual")
    plan = client.post("/music/plans", json=_spec(), headers=HEADERS).json()
    url = f"/music/plans/{plan['plan_id']}/execute"
    waiting = client.post(url, json=_spec(), params={"provider": "suno_manual"},
                          headers={**HEADERS, "Idempotency-Key": "exec-suno"})
    assert waiting.status_code == 409
    assert waiting.json()["detail"]["reason"] == "manual_audio_awaited"
    (sheet,) = suno.glob("*.prompts.txt")
    assert "suno.com" in sheet.read_text(encoding="utf-8")
    assert list(flow.glob("*.prompts.txt")) == []

    refused = client.post(url, json=_spec(), params={"provider": "suno"},
                          headers={**HEADERS, "Idempotency-Key": "exec-auto"})
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "provider_not_selectable"

    mock = client_for("mock")
    plan = mock.post("/music/plans", json=_spec(), headers=HEADERS).json()
    locked = mock.post(f"/music/plans/{plan['plan_id']}/execute", json=_spec(),
                       params={"provider": "flow_music_manual"},
                       headers={**HEADERS, "Idempotency-Key": "exec-mock"})
    assert locked.status_code == 409
    assert locked.json()["detail"]["code"] == "provider_override_not_allowed"
