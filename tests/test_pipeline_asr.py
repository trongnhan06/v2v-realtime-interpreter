"""Unit, shield-parity, stabilization and live-GPU tests for the ASR layer (P3-T02).

All four hallucination-shield layers, the LocalAgreement-2 tracker, the glossary
bias formatter and the worker's counter/lifecycle contract are exercised with a
scripted backend, so no GPU is needed for the deterministic cases. One live test
loads the real ``faster-whisper large-v3-turbo int8`` weights under
``VramPeakMonitor`` on the RTX 3050 and decodes real Golden clips.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_pipeline_asr.py -v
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

from app.audio.ring_buffer import TARGET_SAMPLE_RATE_HZ, compute_rms_dbfs  # noqa: E402
from app.core.schemas import GlossaryEntryDto, LanguageCode  # noqa: E402
from app.pipeline.asr import (  # noqa: E402
    DEFAULT_ASR_MODEL_DIR,
    FasterWhisperBackend,
    GlossaryBiasFormatter,
    HallucinationShield,
    LocalAgreementTracker,
    RawAsrResult,
    RawAsrSegment,
    StreamingAsrWorker,
)
from app.pipeline.vad import VAD_FRAME_SAMPLES, VadSpeechSegment  # noqa: E402

from benchmarks.harness import (  # noqa: E402
    VramPeakMonitor,
    load_golden_manifest,
    load_wav_pcm16,
)

GOLDEN_DIR = REPO_ROOT / "benchmarks" / "golden_audio"
MANIFEST_PATH = REPO_ROOT / "benchmarks" / "golden_manifest.json"
MODEL_DIR = DEFAULT_ASR_MODEL_DIR
_INT16_SCALE = 32768.0
_FRAMES_PER_640MS = 20


def _make_segment(
    *,
    audio: np.ndarray | None = None,
    rms_dbfs: float = -20.0,
    duration_ms: float = 640.0,
    speech_frames: int = _FRAMES_PER_640MS,
    max_speech_prob: float = 0.95,
    is_final: bool = True,
    segment_id: int = 1,
    commit_timestamp_s: float = 42.5,
) -> VadSpeechSegment:
    if audio is None:
        audio = np.zeros(int(duration_ms * TARGET_SAMPLE_RATE_HZ / 1000.0), dtype=np.float32)
    return VadSpeechSegment(
        segment_id=segment_id,
        audio=np.asarray(audio, dtype=np.float32),
        sample_rate_hz=TARGET_SAMPLE_RATE_HZ,
        is_final=is_final,
        commit_reason="flush" if is_final else "partial",
        duration_ms=duration_ms,
        speech_frames=speech_frames,
        mean_speech_prob=0.80,
        max_speech_prob=max_speech_prob,
        rms_dbfs=rms_dbfs,
        commit_timestamp_s=commit_timestamp_s,
    )


def _make_result(
    text: str,
    *,
    language: str = "en",
    language_probability: float = 0.99,
    avg_logprob: float = -0.2,
    no_speech_prob: float = 0.0,
    compression_ratio: float = 1.0,
) -> RawAsrResult:
    return RawAsrResult(
        segments=(
            RawAsrSegment(
                text=text,
                avg_logprob=avg_logprob,
                no_speech_prob=no_speech_prob,
                compression_ratio=compression_ratio,
            ),
        ),
        language=language,
        language_probability=language_probability,
    )


def _glossary(term: str, source: LanguageCode, target: LanguageCode) -> GlossaryEntryDto:
    return GlossaryEntryDto(
        source_term=term, target_term=term, source_lang=source, target_lang=target
    )


class ScriptedBackend:
    """Engine double: returns scripted results and records every transcribe call."""

    def __init__(self, results: list[RawAsrResult] | None = None) -> None:
        self.results = list(results or [])
        self.calls: list[dict[str, Any]] = []
        self.load_calls = 0
        self.unload_calls = 0
        self._loaded = False
        self.device = "cuda"
        self.compute_type = "int8"

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    def load(self) -> None:
        self.load_calls += 1
        self._loaded = True

    def unload(self) -> None:
        self.unload_calls += 1
        self._loaded = False

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        language: str | None,
        initial_prompt: str | None,
        hotwords: str | None,
    ) -> RawAsrResult:
        self.calls.append(
            {
                "samples": int(np.asarray(audio).size),
                "language": language,
                "initial_prompt": initial_prompt,
                "hotwords": hotwords,
            }
        )
        if not self.results:
            raise AssertionError("ScriptedBackend received an unexpected transcribe call")
        return self.results.pop(0)


def _golden_segment(
    clip_id: str,
    clips: dict[str, Any],
    *,
    segment_id: int = 1,
    commit_timestamp_s: float = 321.25,
) -> VadSpeechSegment:
    clip = clips[clip_id]
    pcm, rate = load_wav_pcm16(clip.wav_path)
    samples = pcm.astype(np.float32) / _INT16_SCALE
    return VadSpeechSegment(
        segment_id=segment_id,
        audio=samples,
        sample_rate_hz=rate,
        is_final=True,
        commit_reason="flush",
        duration_ms=samples.size * 1000.0 / rate,
        speech_frames=max(samples.size // VAD_FRAME_SAMPLES, 1),
        mean_speech_prob=0.90,
        max_speech_prob=0.98,
        rms_dbfs=compute_rms_dbfs(samples),
        commit_timestamp_s=commit_timestamp_s,
    )


def test_layer1_audio_pre_gate() -> None:
    shield = HallucinationShield()
    empty = shield.check_audio_pre_gate(_make_segment(audio=np.empty(0, dtype=np.float32)))
    assert (empty.accepted, empty.rejected_layer, empty.reason) == (False, 1, "empty_audio")
    short = shield.check_audio_pre_gate(_make_segment(duration_ms=100.0))
    assert (short.accepted, short.rejected_layer, short.reason) == (
        False,
        1,
        "segment_too_short",
    )
    quiet = shield.check_audio_pre_gate(_make_segment(rms_dbfs=-60.0))
    assert (quiet.accepted, quiet.rejected_layer, quiet.reason) == (
        False,
        1,
        "segment_too_quiet",
    )
    unsupported = shield.check_audio_pre_gate(
        _make_segment(speech_frames=0, max_speech_prob=0.2)
    )
    assert (unsupported.accepted, unsupported.rejected_layer, unsupported.reason) == (
        False,
        1,
        "no_speech_evidence",
    )
    accepted = shield.check_audio_pre_gate(_make_segment())
    assert accepted.accepted is True
    assert accepted.rejected_layer is None


def test_layer2_confidence_filter() -> None:
    shield = HallucinationShield()
    looping = shield.evaluate_confidence(_make_result("loop", compression_ratio=3.5))
    assert (looping.accepted, looping.rejected_layer) == (False, 2)
    assert looping.reason == "low_confidence_or_no_speech"
    unsure = shield.evaluate_confidence(_make_result("mumble", avg_logprob=-1.2))
    assert unsure.accepted is False
    noisy = shield.evaluate_confidence(
        _make_result("mumble", avg_logprob=-0.7, no_speech_prob=0.8)
    )
    assert noisy.accepted is False
    empty = shield.evaluate_confidence(
        RawAsrResult(segments=(), language="en", language_probability=0.0)
    )
    assert empty.accepted is False

    mixed = RawAsrResult(
        segments=(
            RawAsrSegment("keep this", -0.2, 0.0, 1.1),
            RawAsrSegment("drop this", -0.3, 0.0, 4.0),
            RawAsrSegment("and this", -0.4, 0.1, 1.2),
        ),
        language="en",
        language_probability=0.9,
    )
    verdict = shield.evaluate_confidence(mixed)
    assert verdict.accepted is True
    assert verdict.cleaned_text == "keep this and this"


def test_layer3_repetition_guard() -> None:
    shield = HallucinationShield()
    for text in (
        "the the the the",
        "vâng vâng vâng vâng",
        "we need we need we need we need",
        "谢谢谢谢谢谢",
        "啊啊啊啊啊",
    ):
        verdict = shield.check_repetition(text)
        assert verdict.accepted is False, text
        assert (verdict.rejected_layer, verdict.reason) == (3, "repetition_loop")
    for text in (
        "Thanks for joining the meeting.",
        "Chúng ta bắt đầu cuộc họp nhé.",
        "谢谢大家参加今天的会议。",
        "no no thanks",
    ):
        assert shield.check_repetition(text).accepted is True, text


def test_layer4_hard_phantom_blacklist() -> None:
    shield = HallucinationShield()
    segment = _make_segment()
    for text in (
        "Thanks for watching!",
        "Thank you for watching this demo.",
        "Please subscribe to my channel",
        "字幕由 Amara.org 提供",
        "Hãy đăng ký kênh để không bỏ lỡ video tiếp theo",
        "MBC 뉴스",
    ):
        verdict = shield.check_phantom(
            text, segment, mean_logprob=-0.1, max_no_speech_prob=0.0
        )
        assert verdict.accepted is False, text
        assert (verdict.rejected_layer, verdict.reason) == (4, "hard_phantom_phrase")


def test_layer4_soft_phantom_requires_low_confidence() -> None:
    shield = HallucinationShield()
    quiet = _make_segment(rms_dbfs=-40.0, duration_ms=640.0)
    rejected = shield.check_phantom(
        "Thank you.", quiet, mean_logprob=-0.2, max_no_speech_prob=0.0
    )
    assert (rejected.accepted, rejected.rejected_layer) == (False, 4)
    assert rejected.reason == "soft_phantom_low_confidence"

    loud = _make_segment(rms_dbfs=-18.0, duration_ms=2_000.0)
    kept = shield.check_phantom("Thank you.", loud, mean_logprob=-0.1, max_no_speech_prob=0.0)
    assert kept.accepted is True
    assert kept.cleaned_text == "Thank you."

    low_logprob = shield.check_phantom(
        "thanks", loud, mean_logprob=-0.60, max_no_speech_prob=0.0
    )
    assert low_logprob.accepted is False

    short_unsure = _make_segment(rms_dbfs=-25.0, duration_ms=1_000.0)
    uncertain = shield.check_phantom(
        "bye", short_unsure, mean_logprob=-0.10, max_no_speech_prob=0.30
    )
    assert uncertain.accepted is False

    vietnamese = _make_segment(rms_dbfs=-45.0)
    assert (
        shield.check_phantom("Cảm ơn.", vietnamese, mean_logprob=-0.2, max_no_speech_prob=0.0)
        .accepted
        is False
    )
    real_sentence = shield.check_phantom(
        "Thank you for the detailed update.", loud, mean_logprob=-0.1, max_no_speech_prob=0.0
    )
    assert real_sentence.accepted is True


def test_layer4_non_speech_stage_directions_are_rejected() -> None:
    shield = HallucinationShield()
    segment = _make_segment()
    cases = {
        "Silence": "non_speech_hallucination",
        "Silence.": "non_speech_hallucination",
        "[Silence]": "non_speech_annotation",
        "(Silence)": "non_speech_annotation",
        "[BLANK_AUDIO]": "non_speech_annotation",
        "[Music]": "non_speech_annotation",
        "(upbeat music)": "non_speech_annotation",
        "♪ ♪": "non_speech_annotation",
        "Im lặng.": "non_speech_hallucination",
        "静音": "non_speech_hallucination",
    }
    for text, reason in cases.items():
        verdict = shield.check_phantom(
            text, segment, mean_logprob=-0.1, max_no_speech_prob=0.0
        )
        assert verdict.accepted is False, text
        assert (verdict.rejected_layer, verdict.reason) == (4, reason), text


def test_layer4_real_sentences_keep_silence_and_music_words() -> None:
    shield = HallucinationShield()
    segment = _make_segment(rms_dbfs=-18.0, duration_ms=2_000.0)
    for text in (
        "Please keep silence in the courtroom.",
        "I love classical music.",
        "[Music] Welcome everyone to the meeting.",
        "The silence was broken by applause.",
        "Âm nhạc rất hay.",
        "我喜欢音乐。",
    ):
        verdict = shield.check_phantom(
            text, segment, mean_logprob=-0.1, max_no_speech_prob=0.0
        )
        assert verdict.accepted is True, text
    stripped = shield.check_phantom(
        "[Music] Welcome everyone to the meeting.",
        segment,
        mean_logprob=-0.1,
        max_no_speech_prob=0.0,
    )
    assert stripped.cleaned_text == "Welcome everyone to the meeting."


def test_worker_rejects_silence_stage_direction_before_mt() -> None:
    backend = ScriptedBackend([_make_result("[Silence]", no_speech_prob=0.9)])
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    assert worker.transcribe_segment(_make_segment()) is None
    stats = worker.stats()
    assert stats.rejected_layer4 == 1
    assert stats.finals_emitted == 0


def test_worker_rolling_context_uses_last_ten_words_within_prompt_cap() -> None:
    backend = ScriptedBackend(
        [_make_result("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu")]
    )
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    worker.set_recent_context(
        "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu"
    )
    assert worker.transcribe_segment(_make_segment()) is not None
    prompt = backend.calls[0]["initial_prompt"]
    assert prompt == "Recent: gamma delta epsilon zeta eta theta iota kappa lambda mu."
    assert len(prompt) <= 220


def test_worker_rolling_context_keeps_glossary_first() -> None:
    backend = ScriptedBackend([_make_result("Hello")])
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    worker.set_glossary(
        [
            _glossary("Kubernetes", LanguageCode.EN, LanguageCode.VI),
            _glossary("SLA", LanguageCode.EN, LanguageCode.VI),
        ]
    )
    worker.set_recent_context("we deploy the gateway on Friday morning")
    assert worker.transcribe_segment(_make_segment()) is not None
    prompt = backend.calls[0]["initial_prompt"]
    assert prompt == (
        "Meeting terms: Kubernetes, SLA. Recent: we deploy the gateway on Friday morning."
    )
    assert len(prompt) <= 220
    assert backend.calls[0]["hotwords"] == "Kubernetes SLA"


def test_worker_rolling_context_caps_cjk_tail_chars() -> None:
    chinese = "我们今天讨论新的服务架构和部署流程明天继续评审一个小时"
    backend = ScriptedBackend([_make_result("好的")])
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    worker.set_recent_context(chinese)
    assert worker.transcribe_segment(_make_segment()) is not None
    prompt = backend.calls[0]["initial_prompt"]
    assert prompt is not None and prompt.startswith("Recent: ")
    assert len(prompt) <= 220
    assert chinese[-20:] in prompt


def test_worker_reset_stream_clears_rolling_context() -> None:
    backend = ScriptedBackend([_make_result("Hello"), _make_result("World")])
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    worker.set_glossary([_glossary("Kubernetes", LanguageCode.EN, LanguageCode.VI)])
    worker.set_recent_context("alpha beta gamma")
    worker.transcribe_segment(_make_segment(segment_id=1))
    assert backend.calls[0]["initial_prompt"] == (
        "Meeting terms: Kubernetes. Recent: alpha beta gamma."
    )
    worker.reset_stream()
    worker.transcribe_segment(_make_segment(segment_id=2))
    assert backend.calls[1]["initial_prompt"] == "Meeting terms: Kubernetes."


def test_glossary_formatter_filters_dedupes_and_limits() -> None:

    formatter = GlossaryBiasFormatter()
    assert formatter.format([], LanguageCode.AUTO) == (None, None)

    entries = [
        _glossary("Kubernetes", LanguageCode.EN, LanguageCode.VI),
        _glossary("kubernetes", LanguageCode.EN, LanguageCode.VI),
        _glossary("API gateway", LanguageCode.EN, LanguageCode.VI),
        _glossary("SLA", LanguageCode.EN, LanguageCode.VI),
        _glossary("", LanguageCode.EN, LanguageCode.VI),
        _glossary("triển khai", LanguageCode.VI, LanguageCode.EN),
    ]
    prompt, hotwords = formatter.format(entries, LanguageCode.EN)
    assert prompt == "Meeting terms: Kubernetes, API gateway, SLA."
    assert hotwords == "Kubernetes API gateway SLA"
    assert len(prompt) <= 220

    prompt_auto, hot_auto = formatter.format(entries, LanguageCode.AUTO)
    assert prompt_auto is not None and len(prompt_auto) <= 220
    assert hot_auto == "Kubernetes API gateway SLA triển khai"

    many = [
        _glossary(f"technical term {index:02d}", LanguageCode.EN, LanguageCode.VI)
        for index in range(40)
    ]
    prompt_many, hot_many = formatter.format(many, LanguageCode.EN)
    assert prompt_many is not None and len(prompt_many) <= 220
    assert prompt_many.endswith(".")
    assert hot_many == " ".join(f"technical term {index:02d}" for index in range(40))

    oversized = [_glossary("x" * 250, LanguageCode.EN, LanguageCode.VI)]
    prompt_oversized, hot_oversized = formatter.format(oversized, LanguageCode.EN)
    assert prompt_oversized is None
    assert hot_oversized == "x" * 250


def test_local_agreement_english_and_vietnamese() -> None:
    tracker = LocalAgreementTracker()
    stable, unstable = tracker.update(1, "Hello wor", "en", is_final=False)
    assert (stable, unstable) == ("", "Hello wor")
    stable, unstable = tracker.update(1, "Hello world", "en", is_final=False)
    assert (stable, unstable) == ("Hello", "world")
    stable, unstable = tracker.update(1, "Hello world again", "en", is_final=False)
    assert (stable, unstable) == ("Hello world", "again")

    stable, unstable = tracker.update(1, "Hello there", "en", is_final=False)
    assert (stable, unstable) == ("Hello there", "")  # confirmed prefix never shrinks

    stable, unstable = tracker.update(2, "Chào", "vi", is_final=False)
    assert (stable, unstable) == ("", "Chào")
    stable, unstable = tracker.update(2, "Chào mọi người", "vi", is_final=False)
    assert (stable, unstable) == ("Chào", "mọi người")


def test_local_agreement_chinese_uses_characters() -> None:
    tracker = LocalAgreementTracker()
    stable, unstable = tracker.update(5, "各位好，请", "zh", is_final=False)
    assert (stable, unstable) == ("", "各位好，请")
    stable, unstable = tracker.update(5, "各位好，请先看一下", "zh", is_final=False)
    assert stable == "各位好，请"
    assert unstable == "先看一下"
    assert stable + unstable == "各位好，请先看一下"


def test_local_agreement_final_and_reset() -> None:
    tracker = LocalAgreementTracker()
    tracker.update(1, "Hello wor", "en", is_final=False)
    tracker.update(1, "Hello world", "en", is_final=False)
    stable, unstable = tracker.update(1, "Hello world.", "en", is_final=True)
    assert (stable, unstable) == ("Hello world.", "")
    stable, unstable = tracker.update(1, "Again", "en", is_final=False)
    assert (stable, unstable) == ("", "Again")

    tracker.update(9, "One two", "en", is_final=False)
    tracker.update(9, "One two three", "en", is_final=False)
    tracker.reset()
    stable, unstable = tracker.update(9, "One two three", "en", is_final=False)
    assert (stable, unstable) == ("", "One two three")


def test_worker_requires_loaded_backend() -> None:
    backend = ScriptedBackend([_make_result("Hello")])
    worker = StreamingAsrWorker(backend=backend)
    with pytest.raises(RuntimeError, match="not loaded"):
        worker.transcribe_segment(_make_segment())
    assert backend.calls == []
    assert worker.stats().loaded is False
    assert worker.stats().segments_received == 0


def test_worker_layer1_rejects_before_gpu() -> None:
    backend = ScriptedBackend([_make_result("Hello")])
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    event = worker.transcribe_segment(_make_segment(rms_dbfs=-80.0))
    assert event is None
    assert backend.calls == []
    stats = worker.stats()
    assert (stats.segments_received, stats.rejected_layer1) == (1, 1)
    assert stats.finals_emitted == 0


def test_worker_counts_each_rejected_layer() -> None:
    backend = ScriptedBackend(
        [
            _make_result("loop", compression_ratio=3.0),
            _make_result("the the the the"),
            _make_result("Thank you."),
        ]
    )
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    assert worker.transcribe_segment(_make_segment()) is None
    assert worker.transcribe_segment(_make_segment()) is None
    assert worker.transcribe_segment(_make_segment(rms_dbfs=-40.0)) is None
    stats = worker.stats()
    assert (stats.rejected_layer1, stats.rejected_layer2, stats.rejected_layer3) == (0, 1, 1)
    assert stats.rejected_layer4 == 1
    assert stats.finals_emitted == 0
    assert stats.partials_emitted == 0
    assert stats.segments_received == 3


def test_worker_emits_partial_then_final() -> None:
    backend = ScriptedBackend(
        [
            _make_result("Hello wor"),
            _make_result("Hello world"),
            _make_result("Hello world"),
        ]
    )
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    first = worker.transcribe_segment(
        _make_segment(is_final=False, segment_id=1, commit_timestamp_s=101.0)
    )
    assert first is not None
    assert (first.is_final, first.stable_text, first.unstable_text) == (False, "", "Hello wor")
    second = worker.transcribe_segment(
        _make_segment(is_final=False, segment_id=1, commit_timestamp_s=101.0)
    )
    assert second is not None
    assert (second.stable_text, second.unstable_text) == ("Hello", "world")
    final = worker.transcribe_segment(
        _make_segment(is_final=True, segment_id=1, commit_timestamp_s=101.0)
    )
    assert final is not None
    assert final.is_final is True
    assert final.stable_text == "Hello world"
    assert final.unstable_text == ""
    assert final.text == "Hello world"
    assert final.commit_timestamp_s == 101.0
    assert final.asr_latency_ms >= 0.0
    stats = worker.stats()
    assert (stats.partials_emitted, stats.finals_emitted) == (2, 1)


def test_worker_hot_updates_language_and_glossary() -> None:
    backend = ScriptedBackend(
        [
            _make_result("Kubernetes and SLA", language="en"),
            _make_result("Kubernetes", language="en"),
        ]
    )
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    worker.set_glossary(
        [
            _glossary("Kubernetes", LanguageCode.EN, LanguageCode.VI),
            _glossary("SLA", LanguageCode.EN, LanguageCode.VI),
            _glossary("triển khai", LanguageCode.VI, LanguageCode.EN),
        ]
    )
    assert worker.stats().glossary_terms_count == 3
    worker.set_source_language(LanguageCode.VI)
    assert worker.stats().glossary_terms_count == 1
    worker.set_source_language(LanguageCode.EN)
    assert worker.stats().glossary_terms_count == 2

    event = worker.transcribe_segment(_make_segment())
    assert event is not None
    assert backend.calls[0]["language"] == "en"
    assert backend.calls[0]["initial_prompt"] == "Meeting terms: Kubernetes, SLA."
    assert backend.calls[0]["hotwords"] == "Kubernetes SLA"

    worker.set_source_language(LanguageCode.AUTO)
    worker.transcribe_segment(_make_segment())
    assert backend.calls[1]["language"] is None
    assert backend.calls[1]["hotwords"] == "Kubernetes SLA triển khai"


def test_worker_context_manager_and_stats() -> None:
    backend = ScriptedBackend([_make_result("Hello")])
    worker = StreamingAsrWorker(backend=backend)
    with worker as loaded:
        assert loaded is worker
        assert worker.is_loaded is True
        event = worker.transcribe_segment(_make_segment())
        assert event is not None
    assert backend.load_calls == 1
    assert backend.unload_calls == 1
    assert worker.is_loaded is False
    stats = worker.stats()
    assert stats.loaded is False
    assert (stats.device, stats.compute_type) == ("cuda", "int8")
    assert stats.source_language is LanguageCode.AUTO
    assert (stats.segments_received, stats.finals_emitted) == (1, 1)
    assert stats.last_latency_ms >= 0.0


def test_worker_reset_stream_forgets_tracker_state() -> None:
    backend = ScriptedBackend(
        [
            _make_result("Hello there"),
            _make_result("Hello there friend"),
            _make_result("Hello there friend"),
        ]
    )
    backend.load()
    worker = StreamingAsrWorker(backend=backend)
    assert worker.transcribe_segment(_make_segment(is_final=False, segment_id=3)) is not None
    second = worker.transcribe_segment(_make_segment(is_final=False, segment_id=3))
    assert second is not None
    assert second.stable_text == "Hello there"
    worker.reset_stream()
    third = worker.transcribe_segment(_make_segment(is_final=False, segment_id=3))
    assert third is not None
    assert (third.stable_text, third.unstable_text) == ("", "Hello there friend")


def test_faster_whisper_backend_locks_decode_options(monkeypatch: pytest.MonkeyPatch) -> None:
    import app as app_package

    registered: list[bool] = []
    monkeypatch.setattr(
        app_package, "register_cuda_dll_dirs", lambda: registered.append(True) or []
    )
    captured: dict[str, Any] = {}

    class FakeWhisperModel:
        def __init__(self, model_path: str, *, device: str, compute_type: str) -> None:
            captured["init"] = (model_path, device, compute_type)

        def transcribe(self, audio: np.ndarray, **kwargs: Any) -> tuple[Any, Any]:
            captured["kwargs"] = kwargs
            info = types.SimpleNamespace(language="en", language_probability=0.97)
            segment = types.SimpleNamespace(
                text="  Hello world  ",
                avg_logprob=-0.2,
                no_speech_prob=0.0,
                compression_ratio=1.1,
            )
            return iter([segment]), info

    fake_module = types.ModuleType("faster_whisper")
    fake_module.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_module)

    backend = FasterWhisperBackend("D:/BTL/models/fake")
    assert backend.is_loaded is False
    backend.load()
    backend.load()
    assert backend.is_loaded is True
    assert registered == [True]
    result = backend.transcribe(
        np.zeros(TARGET_SAMPLE_RATE_HZ, dtype=np.float32),
        language="en",
        initial_prompt="Meeting terms: SLA.",
        hotwords="SLA",
    )
    assert captured["init"] == (str(Path("D:/BTL/models/fake")), "cuda", "int8")
    kwargs = captured["kwargs"]
    assert kwargs["beam_size"] == 1
    assert kwargs["temperature"] == 0.0
    assert kwargs["without_timestamps"] is True
    assert kwargs["condition_on_previous_text"] is False
    assert kwargs["vad_filter"] is False
    assert kwargs["word_timestamps"] is False
    assert kwargs["language"] == "en"
    assert kwargs["initial_prompt"] == "Meeting terms: SLA."
    assert kwargs["hotwords"] == "SLA"
    assert len(result.segments) == 1
    assert result.segments[0].text == "Hello world"
    assert (result.language, result.language_probability) == ("en", 0.97)

    backend.unload()
    backend.unload()
    assert backend.is_loaded is False
    with pytest.raises(RuntimeError, match="not loaded"):
        backend.transcribe(
            np.zeros(16, dtype=np.float32),
            language=None,
            initial_prompt=None,
            hotwords=None,
        )


@pytest.mark.skipif(not MODEL_DIR.is_dir(), reason=f"ASR model not found at {MODEL_DIR}")
def test_live_gpu_smoke_on_rtx_3050() -> None:
    clips = {clip.clip_id: clip for clip in load_golden_manifest(MANIFEST_PATH)}
    monitor = VramPeakMonitor(vram_budget_mb=1700.0)
    worker = StreamingAsrWorker(model_path=MODEL_DIR, source_language=LanguageCode.AUTO)
    events: dict[str, Any] = {}
    segments: dict[str, VadSpeechSegment] = {}
    try:
        with monitor:
            worker.load()
            for index, (clip_id, language) in enumerate(
                (
                    ("vi_01", LanguageCode.VI),
                    ("en_01", LanguageCode.EN),
                    ("zh_01", LanguageCode.ZH),
                )
            ):
                worker.set_source_language(language)
                segments[clip_id] = _golden_segment(
                    clip_id, clips, commit_timestamp_s=500.0 + index
                )
                events[clip_id] = worker.transcribe_segment(segments[clip_id])

            worker.set_glossary(
                [
                    _glossary("Kubernetes", LanguageCode.EN, LanguageCode.VI),
                    _glossary("API gateway", LanguageCode.EN, LanguageCode.VI),
                    _glossary("SLA", LanguageCode.EN, LanguageCode.VI),
                ]
            )
            worker.set_source_language(LanguageCode.EN)
            segments["en_05"] = _golden_segment("en_05", clips, commit_timestamp_s=600.0)
            events["en_05"] = worker.transcribe_segment(segments["en_05"])

            worker.set_glossary(())
            worker.set_source_language(LanguageCode.AUTO)
            for clip_id in ("stress_01_silence", "stress_02_hvac_hum"):
                segments[clip_id] = _golden_segment(clip_id, clips)
                events[clip_id] = worker.transcribe_segment(segments[clip_id])
    finally:
        worker.unload()

    summary = monitor.summary()
    assert summary.delta_vram_mb <= 1700.0
    assert summary.within_budget is True
    for clip_id, language in (("vi_01", "vi"), ("en_01", "en"), ("zh_01", "zh")):
        event = events[clip_id]
        assert event is not None
        assert event.text.strip()
        assert event.language == language
        assert event.is_final is True
        assert event.stable_text == event.text
        assert event.unstable_text == ""
        assert event.commit_timestamp_s == segments[clip_id].commit_timestamp_s
        assert event.asr_latency_ms > 0.0

    en_05 = events["en_05"]
    assert en_05 is not None
    assert "kubernetes" in en_05.text.casefold()

    assert events["stress_01_silence"] is None
    assert events["stress_02_hvac_hum"] is None
    stats = worker.stats()
    assert stats.loaded is False
    assert stats.finals_emitted == 4
    assert stats.rejected_layer1 >= 1
    assert stats.rejected_layer2 + stats.rejected_layer3 + stats.rejected_layer4 >= 1
