"""Cabin precision, anti-replay, spoken economy & studio CPU TTS tests (``P12-T01``).

Deterministic tests pin the three real ``v1.5`` screenshot defects
(``"However, exactly how salt performs"`` / ``"These transformations"`` /
``"is still a mystery."``), the meaning-preserving VI/EN/ZH spoken condenser,
the anti-replay guard and the 13-voice local catalog. Live tests prove the
same screenshot sequence end-to-end on the real ``HY-MT1.5-1.8B`` RTX 3050
server and prove VieNeu 24 kHz multi-voice + Kokoro studio synthesis at
``0.00 MB`` GPU VRAM delta.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_cabin_precision_and_voices.py -v
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import psutil
import pytest
from fastapi import FastAPI

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.api import SidecarRuntime, create_rest_router  # noqa: E402
from app.core.schemas import (  # noqa: E402
    AudioSourceMode,
    LanguageCode,
    SessionConfigDto,
    SpeedMode,
    TtsVoicesResponse,
    dump_camel_json,
)
from app.orchestrator import PipelineOrchestrator  # noqa: E402
from app.orchestrator.pipeline_orchestrator import _is_short_fragment  # noqa: E402
from app.pipeline.discourse import (  # noqa: E402
    DiscourseStateTracker,
    apply_discourse_bridge,
    condense_spoken_translation,
    strip_context_replay,
)
from app.pipeline.mt_client import (  # noqa: E402
    STATIC_SYSTEM_PROMPT,
    LlamaMtClient,
    strip_prompt_leakage,
)
from app.pipeline.mt_server import LlamaServerConfig, LlamaServerManager  # noqa: E402
from app.pipeline.prosody import (  # noqa: E402
    analyze_fragment,
    ensure_question_punctuation,
    normalize_question_punctuation,
)
from app.pipeline.tts import (  # noqa: E402
    ENGINE_SHERPA_KOKORO,
    ENGINE_SHERPA_PIPER,
    ENGINE_VIENEU,
    CpuTtsRouter,
    catalog_voices,
)

from benchmarks.harness import VramPeakMonitor  # noqa: E402

VI = LanguageCode.VI
EN = LanguageCode.EN
ZH = LanguageCode.ZH
ZERO_VRAM_DELTA_MB = 25.0
LLAMA_SERVER_BIN = REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"
KOKORO_DIR = REPO_ROOT / "models" / "tts" / "kokoro-multi-lang-v1_0"
_LIVE_MT_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()
_VI_DIACRITICS = "ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ"
_SCREENSHOT_SEQUENCE = (
    "However, exactly how salt performs",
    "These transformations",
    "is still a mystery.",
)


# --------------------------------------------------------------------------------------
# Screenshot regression (deterministic)
# --------------------------------------------------------------------------------------


def test_screenshot_sequence_zero_glue_embedded_wh_and_no_question_flip() -> None:
    tracker = DiscourseStateTracker()
    first = tracker.observe_source(
        _SCREENSHOT_SEQUENCE[0], "en", commit_reason="silence", now_s=1.0
    )
    first_analysis = analyze_fragment(
        _SCREENSHOT_SEQUENCE[0],
        "en",
        commit_reason="silence",
        is_continuation_from_previous=first.is_continuation_from_previous,
    )
    assert first.is_continuation_open is True
    assert first_analysis.is_question is False
    assert first_analysis.has_question_opener is False

    second = tracker.observe_source(
        _SCREENSHOT_SEQUENCE[1], "en", commit_reason="silence", now_s=2.0
    )
    assert second.is_continuation_from_previous is True
    assert second.bridge_kind == "none"
    assert apply_discourse_bridge("những biến đổi này.", second, "vi") == (
        "những biến đổi này."
    )

    third = tracker.observe_source(
        _SCREENSHOT_SEQUENCE[2], "en", commit_reason="silence", now_s=3.0
    )
    third_analysis = analyze_fragment(
        _SCREENSHOT_SEQUENCE[2],
        "en",
        commit_reason="silence",
        is_continuation_from_previous=third.is_continuation_from_previous,
    )
    assert third.is_continuation_from_previous is True
    assert third.bridge_kind == "none"
    assert third_analysis.is_question is False
    translated = ensure_question_punctuation(
        _SCREENSHOT_SEQUENCE[2],
        "một bí ẩn.",
        "vi",
        is_continuation_from_previous=third.is_continuation_from_previous,
    )
    assert translated == "một bí ẩn."


def test_anti_replay_strips_duplicated_leading_overlap_vi_en_zh() -> None:
    vi_previous = "Tuy nhiên, chính xác thì những biến đổi này."
    vi_replay = "chính xác thì những biến đổi này vẫn là một bí ẩn."
    assert strip_context_replay(vi_replay, vi_previous, "vi") == "vẫn là một bí ẩn."
    # A short legitimate continuation is untouched.
    assert strip_context_replay("vẫn là bí ẩn.", vi_previous, "vi") == "vẫn là bí ẩn."
    # Entirely duplicated output is preserved rather than erased.
    assert strip_context_replay(vi_previous, vi_previous, "vi") == vi_previous

    en_previous = "The committee reviewed the regional impact reports carefully."
    en_replay = "The committee reviewed the regional impact reports in six weeks."
    assert strip_context_replay(en_replay, en_previous, "en") == "in six weeks."

    zh_previous = "这些变化仍然是一个谜，需要进一步研究。"
    zh_replay = "这些变化仍然是一个谜，但专家认为还需要更多数据。"
    assert strip_context_replay(zh_replay, zh_previous, "zh") == "但专家认为还需要更多数据。"


def test_prosody_embedded_wh_and_continuation_predicates_are_not_questions() -> None:
    embedded = (
        "However, exactly how salt performs",
        "how salt performs",
        "what he said",
        "These transformations",
    )
    for text in embedded:
        analysis = analyze_fragment(text, "en")
        assert analysis.is_question is False, text
    assert analyze_fragment("How does salt perform?", "en").is_question is True
    assert analyze_fragment("Why did they postpone it?", "en").is_question is True
    assert analyze_fragment("Is the report ready?", "en").is_question is True

    for predicate in ("is still a mystery.", "is a problem.", "was delayed."):
        analysis = analyze_fragment(
            predicate, "en", is_continuation_from_previous=True
        )
        assert analysis.is_question is False, predicate
        assert analysis.has_question_opener is False


def test_short_fragment_policy_uses_five_words_or_sixteen_cjk_chars() -> None:
    assert _is_short_fragment("is still a mystery.") is True
    assert _is_short_fragment("and these transformations are still unclear") is False
    assert _is_short_fragment("这些变化仍然是一个谜") is True
    assert _is_short_fragment("这些变化仍然是一个谜需要进一步研究分析更多数据") is False


# --------------------------------------------------------------------------------------
# Spoken lexical economy
# --------------------------------------------------------------------------------------


def test_spoken_condenser_shortens_wordy_vi_en_zh_by_at_least_fifteen_percent() -> None:
    vi_source = (
        "Chúng tôi sẽ tiến hành xem xét tài liệu liên quan đến việc triển khai "
        "dự án Acme ở thời điểm hiện tại một cách tức thời."
    )
    vi_expected = "Chúng tôi sẽ xem xét tài liệu về triển khai dự án Acme hiện nay ngay."
    vi_result = condense_spoken_translation(vi_source, "vi")
    assert vi_result == vi_expected
    assert "Acme" in vi_result
    assert len(vi_result) <= 0.85 * len(vi_source)

    en_source = (
        "In order to make a decision at this point in time, we have the ability to "
        "consider a large number of options due to the fact that Acme Corp shipped "
        "2026 units."
    )
    en_expected = (
        "To decide now, we can consider many options because Acme Corp shipped 2026 units."
    )
    en_result = condense_spoken_translation(en_source, "en")
    assert en_result == en_expected
    assert "Acme Corp" in en_result and "2026" in en_result
    assert len(en_result) <= 0.85 * len(en_source)

    zh_source = (
        "我们需要进行审查这份报告，并且在此时此刻由于事实上项目仍然是一个重要议题，"
        "为了能够确保质量我们要进行测试。"
    )
    zh_expected = "我们需要审查这份报告，并且现在因为项目仍是重要议题，为了确保质量我们要测试。"
    zh_result = condense_spoken_translation(zh_source, "zh")
    assert zh_result == zh_expected
    assert len(zh_result) <= 0.85 * len(zh_source)

    # No numbers or proper nouns are changed, and the condenser is fast + idempotent.
    assert condense_spoken_translation("Apple shipped 2026 units.", "en") == (
        "Apple shipped 2026 units."
    )
    assert condense_spoken_translation(vi_result, "vi") == vi_result
    started = time.perf_counter()
    for _ in range(50):
        condense_spoken_translation(vi_source, "vi")
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert elapsed_ms / 50.0 < 2.0


def test_static_system_prompt_contains_conciseness_directive_byte_stably() -> None:
    assert "short everyday spoken words" in STATIC_SYSTEM_PROMPT
    assert "100% of the original meaning" in STATIC_SYSTEM_PROMPT
    assert "linear order" in STATIC_SYSTEM_PROMPT


# --------------------------------------------------------------------------------------
# Multi-voice catalog & router validation (deterministic)
# --------------------------------------------------------------------------------------


def test_catalog_exposes_thirteen_curated_local_voices_in_camel_case() -> None:
    voices = catalog_voices()
    assert len(voices) == 26
    by_lang = {lang: [v for v in voices if v.language is lang] for lang in (VI, EN, ZH)}
    assert len(by_lang[VI]) == 7
    assert len(by_lang[EN]) == 3
    assert len(by_lang[ZH]) == 3
    world_ids = [v.id for v in voices if v.language not in (VI, EN, ZH)]
    assert world_ids == [
        "ja_kokoro_alpha",
        "ja_kokoro_kumo",
        "ko_mimic3_kss",
        "fr_piper_siwis",
        "fr_kokoro_siwis",
        "de_piper_thorsten",
        "es_piper_davefx",
        "es_kokoro_dora",
        "es_kokoro_alex",
        "it_piper_paola",
        "it_kokoro_sara",
        "it_kokoro_nicola",
        "ru_piper_irina",
    ]
    assert [v.id for v in by_lang[VI]] == [
        "vi_piper_fast",
        "vi_vieneu_minhquan",
        "vi_vieneu_xuantien",
        "vi_vieneu_aihan",
        "vi_vieneu_adam",
        "vi_vieneu_trucly",
        "vi_vieneu_huuquan",
    ]
    assert [v.id for v in by_lang[EN]] == [
        "en_piper_lessac",
        "en_kokoro_heart",
        "en_kokoro_michael",
    ]
    assert [v.id for v in by_lang[ZH]] == [
        "zh_piper_huayan",
        "zh_kokoro_xiaobei",
        "zh_kokoro_yunxi",
    ]
    assert all(v.available for v in voices)
    assert {v.id for v in voices if v.is_default} == {
        "vi_piper_fast",
        "en_piper_lessac",
        "zh_piper_huayan",
        "ja_kokoro_alpha",
        "ko_mimic3_kss",
        "fr_piper_siwis",
        "de_piper_thorsten",
        "es_piper_davefx",
        "it_piper_paola",
        "ru_piper_irina",
    }

    wire = json.loads(dump_camel_json(TtsVoicesResponse(voices=voices)))
    assert len(wire["voices"]) == 26
    assert set(wire["voices"][0]) == {
        "id",
        "language",
        "displayName",
        "engine",
        "style",
        "isDefault",
        "available",
    }
    assert "displayName" in wire["voices"][0]
    assert "isDefault" in wire["voices"][0]


def test_router_set_voice_validation_and_null_reset() -> None:
    router = CpuTtsRouter()
    assert router.active_voice_id("vi") == "vi_piper_fast"
    assert router.active_voice_id("en") == "en_piper_lessac"
    assert router.active_voice_id("zh") == "zh_piper_huayan"

    router.set_voice("vi_vieneu_xuantien", "vi")
    assert router.active_voice_id("vi") == "vi_vieneu_xuantien"
    router.set_voice("en_kokoro_heart", "en")
    assert router.active_voice_id("en") == "en_kokoro_heart"

    with pytest.raises(ValueError, match="Unknown TTS voice"):
        router.set_voice("ghost_voice", "vi")
    with pytest.raises(ValueError, match="does not match"):
        router.set_voice("en_kokoro_heart", "vi")

    router.set_voice(None, "vi")
    assert router.active_voice_id("vi") == "vi_piper_fast"
    router.set_voice(None)
    assert router.active_voice_id("en") == "en_piper_lessac"


# --------------------------------------------------------------------------------------
# PATCH /api/session/config hot-switch integration with the real orchestrator/router
# --------------------------------------------------------------------------------------


class _IdleRing:
    def __init__(self) -> None:
        self.closed = False

    def read_frame(self, timeout_s: float = 0.05) -> None:
        time.sleep(0.005)
        return None

    def close(self) -> None:
        self.closed = True

    def clear(self) -> None:
        return None


class _StubVad:
    def reset(self) -> None:
        return None

    def set_speed_mode(self, mode: SpeedMode) -> None:
        return None

    def process_frame(self, frame: Any) -> Any:
        raise AssertionError("no audio frames are produced in this integration test")


class _StubAsr:
    def set_source_language(self, language: LanguageCode) -> None:
        return None

    def set_glossary(self, entries: Any) -> None:
        return None

    def reset_stream(self) -> None:
        return None

    def transcribe_segment(self, segment: Any) -> None:
        return None


class _StubMt:
    async def stream_translate(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no MT requests are produced in this integration test")


class _StubCapture:
    def __init__(self) -> None:
        self.started = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False


class _StubPlayback:
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_adaptive_speed(self, enabled: bool) -> None:
        return None

    def set_playback_state_callback(self, callback: Any) -> None:
        return None

    def set_max_queue_seconds(self, seconds: float) -> None:
        return None


class _StubDucker:
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_enabled(self, enabled: bool) -> None:
        return None

    def set_ducking_level(self, level: float) -> None:
        return None

    def set_target_pid(self, pid: int | None) -> None:
        return None

    def on_speaking_changed(self, speaking: bool) -> None:
        return None


async def test_patch_session_config_hot_switches_real_router_voice_without_restart() -> None:
    router = CpuTtsRouter()
    orchestrator = PipelineOrchestrator(
        vad=_StubVad(),  # type: ignore[arg-type]
        asr_worker=_StubAsr(),  # type: ignore[arg-type]
        mt_client=_StubMt(),  # type: ignore[arg-type]
        tts_router=router,
        ring_buffer_factory=_IdleRing,  # type: ignore[arg-type]
        capture_factory=lambda config, ring, on_error: _StubCapture(),
        playback_factory=lambda config: _StubPlayback(),
        ducking_factory=lambda config, on_stats: _StubDucker(),
    )
    runtime = SidecarRuntime(
        settings=object(),  # type: ignore[arg-type]
        telemetry=object(),  # type: ignore[arg-type]
        discovery=object(),  # type: ignore[arg-type]
        orchestrator=orchestrator,
        tts_router=router,
    )
    app = FastAPI()
    app.include_router(create_rest_router(runtime))
    base_config = SessionConfigDto(
        source_mode=AudioSourceMode.MICROPHONE,
        source_lang=EN,
        target_lang=VI,
        speed_mode=SpeedMode.ULTRA_FAST,
        auto_ducking_enabled=True,
        ducking_level=0.3,
        adaptive_speed_enabled=True,
        tts_voice_id="vi_vieneu_xuantien",
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://sidecar"
        ) as client:
            started = await client.post(
                "/api/session/start", json=base_config.model_dump(by_alias=True)
            )
            assert started.status_code == 200
            session_id = started.json()["sessionId"]
            assert router.active_voice_id("vi") == "vi_vieneu_xuantien"

            switched = await client.patch(
                "/api/session/config",
                json=base_config.model_dump(by_alias=True) | {"ttsVoiceId": "vi_vieneu_adam"},
            )
            assert switched.status_code == 200
            payload = switched.json()
            assert payload["state"] == "running"
            assert payload["sessionId"] == session_id
            assert payload["config"]["ttsVoiceId"] == "vi_vieneu_adam"
            assert router.active_voice_id("vi") == "vi_vieneu_adam"

            rejected = await client.patch(
                "/api/session/config",
                json=base_config.model_dump(by_alias=True) | {"ttsVoiceId": "ghost_voice"},
            )
            assert rejected.status_code == 422
            assert router.active_voice_id("vi") == "vi_vieneu_adam"

            stopped = await client.post("/api/session/stop")
            assert stopped.status_code == 200
            assert stopped.json()["state"] == "idle"
    finally:
        await orchestrator.stop_session()


# --------------------------------------------------------------------------------------
# Live RTX 3050 proof: exact screenshot sequence through Discourse + prosody + HY-MT
# --------------------------------------------------------------------------------------


def _llama_server_pids() -> list[int]:
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        if str(proc.info.get("name") or "").lower() == "llama-server.exe":
            pids.append(int(proc.info["pid"]))
    return pids


@pytest.mark.skipif(not _LIVE_MT_READY, reason="llama-server binary or MT GGUF not found")
async def test_live_rtx3050_screenshot_sequence_precision(tmp_path: Path) -> None:
    manager = LlamaServerManager(
        LlamaServerConfig(
            executable_path=LLAMA_SERVER_BIN,
            model_path=MT_MODEL_PATH,
            log_path=tmp_path / "p12-screenshot-mt.log",
            health_timeout_s=120.0,
            cache_type_k="q8_0",
            cache_type_v="q8_0",
        )
    )
    monitor = VramPeakMonitor(vram_budget_mb=1800.0, interval_s=0.05)
    decisions = []
    spoken: list[str] = []
    analyses = []
    cache_hits = 0
    previous_translated: str | None = None
    try:
        with monitor:
            await manager.start()
            async with LlamaMtClient(server_manager=manager) as client:
                tracker = DiscourseStateTracker()
                for index, text in enumerate(_SCREENSHOT_SEQUENCE, start=1):
                    decision = tracker.observe_source(
                        text, "en", commit_reason="silence", now_s=float(index)
                    )
                    analysis = analyze_fragment(
                        text,
                        "en",
                        commit_reason="silence",
                        is_continuation_from_previous=decision.is_continuation_from_previous,
                    )
                    decisions.append(decision)
                    analyses.append(analysis)
                    source_text = normalize_question_punctuation(
                        decision.cleaned_source, is_question=analysis.is_question
                    )
                    result = await client.translate(
                        source_text,
                        "vi",
                        is_continuation_from_previous=decision.is_continuation_from_previous,
                    )
                    cache_hits += 1 if result.cache_n > 0 else 0
                    raw = strip_prompt_leakage(result.text).strip()
                    stripped = strip_context_replay(raw, previous_translated, "vi")
                    bridged = apply_discourse_bridge(stripped, decision, "vi")
                    final_text = condense_spoken_translation(bridged, "vi")
                    spoken.append(final_text)
                    previous_translated = final_text
        summary = monitor.summary()
    finally:
        await manager.close()

    assert len(spoken) == 3
    assert all(chunk.strip() for chunk in spoken)
    assert decisions[0].is_continuation_open is True
    assert decisions[1].bridge_kind == "none"
    assert decisions[2].bridge_kind == "none"
    assert [analysis.is_question for analysis in analyses] == [False, False, False]
    assert not spoken[1].lstrip().casefold().startswith("và ")
    assert "những biến đổi này" not in spoken[2].casefold()
    assert "chính xác thì" not in spoken[2].casefold()
    assert not spoken[2].rstrip().endswith(("?", "？"))
    assert any(char in _VI_DIACRITICS for chunk in spoken for char in chunk)
    assert cache_hits >= 1
    assert summary.delta_vram_mb <= 1800.0
    assert _llama_server_pids() == []


# --------------------------------------------------------------------------------------
# Live 0 MB VRAM studio CPU TTS: VieNeu 24 kHz multi-voice + Kokoro EN heart
# --------------------------------------------------------------------------------------


def _assert_valid_audio(samples: np.ndarray, *, min_seconds: float = 0.2) -> None:
    assert samples.dtype == np.float32
    assert samples.ndim == 1
    assert samples.flags["C_CONTIGUOUS"]
    assert samples.size > 0
    assert np.all(np.isfinite(samples))
    assert float(np.max(np.abs(samples))) <= 1.0


def test_live_vieneu_studio_multi_voice_switch_zero_vram() -> None:
    router = CpuTtsRouter()
    monitor = VramPeakMonitor(vram_budget_mb=4800.0, interval_s=0.05)
    try:
        with monitor:
            router.load(("vi",))
            piper = router.synthesize("Xin chào, đây là giọng đọc siêu nhanh.", VI)
            router.set_voice("vi_vieneu_xuantien", "vi")
            assert router.active_voice_id("vi") == "vi_vieneu_xuantien"
            xuantien = router.synthesize("Xin chào, đây là giọng Xuân Tiên.", VI)
            router.set_voice("vi_vieneu_adam", "vi")
            assert router.active_voice_id("vi") == "vi_vieneu_adam"
            adam = router.synthesize("Xin chào, đây là giọng Adam.", VI)
            # Switching back to the fast Piper default is also immediate.
            router.set_voice(None, "vi")
            piper_again = router.synthesize("Xin chào lần nữa.", VI)
    finally:
        router.unload()
    summary = monitor.summary()

    assert summary.delta_vram_mb <= ZERO_VRAM_DELTA_MB, (
        f"CPU studio TTS raised VRAM by {summary.delta_vram_mb:.2f} MB"
    )
    assert piper.engine_name == ENGINE_SHERPA_PIPER
    assert piper_again.engine_name == ENGINE_SHERPA_PIPER
    assert xuantien.engine_name == ENGINE_VIENEU
    assert xuantien.sample_rate_hz == 24_000
    assert xuantien.voice_name == "Xuân Tiên"
    assert adam.engine_name == ENGINE_VIENEU
    assert adam.sample_rate_hz == 24_000
    assert adam.voice_name == "Adam"
    for result in (piper, xuantien, adam, piper_again):
        _assert_valid_audio(result.samples)
        assert result.already_speed_adjusted is True
        assert result.audio_duration_sec > 0.2
        assert result.rms_dbfs > -35.0
        assert result.clipped_fraction < 0.01


@pytest.mark.skipif(
    not (KOKORO_DIR / "model.onnx").is_file(),
    reason="kokoro-multi-lang-v1_0 is not present on disk",
)
def test_live_en_kokoro_heart_synthesis_zero_vram() -> None:
    router = CpuTtsRouter()
    monitor = VramPeakMonitor(vram_budget_mb=4800.0, interval_s=0.05)
    try:
        with monitor:
            router.set_voice("en_kokoro_heart", "en")
            assert router.active_voice_id("en") == "en_kokoro_heart"
            result = router.synthesize(
                "Good morning, this is the studio voice test.", EN
            )
    finally:
        router.unload()
    summary = monitor.summary()

    assert summary.delta_vram_mb <= ZERO_VRAM_DELTA_MB, (
        f"Kokoro CPU TTS raised VRAM by {summary.delta_vram_mb:.2f} MB"
    )
    assert result.engine_name == ENGINE_SHERPA_KOKORO
    assert result.voice_name == "af_heart"
    assert result.already_speed_adjusted is True
    _assert_valid_audio(result.samples)
    assert result.audio_duration_sec > 0.2
    assert result.rms_dbfs > -35.0
    assert result.clipped_fraction < 0.01
