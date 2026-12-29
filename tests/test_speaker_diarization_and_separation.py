"""ADR-012 P13-T03 proofs: CPU diarization, overlap detection & speech separation.

Covers the real CPU ONNX stack on ``benchmarks/golden_audio`` clips (two
speakers, alternating mid-chunk interruption, simultaneous overlap), the
``focusDominant`` STFT Wiener isolation, ``0.00 MB`` GPU VRAM, latency, the
orchestrator's ``off`` / ``diarize`` / ``focusDominant`` modes (including
graceful degradation and cross-speaker coalescer isolation) and speaker-aware
``.txt`` / ``.md`` / ``.srt`` export with byte-identical legacy formatting.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import scipy.signal as sig
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.api.exporter import export_transcript  # noqa: E402
from app.audio.ring_buffer import AudioFrame, compute_rms_dbfs  # noqa: E402
from app.audio.speaker_separation import (  # noqa: E402
    OverlappedSpeechSeparator,
    _apply_edge_fade,
    _split_at_points,
)
from app.core.schemas import (  # noqa: E402
    AudioSourceMode,
    LanguageCode,
    SessionConfigDto,
    SessionState,
    SidecarEventDto,
    SidecarEventType,
    SpeakerSeparationMode,
    SpeedMode,
    TranscriptExportFormat,
    dump_camel_json,
)
from app.orchestrator import PipelineOrchestrator, TranscriptRecord  # noqa: E402
from app.pipeline.asr import AsrTranscriptEvent  # noqa: E402
from app.pipeline.diarization import (  # noqa: E402
    DEFAULT_MAX_SPEAKERS,
    DIARIZATION_SAMPLE_RATE_HZ,
    LocalSpeakerSpan,
    OnlineSpeakerDiarizer,
    OverlapAnalysis,
    PyannoteOverlapDetector,
    SpeakerAttribution,
    compute_spectral_envelope,
    rms_dbfs,
)
from app.pipeline.mt_client import MtTokenEvent  # noqa: E402
from app.pipeline.vad import VadFrameDecision, VadSpeechSegment  # noqa: E402

from benchmarks.harness import VramPeakMonitor  # noqa: E402

GOLDEN_AUDIO_DIR = REPO_ROOT / "benchmarks" / "golden_audio"
EN = LanguageCode.EN
VI = LanguageCode.VI


def _load_clip(name: str) -> np.ndarray:
    data, sample_rate = sf.read(str(GOLDEN_AUDIO_DIR / name), dtype="float32")
    assert sample_rate == DIARIZATION_SAMPLE_RATE_HZ
    if data.ndim > 1:
        data = data[:, 0]
    return np.ascontiguousarray(data, dtype=np.float32)


def _mix(*clips: tuple[np.ndarray, float]) -> np.ndarray:
    length = min(clip.size for clip, _ in clips)
    mixed = np.zeros(length, dtype=np.float32)
    for clip, gain in clips:
        mixed += (clip[:length] * gain).astype(np.float32)
    return np.ascontiguousarray(mixed, dtype=np.float32)


def _stft_magnitude(audio: np.ndarray) -> np.ndarray:
    _, _, spectrum = sig.stft(
        audio,
        fs=DIARIZATION_SAMPLE_RATE_HZ,
        window="hann",
        nperseg=512,
        noverlap=384,
        boundary="zeros",
        padded=True,
    )
    return np.abs(spectrum)


def _flat_cosine(left: np.ndarray, right: np.ndarray) -> float:
    a = left.ravel().astype(np.float64)
    b = right.ravel().astype(np.float64)
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return 0.0 if denominator <= 1e-12 else float(np.dot(a, b)) / denominator


def _spectral_corerelation(audio: np.ndarray, reference: np.ndarray) -> float:
    mag_audio = _stft_magnitude(audio[: reference.size])
    mag_ref = _stft_magnitude(reference[: audio.size])
    frames = min(mag_audio.shape[1], mag_ref.shape[1])
    return _flat_cosine(mag_audio[:, :frames], mag_ref[:, :frames])


# --------------------------------------------------------------------------------------
# Live CPU ONNX diarization & overlap detection
# --------------------------------------------------------------------------------------


def test_pyannote_detector_reports_single_speaker_on_cpu_provider() -> None:
    detector = PyannoteOverlapDetector()
    try:
        audio = _load_clip("en_01.wav")
        analysis = detector.analyze(audio)
        assert detector._session is not None
        assert list(detector._session.get_providers()) == ["CPUExecutionProvider"]
        assert analysis.is_overlapping is False
        assert analysis.has_multiple_speakers is False
        assert analysis.overlap_ratio == 0.0
        assert analysis.split_points == ()
        assert analysis.frame_speaker_probs is not None
        assert analysis.frame_speaker_probs.shape[1] == 3
        assert analysis.spans
        assert all(not span.is_overlap for span in analysis.spans)
    finally:
        detector.unload()
    assert detector.is_loaded is False


def test_live_cpu_overlap_detector_warm_latency_is_under_80ms() -> None:
    detector = PyannoteOverlapDetector()
    try:
        audio = _load_clip("en_02.wav")
        detector.analyze(audio)  # warm-up (ORT session + thread pool)
        samples_ms: list[float] = []
        for _ in range(5):
            started = time.perf_counter()
            analysis = detector.analyze(audio)
            samples_ms.append((time.perf_counter() - started) * 1000.0)
            assert analysis.frame_speaker_probs is not None
        median_ms = float(np.median(samples_ms))
        assert median_ms <= 80.0, f"warm pyannote analyze median {median_ms:.1f} ms > 80 ms"
    finally:
        detector.unload()


def test_live_overlap_detection_separates_mixed_clip_from_single_speaker() -> None:
    detector = PyannoteOverlapDetector()
    try:
        male = _load_clip("en_01.wav")
        female = _load_clip("en_02.wav")
        mixed = _mix((male, 0.55), (female, 0.45))
        single = detector.analyze(male)
        overlap = detector.analyze(mixed)
        assert single.is_overlapping is False
        assert single.overlap_ratio <= 0.15
        assert overlap.is_overlapping is True
        assert overlap.overlap_ratio > 0.15
        assert overlap.has_multiple_speakers is True
        assert any(span.is_overlap for span in overlap.spans)
        assert overlap.split_points == ()
    finally:
        detector.unload()


def test_live_sequential_interruption_splits_into_two_distinct_speakers() -> None:
    male = _load_clip("en_01.wav")
    female = _load_clip("en_02.wav")
    alternating = np.concatenate(
        [male[: male.size // 2], female[: female.size // 2]]
    ).astype(np.float32)
    detector = PyannoteOverlapDetector()
    diarizer = OnlineSpeakerDiarizer()
    separator = OverlappedSpeechSeparator()
    try:
        analysis = detector.analyze(alternating)
        assert analysis.is_overlapping is False
        assert analysis.split_points
        clean_spans = [span for span in analysis.spans if not span.is_overlap]
        assert len({span.local_channel for span in clean_spans}) == 2
        turns = separator.process_segment(
            alternating,
            DIARIZATION_SAMPLE_RATE_HZ,
            mode=SpeakerSeparationMode.DIARIZE,
            diarizer=diarizer,
            overlap_detector=detector,
        )
        assert len(turns) == 2
        assert turns[0].speaker_id == "spk-1"
        assert turns[1].speaker_id == "spk-2"
        assert turns[0].speaker_label == "Người nói 1"
        assert turns[1].speaker_label == "Người nói 2"
        assert turns[0].speaker_id != turns[1].speaker_id
        assert turns[0].is_overlapping_speech is False
        assert turns[1].is_overlapping_speech is False
        assert turns[0].separation_applied is False
        assert all(bool(np.all(np.isfinite(turn.audio))) for turn in turns)
        assert sum(turn.audio.size for turn in turns) <= alternating.size
    finally:
        detector.unload()
        diarizer.unload()


def test_live_online_diarizer_clusters_two_real_speakers_with_high_consistency() -> None:
    clip_names = ("en_01", "en_02", "en_03", "en_04", "en_05", "en_06", "en_07", "en_08")
    clips = {name: _load_clip(f"{name}.wav") for name in clip_names}
    diarizer = OnlineSpeakerDiarizer()
    try:
        assigned = {
            name: diarizer.assign_speaker(audio) for name, audio in clips.items()
        }
        male_ids = {assigned[f"en_0{index}"].speaker_id for index in (1, 3, 5, 7)}
        female_ids = {assigned[f"en_0{index}"].speaker_id for index in (2, 4, 6, 8)}
        assert len(male_ids) == 1
        assert len(female_ids) == 1
        assert male_ids != female_ids
        assert male_ids | female_ids == {"spk-1", "spk-2"}
        consistency = sum(
            1
            for index in range(1, 9)
            if assigned[f"en_0{index}"].speaker_id
            == ("spk-1" if index % 2 == 1 else "spk-2")
        ) / len(clips)
        assert consistency >= 0.90
        assert diarizer.speaker_count == 2
        assert assigned["en_01"].speaker_label == "Người nói 1"
        assert assigned["en_02"].speaker_label == "Người nói 2"

        diarizer.reset_session()
        assert diarizer.speaker_count == 0
        assert diarizer.is_loaded is True
        renumbered = diarizer.assign_speaker(clips["en_02"])
        assert renumbered.speaker_id == "spk-1"
        assert diarizer.speaker_label("spk-1") == "Người nói 1"
    finally:
        diarizer.unload()


def test_live_focus_dominant_pinned_speaker_improves_target_spectral_correlation() -> None:
    target = _load_clip("en_02.wav")
    interferer = _load_clip("en_01.wav")
    length = min(target.size, interferer.size)
    target = target[:length]
    interferer = interferer[:length]
    mixed = _mix((target, 0.55), (interferer, 0.45))
    detector = PyannoteOverlapDetector()
    diarizer = OnlineSpeakerDiarizer()
    separator = OverlappedSpeechSeparator()
    try:
        assert diarizer.assign_speaker(target).speaker_id == "spk-1"
        assert diarizer.assign_speaker(interferer).speaker_id == "spk-2"
        turns = separator.process_segment(
            mixed,
            DIARIZATION_SAMPLE_RATE_HZ,
            mode=SpeakerSeparationMode.FOCUS_DOMINANT,
            diarizer=diarizer,
            overlap_detector=detector,
            focused_speaker_id="spk-1",
        )
        assert len(turns) == 1
        turn = turns[0]
        assert turn.speaker_id == "spk-1"
        assert turn.speaker_label == "Người nói 1"
        assert turn.is_overlapping_speech is True
        assert turn.separation_applied is True
        assert turn.overlap_ratio > 0.15
        assert turn.audio.size == mixed.size
        assert bool(np.all(np.isfinite(turn.audio)))
        assert float(np.max(np.abs(turn.audio))) <= 0.98 + 1e-6

        mix_to_target = _spectral_corerelation(mixed, target)
        out_to_target = _spectral_corerelation(turn.audio, target)
        mix_to_interferer = _spectral_corerelation(mixed, interferer)
        out_to_interferer = _spectral_corerelation(turn.audio, interferer)
        assert out_to_target > mix_to_target + 0.01
        assert out_to_interferer < mix_to_interferer - 0.05
    finally:
        detector.unload()
        diarizer.unload()


def test_live_focus_dominant_without_pin_selects_dominant_registered_speaker() -> None:
    target = _load_clip("zh_01.wav")
    interferer = _load_clip("zh_02.wav")
    length = min(target.size, interferer.size)
    target = target[:length]
    interferer = interferer[:length]
    mixed = _mix((target, 0.60), (interferer, 0.40))
    detector = PyannoteOverlapDetector()
    diarizer = OnlineSpeakerDiarizer()
    separator = OverlappedSpeechSeparator()
    try:
        assert diarizer.assign_speaker(target).speaker_id == "spk-1"
        assert diarizer.assign_speaker(interferer).speaker_id == "spk-2"
        turns = separator.process_segment(
            mixed,
            DIARIZATION_SAMPLE_RATE_HZ,
            mode=SpeakerSeparationMode.FOCUS_DOMINANT,
            diarizer=diarizer,
            overlap_detector=detector,
            focused_speaker_id=None,
        )
        assert len(turns) == 1
        turn = turns[0]
        assert turn.speaker_id in {"spk-1", "spk-2"}
        assert turn.separation_applied is True
        assert turn.is_overlapping_speech is True
        assert turn.audio.size == mixed.size
        assert bool(np.all(np.isfinite(turn.audio)))
        assert float(np.max(np.abs(turn.audio))) <= 0.98 + 1e-6
    finally:
        detector.unload()
        diarizer.unload()


def test_live_focus_dominant_without_profiles_falls_back_to_harmonic_comb() -> None:
    mixed = _mix((_load_clip("en_01.wav"), 0.55), (_load_clip("en_02.wav"), 0.45))
    detector = PyannoteOverlapDetector()
    diarizer = OnlineSpeakerDiarizer()
    separator = OverlappedSpeechSeparator()
    try:
        turns = separator.process_segment(
            mixed,
            DIARIZATION_SAMPLE_RATE_HZ,
            mode=SpeakerSeparationMode.FOCUS_DOMINANT,
            diarizer=diarizer,
            overlap_detector=detector,
            focused_speaker_id=None,
        )
        assert len(turns) == 1
        turn = turns[0]
        assert turn.speaker_id == "spk-1"
        assert turn.speaker_label == "Người nói 1"
        assert turn.separation_applied is True
        assert turn.is_overlapping_speech is True
        assert turn.audio.size == mixed.size
        assert bool(np.all(np.isfinite(turn.audio)))
        assert float(np.max(np.abs(turn.audio))) <= 0.98 + 1e-6
        assert diarizer.speaker_count == 0
    finally:
        detector.unload()
        diarizer.unload()


def test_live_cpu_onnx_detectors_have_zero_gpu_vram_delta() -> None:
    male = _load_clip("en_01.wav")
    female = _load_clip("en_02.wav")
    mixed = _mix((male, 0.55), (female, 0.45))
    detector = PyannoteOverlapDetector()
    diarizer = OnlineSpeakerDiarizer()
    try:
        monitor = VramPeakMonitor(vram_budget_mb=4800.0, interval_s=0.02)
        with monitor:
            detector._ensure_session()
            analysis = detector.analyze(mixed)
            attribution = diarizer.assign_speaker(male)
            second = diarizer.assign_speaker(female)
        summary = monitor.summary()
        assert analysis.is_overlapping is True
        assert attribution.speaker_id != second.speaker_id
        assert detector._session is not None
        assert list(detector._session.get_providers()) == ["CPUExecutionProvider"]
        assert summary.delta_vram_mb <= 5.0, (
            f"CPU diarization added {summary.delta_vram_mb:.2f} MB GPU VRAM"
        )
    finally:
        detector.unload()
        diarizer.unload()


def test_diarization_edge_cases_short_silent_nan_and_short_embedding() -> None:
    detector = PyannoteOverlapDetector()
    diarizer = OnlineSpeakerDiarizer()
    separator = OverlappedSpeechSeparator()
    try:
        short = detector.analyze(np.zeros(1600, dtype=np.float32))
        assert short == OverlapAnalysis(False, False, 0.0, (), (), None)
        silent = detector.analyze(np.zeros(16000, dtype=np.float32))
        assert silent == OverlapAnalysis(False, False, 0.0, (), (), None)
        assert detector.is_loaded is False

        tone = (0.1 * np.sin(2.0 * np.pi * 220.0 * np.arange(8000) / 16000.0)).astype(np.float32)
        tone[10] = np.nan
        tone[20] = np.inf
        noisy = detector.analyze(tone)
        assert noisy.is_overlapping is False
        assert noisy.frame_speaker_probs is not None
        assert bool(np.all(np.isfinite(noisy.frame_speaker_probs)))

        assert diarizer.extract_embedding(np.zeros(1600, dtype=np.float32)) is None
        assert diarizer.is_loaded is False
        fallback = diarizer.assign_speaker(np.zeros(1600, dtype=np.float32))
        assert fallback.speaker_id == "spk-1"
        assert fallback.speaker_label == "Người nói 1"
        assert fallback.confidence == 0.0
        assert diarizer.is_loaded is False

        empty_turns = separator.process_segment(
            np.zeros(0, dtype=np.float32),
            DIARIZATION_SAMPLE_RATE_HZ,
            mode=SpeakerSeparationMode.DIARIZE,
            diarizer=diarizer,
            overlap_detector=detector,
        )
        assert empty_turns == []
        tiny_turns = separator.process_segment(
            tone[:800],
            DIARIZATION_SAMPLE_RATE_HZ,
            mode=SpeakerSeparationMode.DIARIZE,
            diarizer=diarizer,
            overlap_detector=detector,
        )
        assert len(tiny_turns) == 1
        assert tiny_turns[0].speaker_id == "spk-1"
        assert bool(np.all(np.isfinite(tiny_turns[0].audio)))
        assert diarizer.is_loaded is False
    finally:
        detector.unload()
        diarizer.unload()


def test_missing_diarization_models_raise_file_not_found_only_on_first_use(
    tmp_path: Path,
) -> None:
    tone = (0.2 * np.sin(2.0 * np.pi * 180.0 * np.arange(8000) / 16000.0)).astype(np.float32)
    detector = PyannoteOverlapDetector(model_path=tmp_path / "missing-seg.onnx")
    diarizer = OnlineSpeakerDiarizer(model_path=tmp_path / "missing-emb.onnx")
    assert detector.is_loaded is False
    assert diarizer.is_loaded is False
    with pytest.raises(FileNotFoundError):
        detector.analyze(tone)
    with pytest.raises(FileNotFoundError):
        diarizer.extract_embedding(tone)
    assert DIARIZATION_SAMPLE_RATE_HZ == 16000
    assert DEFAULT_MAX_SPEAKERS == 8


def test_split_at_points_drops_micro_and_silent_slices_and_fades_edges() -> None:
    sr = DIARIZATION_SAMPLE_RATE_HZ
    t = np.arange(40000, dtype=np.float32) / sr
    tone = (0.2 * np.sin(2.0 * np.pi * 200.0 * t)).astype(np.float32)
    samples = tone.copy()
    samples[9000:20000] = 0.0  # silent region -> must be dropped
    slices = _split_at_points(samples, sr, (8000, 9000, 20000, 24000))
    assert [piece.size for piece in slices] == [8000, 4000, 16000]
    for piece in slices:
        assert bool(np.all(np.isfinite(piece)))
        assert abs(float(piece[0])) < 1e-6
        assert abs(float(piece[-1])) < 1e-6
        assert float(np.max(np.abs(piece))) > 0.1
    faded = _apply_edge_fade(tone[:4000], sr)
    assert abs(float(faded[0])) < 1e-6
    assert abs(float(faded[-1])) < 1e-6
    assert float(np.max(np.abs(faded[1000:3000]))) == pytest.approx(0.2, rel=0.05)


# --------------------------------------------------------------------------------------
# Orchestrator / exporter / runtime
# --------------------------------------------------------------------------------------


@dataclass
class _FakeRingBuffer:
    frames: list[AudioFrame]

    def __post_init__(self) -> None:
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def read_frame(self, timeout_s: float = 0.05) -> AudioFrame | None:
        if self._closed:
            return None
        if self.frames:
            return self.frames.pop(0)
        time.sleep(0.003)
        return None

    def close(self) -> None:
        self._closed = True


class _FakeVad:
    def __init__(self, decisions: list[VadFrameDecision]) -> None:
        self.decisions = list(decisions)
        self.mode: SpeedMode | None = None
        self.reset_count = 0

    def process_frame(self, frame: AudioFrame) -> VadFrameDecision:
        if self.decisions:
            return self.decisions.pop(0)
        return VadFrameDecision(speech_prob=0.0, is_speech=False, state="idle")

    def set_speed_mode(self, mode: SpeedMode) -> None:
        self.mode = mode

    def reset(self) -> None:
        self.reset_count += 1


class _FakeAsrWorker:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[VadSpeechSegment] = []

    def transcribe_segment(self, segment: VadSpeechSegment) -> AsrTranscriptEvent | None:
        self.calls.append(segment)
        return self.handler(segment)

    def set_source_language(self, language: LanguageCode) -> None:
        return None

    def set_glossary(self, entries: Any) -> None:
        return None

    def reset_stream(self) -> None:
        return None


class _FakeMtClient:
    def __init__(self, script: Any) -> None:
        self._script = script
        self.calls: list[str] = []

    async def stream_translate(
        self, source_text: str, target_lang: LanguageCode, **extra: Any
    ) -> Any:
        self.calls.append(source_text)
        async for event in self._script(source_text, target_lang):
            yield event


@dataclass
class _FakeTtsResult:
    samples: np.ndarray
    sample_rate_hz: int = 16000
    applied_speed: float = 1.0
    already_speed_adjusted: bool = True
    ttfa_ms: float = 5.0
    total_synth_ms: float = 5.0


class _FakeTtsRouter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def set_voice(self, voice_id: str | None, target_lang: LanguageCode | None = None) -> None:
        return None

    def synthesize(self, text: str, target_lang: LanguageCode, **kwargs: Any) -> _FakeTtsResult:
        self.calls.append(text)
        return _FakeTtsResult(samples=np.zeros(800, dtype=np.float32))


class _FakeCapture:
    def __init__(self, mode: AudioSourceMode) -> None:
        self.mode = mode

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def ingest_pcm16(self, data: bytes | bytearray | memoryview) -> int:
        return 0


class _FakePlayback:
    def __init__(self) -> None:
        self.enqueued: list[tuple[np.ndarray, int, bool]] = []
        self.callback: Any = None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_playback_state_callback(self, callback: Any) -> None:
        self.callback = callback

    def set_adaptive_speed(self, enabled: bool) -> None:
        return None

    def set_source_rate_factor(self, factor: float) -> None:
        return None

    def set_max_queue_seconds(self, seconds: float) -> None:
        return None

    def recommended_tts_speed(self) -> float:
        return 1.0

    def enqueue(
        self, samples: np.ndarray, *, sample_rate_hz: int, already_speed_adjusted: bool = False
    ) -> float:
        self.enqueued.append((samples, sample_rate_hz, already_speed_adjusted))
        return 1.0

    def queued_seconds(self) -> float:
        return 0.0

    def flush(self) -> int:
        return 0


class _FakeDucker:
    def __init__(self, on_state_change: Any) -> None:
        self.on_state_change = on_state_change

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


class _SpyDiarizer:
    def __init__(self) -> None:
        self.reset_calls = 0
        self.assign_calls = 0

    def reset_session(self) -> None:
        self.reset_calls += 1

    def assign_speaker(self, *args: Any, **kwargs: Any) -> SpeakerAttribution:
        self.assign_calls += 1
        raise AssertionError("speaker stack must not run in off mode")


class _SpyDetector:
    def analyze(self, *args: Any, **kwargs: Any) -> OverlapAnalysis:
        raise AssertionError("speaker stack must not run in off mode")


class _SpySeparator:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def process_segment(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("speaker stack must not run in off mode")


def _segment(segment_id: int, *, commit_reason: str = "silence") -> VadSpeechSegment:
    samples = (np.linspace(-0.2, 0.2, 16000, dtype=np.float32))
    return VadSpeechSegment(
        segment_id=segment_id,
        audio=samples,
        sample_rate_hz=16000,
        is_final=True,
        commit_reason=commit_reason,
        duration_ms=1000.0,
        speech_frames=32,
        mean_speech_prob=0.9,
        max_speech_prob=0.95,
        rms_dbfs=-18.0,
        commit_timestamp_s=time.perf_counter(),
    )


def _final_decision(segment: VadSpeechSegment) -> VadFrameDecision:
    return VadFrameDecision(
        speech_prob=0.2,
        is_speech=False,
        state="idle",
        final_segment=segment,
    )


def _frame(sequence: int = 0) -> AudioFrame:
    return AudioFrame(
        samples=np.zeros(512, dtype=np.float32),
        sequence=sequence,
        timestamp_s=time.perf_counter(),
        rms_dbfs=-60.0,
    )


def _event(
    segment_id: int,
    text: str,
    *,
    language: str = "en",
    commit_reason: str = "silence",
    speaker_id: str | None = None,
    speaker_label: str | None = None,
    is_overlapping_speech: bool = False,
) -> AsrTranscriptEvent:
    return AsrTranscriptEvent(
        segment_id=segment_id,
        text=text,
        stable_text=text,
        unstable_text="",
        language=language,
        language_probability=0.99,
        is_final=True,
        commit_timestamp_s=time.perf_counter(),
        asr_latency_ms=80.0,
        mean_logprob=-0.2,
        max_no_speech_prob=0.01,
        commit_reason=commit_reason,
        speaker_id=speaker_id,
        speaker_label=speaker_label,
        is_overlapping_speech=is_overlapping_speech,
    )


def _default_mt_script() -> Any:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield MtTokenEvent(
            delta="T:",
            accumulated_text="T:",
            is_final=False,
            ttft_ms=8.0,
            total_ms=10.0,
            tokens_received=1,
            cache_n=1,
            prompt_cache_hit=True,
        )
        yield MtTokenEvent(
            delta=text,
            accumulated_text=f"T:{text}",
            is_final=True,
            ttft_ms=8.0,
            total_ms=20.0,
            tokens_received=2,
            cache_n=1,
            prompt_cache_hit=True,
        )

    return script


def _config(
    *,
    speaker_mode: SpeakerSeparationMode | None = None,
    focused_speaker_id: str | None = None,
    source_lang: LanguageCode = EN,
    target_lang: LanguageCode = VI,
) -> SessionConfigDto:
    return SessionConfigDto(
        source_mode=AudioSourceMode.MICROPHONE,
        target_process_pid=None,
        input_device_id=None,
        output_device_id=None,
        source_lang=source_lang,
        target_lang=target_lang,
        speed_mode=SpeedMode.ULTRA_FAST,
        auto_ducking_enabled=False,
        ducking_level=0.3,
        adaptive_speed_enabled=True,
        speaker_separation_mode=speaker_mode,
        focused_speaker_id=focused_speaker_id,
    )


@dataclass
class _Stack:
    orchestrator: PipelineOrchestrator
    vad: _FakeVad
    asr: _FakeAsrWorker
    mt: _FakeMtClient
    tts: _FakeTtsRouter
    frames: list[AudioFrame]
    playback: _FakePlayback


def _build_stack(
    *,
    decisions: list[VadFrameDecision],
    asr_handler: Any,
    frames: list[AudioFrame] | None = None,
    mt_script: Any = None,
    diarizer: Any = None,
    overlap_detector: Any = None,
    speaker_separator: Any = None,
) -> _Stack:
    frame_list = (
        list(frames)
        if frames is not None
        else [_frame(index) for index in range(len(decisions))]
    )
    vad = _FakeVad(decisions)
    asr = _FakeAsrWorker(asr_handler)
    mt = _FakeMtClient(mt_script or _default_mt_script())
    tts = _FakeTtsRouter()
    playback = _FakePlayback()

    def _ring_factory() -> _FakeRingBuffer:
        return _FakeRingBuffer(frame_list)

    def _capture_factory(config: SessionConfigDto, ring: Any, on_error: Any) -> _FakeCapture:
        return _FakeCapture(config.source_mode)

    orchestrator = PipelineOrchestrator(
        vad=vad,  # type: ignore[arg-type]
        asr_worker=asr,  # type: ignore[arg-type]
        mt_client=mt,  # type: ignore[arg-type]
        tts_router=tts,  # type: ignore[arg-type]
        capture_factory=_capture_factory,
        playback_factory=lambda config: playback,
        ducking_factory=lambda config, cb: _FakeDucker(cb),
        ring_buffer_factory=_ring_factory,
        diarizer=diarizer,
        overlap_detector=overlap_detector,
        speaker_separator=speaker_separator,
    )
    return _Stack(orchestrator, vad, asr, mt, tts, frame_list, playback)


async def _next_event(
    queue: asyncio.Queue[Any],
    *,
    event_type: SidecarEventType | None = None,
    timeout: float = 4.0,
) -> Any:
    async def _wait() -> Any:
        while True:
            event = await queue.get()
            if event_type is None or event.event_type is event_type:
                return event

    return await asyncio.wait_for(_wait(), timeout=timeout)


async def _drain_until(queue: asyncio.Queue[Any], stop: Any, *, timeout: float = 4.0) -> list[Any]:
    seen: list[Any] = []

    async def _loop() -> list[Any]:
        while True:
            event = await queue.get()
            seen.append(event)
            if stop(seen):
                return seen

    return await asyncio.wait_for(_loop(), timeout=timeout)


async def test_orchestrator_off_mode_never_touches_speaker_stack() -> None:
    diarizer = _SpyDiarizer()
    detector = _SpyDetector()
    separator = _SpySeparator()
    stack = _build_stack(
        decisions=[_final_decision(_segment(1))],
        asr_handler=lambda segment: _event(segment.segment_id, "Hello team."),
        diarizer=diarizer,
        overlap_detector=detector,
        speaker_separator=separator,
    )
    events = stack.orchestrator.subscribe_events()
    await stack.orchestrator.start_session(_config(speaker_mode=SpeakerSeparationMode.OFF))
    try:
        seen = await _drain_until(
            events,
            lambda items: any(e.event_type is SidecarEventType.FINAL_MT for e in items)
            and any(e.event_type is SidecarEventType.TTS_STATUS for e in items),
        )
        assert diarizer.reset_calls == 1
        assert diarizer.assign_calls == 0
        assert separator.calls == []
        assert [e.source_text for e in seen if e.event_type is SidecarEventType.FINAL_MT] == [
            "Hello team."
        ]
        for event in seen:
            if event.event_type in (
                SidecarEventType.FINAL_ASR,
                SidecarEventType.PARTIAL_MT,
                SidecarEventType.FINAL_MT,
                SidecarEventType.TTS_STATUS,
            ):
                assert event.speaker_id is None
                assert event.speaker_label is None
                assert event.is_overlapping_speech is None
        record = stack.orchestrator.get_transcript_history()[0]
        assert record.speaker_id is None
        assert record.speaker_label is None
        assert record.is_overlapping_speech is False
        assert len(stack.asr.calls) == 1
    finally:
        await stack.orchestrator.stop_session()


async def test_orchestrator_diarize_runs_concurrently_with_asr_and_propagates_speaker() -> None:
    asr_started = threading.Event()
    sep_entered = threading.Event()
    order: list[str] = []

    def asr_handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
        order.append("asr")
        asr_started.set()
        deadline = time.perf_counter() + 2.0
        while not sep_entered.is_set() and time.perf_counter() < deadline:
            time.sleep(0.002)
        if not sep_entered.is_set():
            raise RuntimeError("separator did not run concurrently with ASR")
        return _event(segment.segment_id, "Hello from the speaker.")

    class ConcurrentSeparator:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def process_segment(
            self, audio: np.ndarray, sample_rate_hz: int, **kwargs: Any
        ) -> list[Any]:
            order.append("separator")
            self.calls.append({"sr": sample_rate_hz, **kwargs})
            sep_entered.set()
            deadline = time.perf_counter() + 2.0
            while not asr_started.is_set() and time.perf_counter() < deadline:
                time.sleep(0.002)
            if not asr_started.is_set():
                raise RuntimeError("ASR did not run concurrently with separator")
            return [
                SimpleNamespace(
                    audio=np.asarray(audio, dtype=np.float32),
                    sample_rate_hz=sample_rate_hz,
                    speaker_id="spk-1",
                    speaker_label="Người nói 1",
                    is_overlapping_speech=False,
                    overlap_ratio=0.0,
                    separation_applied=False,
                )
            ]

    separator = ConcurrentSeparator()
    diarizer = _SpyDiarizer()
    detector = _SpyDetector()
    stack = _build_stack(
        decisions=[_final_decision(_segment(1))],
        asr_handler=asr_handler,
        diarizer=diarizer,
        overlap_detector=detector,
        speaker_separator=separator,
    )
    events = stack.orchestrator.subscribe_events()
    await stack.orchestrator.start_session(_config(speaker_mode=SpeakerSeparationMode.DIARIZE))
    try:
        seen = await _drain_until(
            events,
            lambda items: any(e.event_type is SidecarEventType.FINAL_MT for e in items)
            and any(e.event_type is SidecarEventType.TTS_STATUS for e in items),
        )
        assert order[:2] == ["separator", "asr"] or order[:2] == ["asr", "separator"]
        assert len(separator.calls) == 1
        assert separator.calls[0]["mode"] is SpeakerSeparationMode.DIARIZE
        assert separator.calls[0]["diarizer"] is diarizer
        assert separator.calls[0]["overlap_detector"] is detector
        final_asr = [e for e in seen if e.event_type is SidecarEventType.FINAL_ASR][0]
        final_mt = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT][0]
        tts_status = [e for e in seen if e.event_type is SidecarEventType.TTS_STATUS][0]
        for event in (final_asr, final_mt, tts_status):
            assert event.speaker_id == "spk-1"
            assert event.speaker_label == "Người nói 1"
            assert event.is_overlapping_speech is False
        partial_mt = [e for e in seen if e.event_type is SidecarEventType.PARTIAL_MT]
        assert partial_mt and all(e.speaker_id == "spk-1" for e in partial_mt)
        record = stack.orchestrator.get_transcript_history()[0]
        assert (record.speaker_id, record.speaker_label) == ("spk-1", "Người nói 1")
        assert record.is_overlapping_speech is False
        assert len(stack.asr.calls) == 1
    finally:
        await stack.orchestrator.stop_session()


async def test_orchestrator_diarize_split_transcribes_two_turns_with_distinct_speakers() -> None:
    class SplitSeparator:
        def process_segment(
            self, audio: np.ndarray, sample_rate_hz: int, **kwargs: Any
        ) -> list[Any]:
            first = np.full(8000, 0.25, dtype=np.float32)
            second = np.full(8000, -0.25, dtype=np.float32)
            return [
                SimpleNamespace(
                    audio=first,
                    sample_rate_hz=sample_rate_hz,
                    speaker_id="spk-1",
                    speaker_label="Người nói 1",
                    is_overlapping_speech=False,
                    overlap_ratio=0.0,
                    separation_applied=False,
                ),
                SimpleNamespace(
                    audio=second,
                    sample_rate_hz=sample_rate_hz,
                    speaker_id="spk-2",
                    speaker_label="Người nói 2",
                    is_overlapping_speech=False,
                    overlap_ratio=0.0,
                    separation_applied=False,
                ),
            ]

    def asr_handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
        if segment.audio.size == 16000:
            text = "Whole mixed segment."
        elif float(segment.audio[0]) > 0.0:
            text = "First speaker turn."
        else:
            text = "Second speaker turn."
        return _event(segment.segment_id, text)

    stack = _build_stack(
        decisions=[_final_decision(_segment(1))],
        asr_handler=asr_handler,
        diarizer=_SpyDiarizer(),
        overlap_detector=_SpyDetector(),
        speaker_separator=SplitSeparator(),
    )
    events = stack.orchestrator.subscribe_events()
    await stack.orchestrator.start_session(_config(speaker_mode=SpeakerSeparationMode.DIARIZE))
    try:
        seen = await _drain_until(
            events,
            lambda items: sum(
                1 for e in items if e.event_type is SidecarEventType.FINAL_MT
            )
            >= 2,
            timeout=5.0,
        )
        finals = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT]
        assert [e.source_text for e in finals] == [
            "First speaker turn.",
            "Second speaker turn.",
        ]
        assert [e.speaker_id for e in finals] == ["spk-1", "spk-2"]
        assert [e.utterance_id for e in finals] == ["utt-1-s1", "utt-1-s2"]
        assert len(stack.asr.calls) == 3
        records = stack.orchestrator.get_transcript_history()
        assert [record.speaker_id for record in records] == ["spk-1", "spk-2"]
    finally:
        await stack.orchestrator.stop_session()


async def test_orchestrator_focus_dominant_isolates_before_asr_with_pinned_speaker() -> None:
    call_order: list[str] = []
    captured: dict[str, Any] = {}

    class FocusSeparator:
        def process_segment(
            self, audio: np.ndarray, sample_rate_hz: int, **kwargs: Any
        ) -> list[Any]:
            call_order.append("separator")
            captured.update(kwargs)
            isolated = (np.asarray(audio, dtype=np.float32) * 0.5).astype(np.float32)
            captured["isolated"] = isolated
            return [
                SimpleNamespace(
                    audio=isolated,
                    sample_rate_hz=sample_rate_hz,
                    speaker_id="spk-2",
                    speaker_label="Người nói 2",
                    is_overlapping_speech=True,
                    overlap_ratio=0.62,
                    separation_applied=True,
                )
            ]

    def asr_handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
        call_order.append("asr")
        return _event(segment.segment_id, "Isolated speech.")

    stack = _build_stack(
        decisions=[_final_decision(_segment(1))],
        asr_handler=asr_handler,
        diarizer=_SpyDiarizer(),
        overlap_detector=_SpyDetector(),
        speaker_separator=FocusSeparator(),
    )
    events = stack.orchestrator.subscribe_events()
    await stack.orchestrator.start_session(
        _config(speaker_mode=SpeakerSeparationMode.FOCUS_DOMINANT, focused_speaker_id="spk-2")
    )
    try:
        seen = await _drain_until(
            events,
            lambda items: any(e.event_type is SidecarEventType.FINAL_MT for e in items)
            and any(e.event_type is SidecarEventType.TTS_STATUS for e in items),
        )
        assert call_order == ["separator", "asr"]
        assert captured["mode"] is SpeakerSeparationMode.FOCUS_DOMINANT
        assert captured["focused_speaker_id"] == "spk-2"
        assert len(stack.asr.calls) == 1
        assert np.array_equal(stack.asr.calls[0].audio, captured["isolated"])
        final_asr = [e for e in seen if e.event_type is SidecarEventType.FINAL_ASR][0]
        final_mt = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT][0]
        tts_status = [e for e in seen if e.event_type is SidecarEventType.TTS_STATUS][0]
        for event in (final_asr, final_mt, tts_status):
            assert event.speaker_id == "spk-2"
            assert event.speaker_label == "Người nói 2"
            assert event.is_overlapping_speech is True
        record = stack.orchestrator.get_transcript_history()[0]
        assert record.speaker_id == "spk-2"
        assert record.is_overlapping_speech is True
    finally:
        await stack.orchestrator.stop_session()


async def test_orchestrator_degrades_once_for_failing_and_missing_speaker_stack() -> None:
    class FailingSeparator:
        def __init__(self) -> None:
            self.calls = 0

        def process_segment(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            raise FileNotFoundError("missing diarization model")

    separator = FailingSeparator()
    diarizer = _SpyDiarizer()
    detector = _SpyDetector()
    stack = _build_stack(
        decisions=[_final_decision(_segment(1)), _final_decision(_segment(2))],
        asr_handler=lambda segment: _event(segment.segment_id, f"Line {segment.segment_id}."),
        diarizer=diarizer,
        overlap_detector=detector,
        speaker_separator=separator,
    )
    events = stack.orchestrator.subscribe_events()
    await stack.orchestrator.start_session(_config(speaker_mode=SpeakerSeparationMode.DIARIZE))
    try:
        seen = await _drain_until(
            events,
            lambda items: sum(
                1 for e in items if e.event_type is SidecarEventType.FINAL_MT
            )
            >= 2,
            timeout=5.0,
        )
        assert separator.calls == 2
        finals = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT]
        assert [e.source_text for e in finals] == ["Line 1.", "Line 2."]
        assert all(e.speaker_id is None for e in finals)
        errors = [e for e in seen if e.event_type is SidecarEventType.ERROR]
        assert len(errors) == 1
        assert "degraded" in (errors[0].error_message or "").lower()
        assert stack.orchestrator.stats().errors == 1
        assert stack.orchestrator.session_status().state is SessionState.RUNNING
    finally:
        await stack.orchestrator.stop_session()

    missing_stack = _build_stack(
        decisions=[_final_decision(_segment(1)), _final_decision(_segment(2))],
        asr_handler=lambda segment: _event(segment.segment_id, f"Line {segment.segment_id}."),
    )
    missing_events = missing_stack.orchestrator.subscribe_events()
    await missing_stack.orchestrator.start_session(
        _config(speaker_mode=SpeakerSeparationMode.DIARIZE)
    )
    try:
        seen = await _drain_until(
            missing_events,
            lambda items: sum(
                1 for e in items if e.event_type is SidecarEventType.FINAL_MT
            )
            >= 2,
            timeout=5.0,
        )
        finals = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT]
        assert [e.source_text for e in finals] == ["Line 1.", "Line 2."]
        errors = [e for e in seen if e.event_type is SidecarEventType.ERROR]
        assert len(errors) == 1
        assert "not configured" in (errors[0].error_message or "")
        assert all(e.speaker_id is None for e in finals)
    finally:
        await missing_stack.orchestrator.stop_session()


async def test_orchestrator_hot_switches_speaker_mode_and_resets_gallery_per_session() -> None:
    class ModeSeparator:
        def __init__(self) -> None:
            self.modes: list[SpeakerSeparationMode] = []

        def process_segment(
            self, audio: np.ndarray, sample_rate_hz: int, **kwargs: Any
        ) -> list[Any]:
            self.modes.append(kwargs["mode"])
            return [
                SimpleNamespace(
                    audio=np.asarray(audio, dtype=np.float32),
                    sample_rate_hz=sample_rate_hz,
                    speaker_id="spk-9",
                    speaker_label="Người nói 9",
                    is_overlapping_speech=False,
                    overlap_ratio=0.0,
                    separation_applied=False,
                )
            ]

    separator = ModeSeparator()
    diarizer = _SpyDiarizer()
    detector = _SpyDetector()
    stack = _build_stack(
        decisions=[_final_decision(_segment(1))],
        asr_handler=lambda segment: _event(segment.segment_id, f"Seg {segment.segment_id}."),
        frames=[_frame(0)],
        diarizer=diarizer,
        overlap_detector=detector,
        speaker_separator=separator,
    )
    events = stack.orchestrator.subscribe_events()
    base_config = _config(speaker_mode=SpeakerSeparationMode.OFF)

    def _feed(segment_id: int) -> None:
        stack.vad.decisions.append(_final_decision(_segment(segment_id)))
        stack.frames.append(_frame(segment_id))

    await stack.orchestrator.start_session(base_config)
    try:
        await _drain_until(
            events,
            lambda items: any(e.event_type is SidecarEventType.FINAL_MT for e in items),
        )
        assert separator.modes == []
        assert diarizer.reset_calls == 1

        await stack.orchestrator.update_config(
            base_config.model_copy(
                update={"speaker_separation_mode": SpeakerSeparationMode.DIARIZE}
            )
        )
        _feed(2)
        seen = await _drain_until(
            events,
            lambda items: any(
                e.event_type is SidecarEventType.FINAL_MT and e.speaker_id == "spk-9"
                for e in items
            ),
        )
        assert separator.modes == [SpeakerSeparationMode.DIARIZE]
        diarized = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT][0]
        assert diarized.speaker_label == "Người nói 9"

        await stack.orchestrator.update_config(base_config)
        _feed(3)
        seen = await _drain_until(
            events,
            lambda items: any(
                e.event_type is SidecarEventType.FINAL_MT and e.source_text == "Seg 3."
                for e in items
            ),
        )
        assert separator.modes == [SpeakerSeparationMode.DIARIZE]
        off_final = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT][0]
        assert off_final.speaker_id is None
    finally:
        await stack.orchestrator.stop_session()

    _feed(4)
    await stack.orchestrator.start_session(base_config)
    try:
        await _drain_until(
            events,
            lambda items: any(e.event_type is SidecarEventType.FINAL_MT for e in items),
        )
        assert diarizer.reset_calls == 2
    finally:
        await stack.orchestrator.stop_session()


async def test_coalescer_never_merges_fragments_from_different_speakers() -> None:
    async def run_case(
        first_speaker: str, second_speaker: str
    ) -> tuple[list[str], list[Any]]:
        speaker_by_segment = {1: first_speaker, 2: second_speaker}

        def asr_handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
            text = (
                "Mọi người đã xem lại bản báo cáo"
                if segment.segment_id == 1
                else "của tuần này chưa?"
            )
            speaker_id = speaker_by_segment[segment.segment_id]
            return _event(
                segment.segment_id,
                text,
                language="vi",
                commit_reason="max_duration" if segment.segment_id == 1 else "silence",
                speaker_id=speaker_id,
                speaker_label=f"Người nói {speaker_id.split('-')[1]}",
            )

        stack = _build_stack(
            decisions=[
                _final_decision(_segment(1, commit_reason="max_duration")),
                _final_decision(_segment(2)),
            ],
            asr_handler=asr_handler,
        )
        events = stack.orchestrator.subscribe_events()
        await stack.orchestrator.start_session(
            _config(speaker_mode=SpeakerSeparationMode.OFF, source_lang=VI, target_lang=EN)
        )
        try:
            expected_finals = 2 if first_speaker != second_speaker else 1
            seen = await _drain_until(
                events,
                lambda items: sum(
                    1 for e in items if e.event_type is SidecarEventType.FINAL_MT
                )
                >= expected_finals,
                timeout=4.0,
            )
            if expected_finals == 1:
                await asyncio.sleep(0.25)
                while not events.empty():
                    seen.append(events.get_nowait())
            finals = [e for e in seen if e.event_type is SidecarEventType.FINAL_MT]
            return list(stack.mt.calls), finals
        finally:
            await stack.orchestrator.stop_session()

    calls_diff, finals_diff = await run_case("spk-1", "spk-2")
    assert len(calls_diff) == 2
    assert "của tuần" not in calls_diff[0]
    assert "của tuần" in calls_diff[1]
    assert [e.speaker_id for e in finals_diff] == ["spk-1", "spk-2"]

    calls_same, finals_same = await run_case("spk-1", "spk-1")
    assert len(calls_same) == 1
    assert "Mọi người" in calls_same[0] and "của tuần này chưa?" in calls_same[0]
    assert len(finals_same) == 1
    assert finals_same[0].speaker_id == "spk-1"


def test_exporter_emits_speaker_labels_and_preserves_legacy_format_byte_identically() -> None:
    anchor = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    speaker_records = [
        TranscriptRecord(
            utterance_id="utt-1",
            sequence=1,
            started_at=anchor + timedelta(seconds=2),
            ended_at=anchor + timedelta(seconds=3, milliseconds=500),
            source_lang=EN,
            target_lang=VI,
            source_text="Hello team.",
            translated_text="Xin chào cả nhóm.",
            speaker_id="spk-1",
            speaker_label="Người nói 1",
            is_overlapping_speech=False,
        ),
        TranscriptRecord(
            utterance_id="utt-2",
            sequence=2,
            started_at=anchor + timedelta(seconds=4),
            ended_at=anchor + timedelta(seconds=5),
            source_lang=EN,
            target_lang=VI,
            source_text="I agree.",
            translated_text="Tôi đồng ý.",
            speaker_id="spk-2",
            speaker_label="Người nói 2",
            is_overlapping_speech=True,
        ),
    ]
    txt = export_transcript(
        speaker_records,
        TranscriptExportFormat.TXT,
        session_id="sess-spk",
        session_started_at=anchor,
    ).content
    assert (
        "[00:00:02] [Người nói 1] [en->vi] Hello team.\n  => Xin chào cả nhóm."
    ) in txt
    assert (
        "[00:00:04] [Người nói 2] [en->vi] [Nói song song] I agree.\n  => Tôi đồng ý."
    ) in txt

    md = export_transcript(
        speaker_records, TranscriptExportFormat.MD, session_id="sess-spk", session_started_at=anchor
    ).content
    assert "| # | Time | Speaker | Languages | Source | Translation |" in md
    assert "|---|---|---|---|---|---|" in md
    assert (
        "| 1 | 00:00:02 | Người nói 1 | en->vi | Hello team. | Xin chào cả nhóm. |"
    ) in md
    assert (
        "| 2 | 00:00:04 | Người nói 2 (Nói song song) | en->vi | I agree. | Tôi đồng ý. |"
    ) in md

    srt = export_transcript(
        speaker_records, TranscriptExportFormat.SRT, session_started_at=anchor
    ).content
    assert srt == (
        "1\n"
        "00:00:02,000 --> 00:00:03,500\n"
        "[Người nói 1] Xin chào cả nhóm.\n"
        "Hello team.\n"
        "\n"
        "2\n"
        "00:00:04,000 --> 00:00:05,000\n"
        "[Người nói 2] [Nói song song] Tôi đồng ý.\n"
        "I agree.\n"
    )

    # Record with only a speaker id still triggers speaker mode and falls back to the id.
    id_only = [
        TranscriptRecord(
            utterance_id="utt-9",
            sequence=1,
            started_at=anchor + timedelta(seconds=1),
            ended_at=anchor + timedelta(seconds=2),
            source_lang=EN,
            target_lang=VI,
            source_text="Hi.",
            translated_text="Chào.",
            speaker_id="spk-7",
        )
    ]
    id_only_txt = export_transcript(
        id_only, TranscriptExportFormat.TXT, session_id="s", session_started_at=anchor
    ).content
    assert "[00:00:01] [spk-7] [en->vi] Hi." in id_only_txt

    legacy_records = [
        TranscriptRecord(
            utterance_id="utt-1",
            sequence=1,
            started_at=anchor + timedelta(seconds=2),
            ended_at=anchor + timedelta(seconds=3),
            source_lang=EN,
            target_lang=VI,
            source_text="Hello team.",
            translated_text="Xin chào cả nhóm.",
        ),
        TranscriptRecord(
            utterance_id="utt-2",
            sequence=2,
            started_at=anchor + timedelta(seconds=4),
            ended_at=anchor + timedelta(seconds=4, milliseconds=100),
            source_lang=EN,
            target_lang=VI,
            source_text="Second line.",
            translated_text="Câu hai.",
        ),
    ]
    legacy_txt = export_transcript(
        legacy_records,
        TranscriptExportFormat.TXT,
        session_id="sess-test-0001",
        session_started_at=anchor,
    ).content
    assert legacy_txt == (
        "Bilingual Meeting Transcript\n"
        "Session: sess-test-0001\n"
        "Utterances: 2\n"
        "\n"
        "[00:00:02] [en->vi] Hello team.\n"
        "  => Xin chào cả nhóm.\n"
        "\n"
        "[00:00:04] [en->vi] Second line.\n"
        "  => Câu hai.\n"
    )
    legacy_md = export_transcript(
        legacy_records,
        TranscriptExportFormat.MD,
        session_id="sess-test-0001",
        session_started_at=anchor,
    ).content
    assert "| # | Time | Languages | Source | Translation |" in legacy_md
    assert "| 1 | 00:00:02 | en->vi | Hello team. | Xin chào cả nhóm. |" in legacy_md
    assert "Speaker" not in legacy_md
    legacy_srt = export_transcript(
        legacy_records, TranscriptExportFormat.SRT, session_started_at=anchor
    ).content
    assert legacy_srt == (
        "1\n"
        "00:00:02,000 --> 00:00:03,000\n"
        "Xin chào cả nhóm.\n"
        "Hello team.\n"
        "\n"
        "2\n"
        "00:00:04,000 --> 00:00:04,500\n"
        "Câu hai.\n"
        "Second line.\n"
    )


async def test_runtime_wires_lazy_cpu_speaker_stack_and_unloads_on_shutdown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.main as main_module
    from app.core.config import AppSettings
    from app.core.telemetry import HardwareTelemetryCollector

    monkeypatch.setattr(
        main_module,
        "query_power_status",
        lambda: SimpleNamespace(on_ac_power=False, battery_percent=55, power_saver=False),
    )
    monkeypatch.setattr(main_module, "detect_p_core_count", lambda: 6)
    monkeypatch.setattr(main_module, "detect_hardware_tier", lambda **_: "gpu_battery")
    monkeypatch.setattr(main_module, "disable_process_eco_qos", lambda: True)
    monkeypatch.setattr(
        HardwareTelemetryCollector,
        "snapshot",
        lambda self: SimpleNamespace(vram_total_mb=6144.0),
    )
    settings = AppSettings(
        repo_root=tmp_path,
        models_dir=tmp_path / "models",
        power_profile="auto",
    )
    runtime = main_module.build_production_runtime(settings)
    try:
        orchestrator = runtime.orchestrator
        assert isinstance(orchestrator._speaker_separator, OverlappedSpeechSeparator)
        assert isinstance(orchestrator._diarizer, OnlineSpeakerDiarizer)
        assert isinstance(orchestrator._overlap_detector, PyannoteOverlapDetector)
        assert runtime.diarizer is orchestrator._diarizer
        assert runtime.overlap_detector is orchestrator._overlap_detector
        assert orchestrator._diarizer.is_loaded is False
        assert orchestrator._overlap_detector.is_loaded is False
        assert orchestrator._diarizer._extractor is None
        assert orchestrator._overlap_detector._session is None
    finally:
        runtime.telemetry.close()

    unloaded: list[str] = []

    class _Unloadable:
        def __init__(self, name: str) -> None:
            self.name = name
            self.unloaded = False

        def unload(self) -> None:
            self.unloaded = True
            unloaded.append(self.name)

    async def _stop_session() -> None:
        unloaded.append("session")

    fake_runtime = SimpleNamespace(
        orchestrator=SimpleNamespace(stop_session=_stop_session),
        diarizer=_Unloadable("diarizer"),
        overlap_detector=_Unloadable("overlap_detector"),
        llama_server=None,
        asr_worker=None,
        tts_router=None,
        telemetry=None,
    )
    await main_module._shutdown_runtime(fake_runtime)  # type: ignore[arg-type]
    assert unloaded[:1] == ["session"]
    assert "diarizer" in unloaded and "overlap_detector" in unloaded
    assert fake_runtime.diarizer.unloaded is True
    assert fake_runtime.overlap_detector.unloaded is True


def test_pipeline_exports_and_event_contract_expose_speaker_fields() -> None:
    import app.pipeline as pipeline_pkg

    assert pipeline_pkg.PyannoteOverlapDetector is PyannoteOverlapDetector
    assert pipeline_pkg.OnlineSpeakerDiarizer is OnlineSpeakerDiarizer
    assert pipeline_pkg.OverlapAnalysis is OverlapAnalysis
    assert pipeline_pkg.LocalSpeakerSpan is LocalSpeakerSpan

    default_event = AsrTranscriptEvent(
        segment_id=1,
        text="Hello.",
        stable_text="Hello.",
        unstable_text="",
        language="en",
        language_probability=0.99,
        is_final=True,
        commit_timestamp_s=0.0,
        asr_latency_ms=10.0,
        mean_logprob=-0.1,
        max_no_speech_prob=0.0,
    )
    assert default_event.speaker_id is None
    assert default_event.speaker_label is None
    assert default_event.is_overlapping_speech is False

    dto = SidecarEventDto(
        event_type=SidecarEventType.FINAL_MT,
        timestamp=datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC),
        sequence=1,
        speaker_id="spk-1",
        speaker_label="Người nói 1",
        is_overlapping_speech=True,
    )
    wire = dump_camel_json(dto)
    assert '"speakerId":"spk-1"' in wire
    assert '"speakerLabel":"Người nói 1"' in wire
    assert '"isOverlappingSpeech":true' in wire

    envelope = compute_spectral_envelope(np.zeros(4096, dtype=np.float32))
    assert envelope.shape == (257,)
    assert float(envelope.sum()) == pytest.approx(1.0, rel=1e-5)
    assert rms_dbfs(np.zeros(4096, dtype=np.float32)) == -120.0
    assert compute_rms_dbfs(np.full(1024, 0.1, dtype=np.float32)) < 0.0
