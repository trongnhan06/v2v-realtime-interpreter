"""Routing, speed-hook and live CPU tests for the TTS engine (``P3-T05``).

The unit half injects fake voice backends so routing, lazy ``VieNeu`` loading,
speed clamping, chunk forwarding, statistics and ``LoadedModelsDto`` labels are
proven deterministically without touching a model.  The live half loads the real
``sherpa-onnx`` Piper voices and the isolated ``VieNeu-TTS v3 Nano`` runtime and
asserts the ``ADR-004`` CPU budgets under a real ``VramPeakMonitor``.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_pipeline_tts.py -v
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.audio.playback import time_scale_wsola  # noqa: E402
from app.core.schemas import LanguageCode  # noqa: E402
from app.pipeline.tts import (  # noqa: E402
    ENGINE_SHERPA_PIPER,
    ENGINE_VIENEU,
    CpuTtsRouter,
    SherpaPiperBackend,
    TtsSynthesisError,
    TtsSynthesisResult,
    VieNeuViBackend,
    trim_tts_dead_air,
)

from benchmarks.harness import VramPeakMonitor  # noqa: E402

VI = LanguageCode.VI
EN = LanguageCode.EN
ZH = LanguageCode.ZH
AUTO = LanguageCode.AUTO

ZERO_VRAM_THRESHOLD_MB = 25.0
PIPER_TTFA_LIMIT_MS = 250.0
PIPER_RTF_LIMIT = 0.20
PIPER_RMS_FLOOR_DBFS = -35.0
PIPER_CLIP_LIMIT = 0.01
SPEED_CHECK_REPEATS = 3


def _result(
    language: str,
    *,
    engine_name: str = "fake_engine",
    voice_name: str = "fake_voice",
    sample_rate_hz: int = 16_000,
    speed: float = 1.0,
) -> TtsSynthesisResult:
    samples = np.full(1600, 0.1, dtype=np.float32)
    duration = samples.size / float(sample_rate_hz)
    return TtsSynthesisResult(
        samples=samples,
        sample_rate_hz=sample_rate_hz,
        target_lang=language,
        engine_name=engine_name,
        voice_name=voice_name,
        applied_speed=speed,
        already_speed_adjusted=True,
        ttfa_ms=1.0,
        total_synth_ms=1.0,
        audio_duration_sec=duration,
        rtf=0.001,
        chunks_count=1,
        rms_dbfs=-20.0,
        clipped_fraction=0.0,
    )


class _FakeBackend:
    """Minimal ``TtsVoiceBackend`` that records every interaction."""

    def __init__(self, language: str, *, engine_name: str = "fake_engine") -> None:
        self.language = language
        self.engine_name = engine_name
        self.voice_name = f"{language}_voice"
        self.sample_rate_hz = 16_000
        self.is_loaded = False
        self.load_calls = 0
        self.unload_calls = 0
        self.calls: list[tuple[str, float]] = []
        self.fail = False

    def load(self) -> None:
        self.load_calls += 1
        self.is_loaded = True

    def unload(self) -> None:
        if not self.is_loaded:
            return
        self.unload_calls += 1
        self.is_loaded = False

    def synthesize(
        self,
        text: str,
        *,
        speed: float = 1.0,
        on_chunk: Any = None,
    ) -> TtsSynthesisResult:
        self.calls.append((text, speed))
        if self.fail:
            raise TtsSynthesisError(f"{self.engine_name} exploded")
        result = _result(
            self.language,
            engine_name=self.engine_name,
            voice_name=self.voice_name,
            speed=speed,
        )
        if on_chunk is not None:
            on_chunk(result.samples, result.sample_rate_hz)
        return result


def _fake_router(
    *, vi_voice_engine: str = "piper"
) -> tuple[CpuTtsRouter, dict[str, _FakeBackend], _FakeBackend]:
    backends = {
        "vi": _FakeBackend("vi"),
        "en": _FakeBackend("en"),
        "zh": _FakeBackend("zh"),
    }
    vieneu = _FakeBackend("vi", engine_name=ENGINE_VIENEU)
    router = CpuTtsRouter(
        vi_voice_engine=vi_voice_engine,
        backends=backends,
        vieneu_backend=vieneu,
    )
    return router, backends, vieneu


# --------------------------------------------------------------------------------------
# Validation & routing
# --------------------------------------------------------------------------------------


def test_router_rejects_empty_text() -> None:
    router, _, _ = _fake_router()
    with pytest.raises(ValueError):
        router.synthesize("   \n", VI)


def test_router_rejects_auto_target_language() -> None:
    router, _, _ = _fake_router()
    with pytest.raises(ValueError):
        router.synthesize("xin chào", AUTO)
    with pytest.raises(ValueError):
        router.synthesize("xin chào", "auto")


def test_router_rejects_unknown_target_language() -> None:
    router, _, _ = _fake_router()
    with pytest.raises(ValueError):
        router.synthesize("bonjour", "fr")


def test_router_clamps_speed_into_playback_window() -> None:
    router, backends, _ = _fake_router()
    low = router.synthesize("slow", EN, speed=0.4)
    slow_preset = router.synthesize("calm", EN, speed=0.85)
    high = router.synthesize("fast", EN, speed=2.0)
    assert low.applied_speed == pytest.approx(0.80)
    assert slow_preset.applied_speed == pytest.approx(0.85)
    assert high.applied_speed == pytest.approx(1.55)
    assert [speed for _, speed in backends["en"].calls] == [0.80, 0.85, 1.55]
    assert low.already_speed_adjusted is True
    assert slow_preset.already_speed_adjusted is True
    assert high.already_speed_adjusted is True


def test_router_routes_each_language_to_its_backend() -> None:
    router, backends, vieneu = _fake_router()
    for language, text, expected_lang in (
        (VI, "vi_VN", "vi"),
        (EN, "en_US", "en"),
        (ZH, "zh_CN", "zh"),
    ):
        result = router.synthesize(text, language)
        assert result.target_lang == expected_lang
        assert result.engine_name == "fake_engine"
    assert backends["vi"].calls == [("vi_VN", 1.0)]
    assert backends["en"].calls == [("en_US", 1.0)]
    assert backends["zh"].calls == [("zh_CN", 1.0)]
    assert vieneu.calls == []


def test_router_forwards_on_chunk_to_backend() -> None:
    router, _, _ = _fake_router()
    received: list[tuple[np.ndarray, int]] = []
    result = router.synthesize(
        "stream me",
        EN,
        on_chunk=lambda samples, rate: received.append((samples, rate)),
    )
    assert len(received) == 1
    chunk, rate = received[0]
    assert rate == result.sample_rate_hz == 16_000
    assert chunk.dtype == np.float32
    assert chunk.shape == result.samples.shape


# --------------------------------------------------------------------------------------
# Lazy VieNeu loading & hot swap
# --------------------------------------------------------------------------------------


def test_default_piper_engine_keeps_vieneu_lazy() -> None:
    router, backends, vieneu = _fake_router()
    router.load(("vi", "en", "zh"))
    assert router.vi_voice_engine == "piper"
    assert vieneu.load_calls == 0
    assert all(backend.is_loaded for backend in backends.values())
    router.synthesize("xin chào", VI)
    assert vieneu.calls == []


def test_hot_swap_to_vieneu_loads_and_routes_vi() -> None:
    router, backends, vieneu = _fake_router()
    router.load(("vi",))
    router.set_vi_voice_engine("vieneu")
    assert vieneu.load_calls == 1
    result = router.synthesize("xin chào", VI)
    assert result.engine_name == ENGINE_VIENEU
    assert vieneu.calls == [("xin chào", 1.0)]
    assert backends["vi"].calls == []
    router.set_vi_voice_engine("piper")
    router.synthesize("xin chào", VI)
    assert backends["vi"].calls == [("xin chào", 1.0)]


def test_vieneu_engine_loads_vi_voice_up_front() -> None:
    router, backends, vieneu = _fake_router(vi_voice_engine="vieneu")
    router.load(("vi",))
    assert vieneu.is_loaded is True
    assert vieneu.load_calls == 1
    assert backends["vi"].is_loaded is False


# --------------------------------------------------------------------------------------
# Statistics, prewarm, labels & lifecycle
# --------------------------------------------------------------------------------------


def test_router_tracks_completed_and_failed_syntheses() -> None:
    router, backends, _ = _fake_router()
    router.synthesize("first", EN)
    backends["en"].fail = True
    with pytest.raises(TtsSynthesisError):
        router.synthesize("second", EN)
    stats = router.stats()
    assert stats.syntheses_completed == 1
    assert stats.syntheses_failed == 1


def test_router_prewarm_uses_short_phrases_for_loaded_voices() -> None:
    router, backends, _ = _fake_router()
    router.load(("vi", "en"))
    router.prewarm()
    assert backends["vi"].calls[-1][0] == "Xin chào."
    assert backends["en"].calls[-1][0] == "Hello."
    assert backends["zh"].calls == []
    assert router.stats().prewarmed is True


def test_loaded_model_labels_reflect_load_state() -> None:
    router, _, _ = _fake_router()
    assert router.loaded_model_labels() == (None, None)
    router.load(("vi",))
    tts_vi, tts_en_zh = router.loaded_model_labels()
    assert tts_vi is not None and tts_vi.startswith(ENGINE_SHERPA_PIPER)
    assert tts_en_zh is None
    router.load(("en", "zh"))
    tts_vi, tts_en_zh = router.loaded_model_labels()
    assert tts_vi is not None and "vi_voice" in tts_vi
    assert tts_en_zh == f"{ENGINE_SHERPA_PIPER}:en_voice+zh_voice"


def test_router_unload_is_idempotent() -> None:
    router, backends, vieneu = _fake_router(vi_voice_engine="vieneu")
    router.load(("vi", "en"))
    router.unload()
    router.unload()
    assert backends["en"].unload_calls == 1
    assert backends["vi"].unload_calls == 0
    assert backends["zh"].unload_calls == 0
    assert vieneu.unload_calls == 1
    assert router.stats().loaded_languages == ()
    assert router.loaded_model_labels() == (None, None)


def test_router_context_manager_loads_and_unloads() -> None:
    router, backends, _ = _fake_router()
    with router:
        assert all(backend.is_loaded for backend in backends.values())
    assert all(not backend.is_loaded for backend in backends.values())


def test_router_rejects_incomplete_backend_mapping() -> None:
    with pytest.raises(ValueError):
        CpuTtsRouter(
            backends={"vi": _FakeBackend("vi"), "en": _FakeBackend("en")},
            vieneu_backend=_FakeBackend("vi", engine_name=ENGINE_VIENEU),
        )


def test_router_rejects_invalid_vi_voice_engine() -> None:
    with pytest.raises(ValueError):
        CpuTtsRouter(
            vi_voice_engine="espeak",  # type: ignore[arg-type]
            backends={
                "vi": _FakeBackend("vi"),
                "en": _FakeBackend("en"),
                "zh": _FakeBackend("zh"),
            },
            vieneu_backend=_FakeBackend("vi", engine_name=ENGINE_VIENEU),
        )


# --------------------------------------------------------------------------------------
# Real backends: asset guards
# --------------------------------------------------------------------------------------


def test_piper_backend_rejects_missing_assets(tmp_path: Path) -> None:
    backend = SherpaPiperBackend(
        model_dir=tmp_path / "missing-voice",
        model_file="voice.onnx",
        language="vi",
        voice_name="missing-voice",
    )
    with pytest.raises(TtsSynthesisError):
        backend.load()


def test_piper_backend_requires_load_before_synthesis() -> None:
    backend = SherpaPiperBackend(
        model_dir=REPO_ROOT / "models" / "tts" / "vits-piper-en_US-lessac-medium",
        model_file="en_US-lessac-medium.onnx",
        language="en",
        voice_name="en_US-lessac-medium",
    )
    with pytest.raises(TtsSynthesisError):
        backend.synthesize("hello")


def test_vieneu_backend_rejects_missing_runtime(tmp_path: Path) -> None:
    backend = VieNeuViBackend(runtime_dir=tmp_path / "runtime")
    with pytest.raises(TtsSynthesisError):
        backend.load()


# --------------------------------------------------------------------------------------
# Dead-air trimming & true linear WSOLA (P8-T02)
# --------------------------------------------------------------------------------------


def _tone(seconds: float, *, rate: int = 22_050, amplitude: float = 0.3) -> np.ndarray:
    times = np.arange(round(seconds * rate), dtype=np.float32) / rate
    return (amplitude * np.sin(2.0 * np.pi * 440.0 * times)).astype(np.float32)


def test_trim_tts_dead_air_cuts_edges_and_compresses_long_pauses() -> None:
    rate = 22_050
    speech = _tone(0.5, rate=rate)
    signal = np.concatenate(
        [
            np.zeros(round(0.2 * rate), dtype=np.float32),
            speech,
            np.zeros(round(0.4 * rate), dtype=np.float32),
            speech,
            np.zeros(round(0.2 * rate), dtype=np.float32),
        ]
    )
    trimmed = trim_tts_dead_air(signal, rate)

    # 0.04 s edge pads + 1.0 s of speech + a 0.07 s internal pause.
    expected = round(0.04 * rate) + 2 * speech.size + round(0.07 * rate)
    assert trimmed.size == pytest.approx(expected, rel=0.06)
    assert trimmed.size < signal.size * 0.75
    assert trimmed.dtype == np.float32
    assert float(np.max(np.abs(trimmed))) <= 1.0


def test_trim_tts_dead_air_keeps_all_silent_audio_and_validates() -> None:
    silent = np.zeros(22_050, dtype=np.float32)
    assert np.array_equal(trim_tts_dead_air(silent, 22_050), silent)
    empty = np.zeros(0, dtype=np.float32)
    assert trim_tts_dead_air(empty, 22_050).size == 0
    with pytest.raises(ValueError, match="1-D"):
        trim_tts_dead_air(np.zeros((10, 2), dtype=np.float32), 22_050)
    with pytest.raises(ValueError, match="sample_rate_hz"):
        trim_tts_dead_air(silent, 0)
    with pytest.raises(ValueError, match="must not exceed"):
        trim_tts_dead_air(
            silent,
            22_050,
            max_internal_pause_ms=50.0,
            target_internal_pause_ms=70.0,
        )


def test_linear_wsola_compresses_exactly_at_150x() -> None:
    tone = _tone(1.0, rate=24_000)
    scaled = time_scale_wsola(tone, 24_000, 1.5)
    assert scaled.size / tone.size == pytest.approx(2.0 / 3.0, rel=0.03)


class _FakeSherpaTts:
    """Deterministic ``sherpa_onnx.OfflineTts`` double for the Piper backend."""

    sample_rate = 22_050

    def __init__(self) -> None:
        self.speeds: list[float] = []
        self.raw = np.concatenate(
            [
                np.zeros(round(0.1 * self.sample_rate), dtype=np.float32),
                _tone(1.0, rate=self.sample_rate),
                np.zeros(round(0.1 * self.sample_rate), dtype=np.float32),
            ]
        )

    def generate(self, text: str, *, sid: int, speed: float, callback: Any) -> Any:
        self.speeds.append(speed)
        callback(self.raw.copy(), 1.0)
        return types.SimpleNamespace(
            samples=self.raw.copy(), sample_rate=self.sample_rate
        )


def test_piper_synthesizes_at_1x_then_trims_and_time_scales_linearly() -> None:
    backend = SherpaPiperBackend(
        model_dir=Path("unused"),
        model_file="unused.onnx",
        language="en",
        voice_name="fake-en",
    )
    fake = _FakeSherpaTts()
    backend._tts = fake

    result = backend.synthesize("This sentence verifies linear compression.", speed=1.5)
    assert fake.speeds == [1.0]
    assert result.applied_speed == pytest.approx(1.5)
    assert result.already_speed_adjusted is True
    raw_seconds = fake.raw.size / fake.sample_rate
    shortened = 1.0 - result.audio_duration_sec / raw_seconds
    assert 0.30 <= shortened <= 0.50
    assert result.samples.dtype == np.float32
    assert float(np.max(np.abs(result.samples))) <= 1.0


def test_piper_at_1x_only_trims_and_never_time_scales() -> None:
    backend = SherpaPiperBackend(
        model_dir=Path("unused"),
        model_file="unused.onnx",
        language="en",
        voice_name="fake-en",
    )
    fake = _FakeSherpaTts()
    backend._tts = fake

    result = backend.synthesize("Plain speed.", speed=1.0)
    assert fake.speeds == [1.0]
    assert result.applied_speed == pytest.approx(1.0)
    # Raw 1.2 s loses the 0.1 s silent edges but keeps 20 ms pads: ~1.04 s.
    assert result.audio_duration_sec == pytest.approx(1.04, abs=0.06)


@pytest.mark.parametrize("slow_speed", [0.85, 0.90])
def test_piper_uses_native_speed_for_slower_presets(slow_speed: float) -> None:
    backend = SherpaPiperBackend(
        model_dir=Path("unused"),
        model_file="unused.onnx",
        language="en",
        voice_name="fake-en",
    )
    fake = _FakeSherpaTts()
    backend._tts = fake

    result = backend.synthesize("Calm steady pacing.", speed=slow_speed)
    assert fake.speeds == [pytest.approx(slow_speed)]
    assert result.applied_speed == pytest.approx(slow_speed)
    assert result.already_speed_adjusted is True
    assert result.samples.dtype == np.float32


# --------------------------------------------------------------------------------------
# Live CPU smoke test: 0 MB VRAM, ADR-004 latency/quality thresholds
# --------------------------------------------------------------------------------------


def test_live_cpu_piper_and_vieneu_smoke() -> None:
    monitor = VramPeakMonitor(
        vram_budget_mb=4800.0,
        interval_s=0.05,
    )
    with monitor:
        router = CpuTtsRouter()
        router.load(("vi", "en", "zh"))
        router.prewarm()

        chunks: list[int] = []
        piper_results = []
        for text, language in (
            ("Xin chào, chúng ta bắt đầu cuộc họp.", VI),
            ("Good morning, let us start the meeting.", EN),
            ("早上好，我们开始开会。", ZH),
        ):
            result = router.synthesize(
                text,
                language,
                on_chunk=lambda samples, _rate: chunks.append(int(samples.size)),
            )
            piper_results.append(result)

        speed_durations: dict[float, list[float]] = {1.0: [], 1.25: [], 1.5: []}
        for speed in (1.0, 1.25, 1.5):
            for _ in range(SPEED_CHECK_REPEATS):
                timed = router.synthesize(
                    "This sentence verifies adaptive playback speed in the pipeline.",
                    EN,
                    speed=speed,
                )
                speed_durations[speed].append(timed.audio_duration_sec)

        router.set_vi_voice_engine("vieneu")
        vieneu_result = router.synthesize("Xin chào, đây là giọng Việt tự nhiên.", VI)
        pre_unload_stats = router.stats()
        router.unload()

    summary = monitor.summary()
    assert summary.delta_vram_mb <= ZERO_VRAM_THRESHOLD_MB, (
        f"CPU TTS raised VRAM by {summary.delta_vram_mb:.1f} MB "
        f"(peak {summary.peak_vram_mb:.1f} MB)"
    )

    for result in piper_results:
        assert result.engine_name == ENGINE_SHERPA_PIPER
        assert result.already_speed_adjusted is True
        assert result.ttfa_ms < PIPER_TTFA_LIMIT_MS
        assert result.rtf < PIPER_RTF_LIMIT
        assert result.rms_dbfs > PIPER_RMS_FLOOR_DBFS
        assert result.clipped_fraction < PIPER_CLIP_LIMIT
        assert result.samples.dtype == np.float32
        assert result.samples.ndim == 1
        assert result.samples.flags["C_CONTIGUOUS"]
        assert float(np.max(np.abs(result.samples))) <= 1.0
    assert chunks and all(size > 0 for size in chunks)

    mean_1_0 = float(np.mean(speed_durations[1.0]))
    mean_1_25 = float(np.mean(speed_durations[1.25]))
    mean_1_5 = float(np.mean(speed_durations[1.5]))
    assert mean_1_25 < mean_1_0, (
        f"1.25x mean {mean_1_25:.3f}s is not shorter than 1.0x mean {mean_1_0:.3f}s"
    )
    assert mean_1_5 < mean_1_25, (
        f"1.5x mean {mean_1_5:.3f}s is not shorter than 1.25x mean {mean_1_25:.3f}s"
    )
    assert mean_1_5 < mean_1_0 * 0.75

    assert vieneu_result.engine_name == ENGINE_VIENEU
    assert vieneu_result.sample_rate_hz == 24_000
    assert vieneu_result.target_lang == "vi"
    assert vieneu_result.already_speed_adjusted is True
    assert vieneu_result.audio_duration_sec > 0.2
    assert vieneu_result.rms_dbfs > -35.0
    assert np.all(np.isfinite(vieneu_result.samples))

    stats = router.stats()
    assert pre_unload_stats.syntheses_completed == 3 + 3 * SPEED_CHECK_REPEATS + 1
    assert pre_unload_stats.syntheses_failed == 0
    assert pre_unload_stats.prewarmed is True
    assert stats.loaded_languages == ()
    assert stats.prewarmed is False
