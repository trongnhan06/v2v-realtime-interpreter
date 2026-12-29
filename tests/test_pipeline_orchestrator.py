"""Unit / concurrency / backpressure / cancellation tests for ``P4-T01``.

The orchestrator is exercised with fakes for capture, playback, ducking, VAD,
ASR, MT and TTS so every accepted behaviour is proven deterministically and in a
few seconds: wiring order, the true MT/TTS overlap (an ``asyncio.Event`` gate
proves TTS synthesised clause 0 **before** the SSE stream produced its final
token), bounded backpressure, hallucination-shield short-circuiting, barge-in
cancellation, hot config, multi-subscriber drop-oldest and zero-leak teardown.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_pipeline_orchestrator.py -v
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.audio.ducking import DuckingStats  # noqa: E402
from app.audio.ring_buffer import AudioFrame  # noqa: E402
from app.core.schemas import (  # noqa: E402
    AudioSourceMode,
    GlossaryEntryDto,
    LanguageCode,
    SessionConfigDto,
    SessionState,
    SidecarEventType,
    SpeedMode,
    dump_camel_json,
)
from app.orchestrator import OrchestratorStats, PipelineOrchestrator  # noqa: E402
from app.orchestrator.pipeline_orchestrator import (  # noqa: E402
    _SENTINEL,
    _AsrPriorityInbox,
    _TtsClauseTask,
    estimate_speaking_rate_factor,
)
from app.pipeline.asr import AsrTranscriptEvent  # noqa: E402
from app.pipeline.context import ClauseChunk  # noqa: E402
from app.pipeline.mt_client import MtTokenEvent, MtTranslationError  # noqa: E402
from app.pipeline.prosody import compute_boundary_pause_ms  # noqa: E402
from app.pipeline.tts import TtsSynthesisError  # noqa: E402
from app.pipeline.vad import VadFrameDecision, VadSpeechSegment  # noqa: E402

VI = LanguageCode.VI
EN = LanguageCode.EN
ZH = LanguageCode.ZH
AUTO = LanguageCode.AUTO


# --------------------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------------------


def _config(
    *,
    source_mode: AudioSourceMode = AudioSourceMode.MICROPHONE,
    target_process_pid: int | None = None,
    source_lang: LanguageCode = EN,
    target_lang: LanguageCode = VI,
    speed_mode: SpeedMode = SpeedMode.ULTRA_FAST,
    auto_ducking_enabled: bool = True,
    ducking_level: float = 0.3,
    adaptive_speed_enabled: bool = True,
    tts_voice_id: str | None = None,
    tts_speed: float | None = None,
) -> SessionConfigDto:
    return SessionConfigDto(
        source_mode=source_mode,
        target_process_pid=target_process_pid,
        input_device_id=None,
        output_device_id=None,
        source_lang=source_lang,
        target_lang=target_lang,
        speed_mode=speed_mode,
        auto_ducking_enabled=auto_ducking_enabled,
        ducking_level=ducking_level,
        adaptive_speed_enabled=adaptive_speed_enabled,
        tts_voice_id=tts_voice_id,
        tts_speed=tts_speed,
    )


def _segment(
    segment_id: int,
    *,
    is_final: bool,
    duration_ms: float = 800.0,
    commit_reason: str | None = None,
) -> VadSpeechSegment:
    samples = int(16_000 * duration_ms / 1000.0)
    return VadSpeechSegment(
        segment_id=segment_id,
        audio=np.zeros(samples, dtype=np.float32),
        sample_rate_hz=16_000,
        is_final=is_final,
        commit_reason=commit_reason or ("silence" if is_final else "partial"),
        duration_ms=duration_ms,
        speech_frames=max(samples // 512, 1),
        mean_speech_prob=0.9,
        max_speech_prob=0.95,
        rms_dbfs=-18.0,
        commit_timestamp_s=time.perf_counter(),
    )


def _partial(segment_id: int) -> VadFrameDecision:
    return VadFrameDecision(
        speech_prob=0.9,
        is_speech=True,
        state="speaking",
        partial_segment=_segment(segment_id, is_final=False),
    )


def _final(segment_id: int, *, commit_reason: str = "silence") -> VadFrameDecision:
    return VadFrameDecision(
        speech_prob=0.2,
        is_speech=False,
        state="idle",
        final_segment=_segment(segment_id, is_final=True, commit_reason=commit_reason),
    )


def _frame(sequence: int = 0) -> AudioFrame:
    return AudioFrame(
        samples=np.zeros(512, dtype=np.float32),
        sequence=sequence,
        timestamp_s=time.perf_counter(),
        rms_dbfs=-60.0,
    )


def _asr_event(
    segment_id: int,
    text: str,
    *,
    is_final: bool,
    language: str = "en",
    asr_latency_ms: float = 120.0,
    commit_reason: str = "silence",
) -> AsrTranscriptEvent:
    return AsrTranscriptEvent(
        segment_id=segment_id,
        text=text,
        stable_text=text,
        unstable_text="",
        language=language,
        language_probability=0.99,
        is_final=is_final,
        commit_timestamp_s=time.perf_counter(),
        asr_latency_ms=asr_latency_ms,
        mean_logprob=-0.2,
        max_no_speech_prob=0.01,
        commit_reason=commit_reason,
    )


def _mt_token(delta: str, accumulated: str, *, is_final: bool = False) -> MtTokenEvent:
    return MtTokenEvent(
        delta=delta,
        accumulated_text=accumulated,
        is_final=is_final,
        ttft_ms=40.0,
        total_ms=55.0,
        tokens_received=1,
        cache_n=1,
        prompt_cache_hit=True,
    )


def _ducking_stats(*, is_ducked: bool) -> DuckingStats:
    return DuckingStats(
        running=True,
        enabled=True,
        is_ducked=is_ducked,
        target_pid=None,
        ducking_level=0.3,
        tracked_pids=(),
        saved_volumes={},
        duck_count=1 if is_ducked else 0,
        restore_count=0 if is_ducked else 1,
        last_error=None,
    )


# --------------------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------------------


class FakeRingBuffer:
    """Minimal ring buffer fed frame by frame; ``close`` wakes readers."""

    def __init__(self, frames: list[AudioFrame] | None = None) -> None:
        self.frames: list[AudioFrame] = list(frames or [])
        self._closed = False
        self.close_calls = 0

    @property
    def closed(self) -> bool:
        return self._closed

    def read_frame(self, timeout_s: float = 0.05) -> AudioFrame | None:
        if self._closed:
            return None
        if self.frames:
            return self.frames.pop(0)
        time.sleep(min(timeout_s, 0.004))
        return None

    def close(self) -> None:
        self._closed = True
        self.close_calls += 1

    def clear(self) -> None:
        self.frames.clear()


class FakeVad:
    def __init__(self, decisions: list[VadFrameDecision] | None = None) -> None:
        self.decisions: list[VadFrameDecision] = list(decisions or [])
        self.mode: SpeedMode | None = None
        self.reset_count = 0
        self.frames_processed = 0

    def process_frame(self, frame: AudioFrame) -> VadFrameDecision:
        self.frames_processed += 1
        if not self.decisions:
            return VadFrameDecision(speech_prob=0.0, is_speech=False, state="idle")
        return self.decisions.pop(0)

    def set_speed_mode(self, mode: SpeedMode) -> None:
        self.mode = mode

    def reset(self) -> None:
        self.reset_count += 1


class FakeAsrWorker:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[VadSpeechSegment] = []
        self.source_lang: LanguageCode | None = None
        self.glossary: list[GlossaryEntryDto] = []
        self.reset_count = 0

    def transcribe_segment(self, segment: VadSpeechSegment) -> AsrTranscriptEvent | None:
        self.calls.append(segment)
        return self.handler(segment)

    def set_source_language(self, language: LanguageCode) -> None:
        self.source_lang = language

    def set_glossary(self, entries: Any) -> None:
        self.glossary = list(entries)

    def reset_stream(self) -> None:
        self.reset_count += 1


class FakeMtClient:
    def __init__(self, script: Any) -> None:
        self._script = script
        self.calls: list[dict[str, Any]] = []

    async def stream_translate(
        self,
        source_text: str,
        target_lang: LanguageCode,
        *,
        context_block: str | None = None,
        glossary_block: str | None = None,
        **extra: Any,
    ) -> Any:
        self.calls.append(
            {
                "text": source_text,
                "target": target_lang,
                "context": context_block,
                "glossary": glossary_block,
                "extra": extra,
            }
        )
        async for event in self._script(source_text, target_lang):
            yield event


@dataclass
class FakeTtsResult:
    samples: np.ndarray
    sample_rate_hz: int
    applied_speed: float
    already_speed_adjusted: bool
    ttfa_ms: float
    total_synth_ms: float = 10.0


class FakeTtsRouter:
    def __init__(
        self, *, order: list[str] | None = None, gate: asyncio.Event | None = None
    ) -> None:
        self.calls: list[tuple[str, LanguageCode, float]] = []
        self.extra_calls: list[dict[str, Any]] = []
        self.order = order if order is not None else []
        self.gate = gate
        self.failure: Exception | None = None
        self.voice_calls: list[tuple[str | None, LanguageCode | None]] = []

    def set_voice(
        self, voice_id: str | None, target_lang: LanguageCode | None = None
    ) -> None:
        self.voice_calls.append((voice_id, target_lang))

    def synthesize(
        self,
        text: str,
        target_lang: LanguageCode,
        *,
        speed: float = 1.0,
        on_chunk: Any = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
        is_continuation_open: bool = False,
    ) -> FakeTtsResult:
        if self.failure is not None:
            raise self.failure
        self.calls.append((text, target_lang, speed))
        self.extra_calls.append(
            {
                "text": text,
                "boundary_pause_ms": boundary_pause_ms,
                "max_speech_duration_s": max_speech_duration_s,
                "is_continuation_open": is_continuation_open,
            }
        )
        self.order.append("tts")
        if self.gate is not None:
            self.gate.set()
        return FakeTtsResult(
            samples=np.zeros(800, dtype=np.float32),
            sample_rate_hz=16_000,
            applied_speed=1.0,
            already_speed_adjusted=True,
            ttfa_ms=25.0,
        )


class FakeCapture:
    def __init__(self, ring: Any, *, mode: AudioSourceMode, order: list[str]) -> None:
        self.ring = ring
        self.mode = mode
        self.order = order
        self.started = False
        self.stop_calls = 0
        self.ingested: list[bytes] = []

    def start(self) -> None:
        self.started = True
        self.order.append("capture.start")

    def stop(self) -> None:
        self.started = False
        self.stop_calls += 1

    def ingest_pcm16(self, data: bytes | bytearray | memoryview) -> int:
        payload = bytes(data)
        self.ingested.append(payload)
        return len(payload) // 2


class FakePlayback:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.started = False
        self.stop_calls = 0
        self.flush_calls = 0
        self.enqueued: list[tuple[np.ndarray, int, bool]] = []
        self.callback: Any = None
        self.adaptive_speed: bool | None = None
        self.max_queue_seconds: float | None = None
        self.queued: float = 0.0
        self.stop_error: Exception | None = None
        self.source_rate_factor: float = 1.0
        self.source_rate_factors: list[float] = []

    def start(self) -> None:
        self.started = True
        self.order.append("playback.start")

    def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error

    def set_playback_state_callback(self, callback: Any) -> None:
        self.callback = callback
        self.order.append("playback.callback")

    def set_adaptive_speed(self, enabled: bool) -> None:
        self.adaptive_speed = enabled

    def set_source_rate_factor(self, factor: float) -> None:
        self.source_rate_factor = factor
        self.source_rate_factors.append(factor)


    def set_max_queue_seconds(self, seconds: float) -> None:
        self.max_queue_seconds = seconds

    def recommended_tts_speed(self) -> float:
        return 1.0

    def enqueue(
        self,
        samples: np.ndarray,
        *,
        sample_rate_hz: int,
        already_speed_adjusted: bool = False,
    ) -> float:
        self.enqueued.append((samples, sample_rate_hz, already_speed_adjusted))
        return 1.0

    def queued_seconds(self) -> float:
        return self.queued

    def flush(self) -> int:
        self.flush_calls += 1
        return 800


class FakeDucker:
    def __init__(self, on_state_change: Any, order: list[str]) -> None:
        self.on_state_change = on_state_change
        self.order = order
        self.started = False
        self.stop_calls = 0
        self.enabled: bool | None = None
        self.level: float | None = None
        self.target_pid: int | None = None
        self.speaking: bool | None = None

    def start(self) -> None:
        self.started = True
        self.order.append("ducker.start")

    def stop(self) -> None:
        self.started = False
        self.stop_calls += 1

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled

    def set_ducking_level(self, level: float) -> None:
        self.level = level

    def set_target_pid(self, pid: int | None) -> None:
        self.target_pid = pid

    def on_speaking_changed(self, speaking: bool) -> None:
        self.speaking = speaking

    def emit(self, stats: DuckingStats) -> None:
        self.on_state_change(stats)


@dataclass
class Harness:
    order: list[str] = field(default_factory=list)
    ring: FakeRingBuffer | None = None
    capture: FakeCapture | None = None
    playback: FakePlayback | None = None
    ducker: FakeDucker | None = None


def _build(
    *,
    vad: FakeVad,
    asr: FakeAsrWorker,
    mt: FakeMtClient,
    tts: FakeTtsRouter,
    frames: list[AudioFrame] | None = None,
    subscriber_queue_maxsize: int = 64,
    playback_factory_override: Any = None,
    ducking_factory_override: Any = None,
    **kwargs: Any,
) -> tuple[PipelineOrchestrator, Harness]:
    harness = Harness()

    def ring_buffer_factory() -> FakeRingBuffer:
        harness.ring = FakeRingBuffer(frames)
        harness.order.append("ring")
        return harness.ring

    def capture_factory(config: SessionConfigDto, ring: Any, on_error: Any) -> FakeCapture:
        harness.capture = FakeCapture(ring, mode=config.source_mode, order=harness.order)
        return harness.capture

    def playback_factory(config: SessionConfigDto) -> FakePlayback:
        if playback_factory_override is not None:
            return playback_factory_override(config)
        harness.playback = FakePlayback(harness.order)
        return harness.playback

    def ducking_factory(config: SessionConfigDto, on_state_change: Any) -> FakeDucker:
        if ducking_factory_override is not None:
            return ducking_factory_override(config, on_state_change)
        harness.ducker = FakeDucker(on_state_change, harness.order)
        return harness.ducker

    orchestrator = PipelineOrchestrator(
        vad=vad,
        asr_worker=asr,
        mt_client=mt,
        tts_router=tts,
        capture_factory=capture_factory,
        playback_factory=playback_factory,
        ducking_factory=ducking_factory,
        ring_buffer_factory=ring_buffer_factory,
        subscriber_queue_maxsize=subscriber_queue_maxsize,
        **kwargs,
    )
    return orchestrator, harness


async def _next_event(
    queue: asyncio.Queue[Any],
    *,
    event_type: SidecarEventType | None = None,
    predicate: Any = None,
    timeout: float = 3.0,
) -> Any:
    async def _wait() -> Any:
        while True:
            event = await queue.get()
            if event_type is not None and event.event_type != event_type:
                continue
            if predicate is not None and not predicate(event):
                continue
            return event

    return await asyncio.wait_for(_wait(), timeout=timeout)


async def _wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.01)


def _echo_final(language: str = "en") -> Any:
    def handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
        return _asr_event(
            segment.segment_id,
            "Hello team.",
            is_final=segment.is_final,
            language=language,
        )

    return handler


# --------------------------------------------------------------------------------------
# Session lifecycle
# --------------------------------------------------------------------------------------


async def test_start_session_wires_audio_in_documented_order() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    status = await orchestrator.start_session(_config())
    try:
        assert status.state is SessionState.RUNNING
        assert len(status.session_id) == 12
        assert status.started_at.tzinfo is not None
        assert harness.order[:5] == [
            "ring",
            "ducker.start",
            "playback.start",
            "playback.callback",
            "capture.start",
        ]
        assert vad.reset_count == 1
        assert vad.mode is SpeedMode.ULTRA_FAST
        assert asr.source_lang is EN
        assert asr.reset_count == 1
        assert harness.ducker is not None
        assert harness.ducker.enabled is True
        assert harness.ducker.level == 0.3
        assert harness.playback is not None
        assert harness.playback.adaptive_speed is True
        assert harness.playback.max_queue_seconds == pytest.approx(3.5)
        assert harness.playback.callback == harness.ducker.on_speaking_changed
        started = await _next_event(events, event_type=SidecarEventType.SESSION_STATE)
        assert started.sequence == 1
        assert orchestrator.stats().state is SessionState.RUNNING
    finally:
        await orchestrator.stop_session()


async def test_start_session_rejects_double_start() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config())
    try:
        with pytest.raises(RuntimeError, match="already active"):
            await orchestrator.start_session(_config())
    finally:
        await orchestrator.stop_session()


async def test_start_session_rolls_back_every_resource_on_failure() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()

    def failing_playback(config: SessionConfigDto) -> Any:
        raise RuntimeError("no output device")

    orchestrator, harness = _build(
        vad=vad,
        asr=asr,
        mt=mt,
        tts=tts,
        playback_factory_override=failing_playback,
    )
    events = orchestrator.subscribe_events()

    with pytest.raises(RuntimeError, match="no output device"):
        await orchestrator.start_session(_config())

    stats = orchestrator.stats()
    assert stats.state is SessionState.ERROR
    assert orchestrator.session_status().error_message == "no output device"
    assert harness.ducker is not None and harness.ducker.stop_calls == 1
    assert harness.ring is not None and harness.ring.closed is True
    assert harness.capture is None  # capture is created only after playback starts
    error = await _next_event(events, event_type=SidecarEventType.ERROR)
    assert "no output device" in (error.error_message or "")
    session_event = await _next_event(events, event_type=SidecarEventType.SESSION_STATE)
    assert session_event.sequence > error.sequence

    stopped = await orchestrator.stop_session()
    assert stopped.state is SessionState.IDLE


async def test_stop_session_is_idempotent_and_restores_audio() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    await _next_event(events, event_type=SidecarEventType.SESSION_STATE)
    first = await orchestrator.stop_session()
    assert first.state is SessionState.IDLE
    assert harness.capture is not None and harness.capture.stop_calls == 1
    assert harness.capture.started is False
    assert harness.playback is not None and harness.playback.stop_calls == 1
    assert harness.ducker is not None and harness.ducker.stop_calls == 1
    assert harness.ring is not None and harness.ring.closed is True

    await _next_event(events, event_type=SidecarEventType.SESSION_STATE)
    assert events.qsize() == 0
    second = await orchestrator.stop_session()
    assert second.state is SessionState.IDLE
    assert events.qsize() == 0
    assert harness.playback.stop_calls == 1
    assert orchestrator.stats().state is SessionState.IDLE


async def test_stop_restores_ducking_even_when_playback_stop_fails() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config())
    assert harness.playback is not None
    harness.playback.stop_error = RuntimeError("device vanished")

    status = await orchestrator.stop_session()

    assert status.state is SessionState.IDLE
    assert harness.ducker is not None and harness.ducker.stop_calls == 1


# --------------------------------------------------------------------------------------
# Full event flow + overlap
# --------------------------------------------------------------------------------------


def _clause_script() -> Any:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token("Xin chào ", "Xin chào ")
        yield _mt_token("", "Xin chào các bạn, hôm nay trời đẹp.", is_final=True)

    return script


async def test_full_event_flow_contract_and_latency() -> None:
    vad = FakeVad([_partial(1), _final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(
            segment.segment_id,
            "Hello team." if segment.is_final else "Hello",
            is_final=segment.is_final,
        )
    )
    mt = FakeMtClient(_clause_script())
    tts = FakeTtsRouter()
    orchestrator, harness = _build(
        vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame(0), _frame(1)]
    )
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    await _next_event(events, event_type=SidecarEventType.SESSION_STATE)
    received = []
    while True:
        event = await _next_event(events, timeout=3.0)
        received.append(event)
        types_so_far = {item.event_type for item in received}
        if {
            SidecarEventType.FINAL_MT,
            SidecarEventType.TTS_STATUS,
        } <= types_so_far:
            break

    types = [event.event_type for event in received]
    assert SidecarEventType.PARTIAL_ASR in types
    assert SidecarEventType.FINAL_ASR in types
    assert SidecarEventType.PARTIAL_MT in types
    assert SidecarEventType.FINAL_MT in types
    assert SidecarEventType.TTS_STATUS in types
    sequences = [event.sequence for event in received]
    assert sequences == sorted(sequences)
    assert len(set(sequences)) == len(sequences)

    final_mt = next(event for event in received if event.event_type == SidecarEventType.FINAL_MT)
    assert final_mt.is_final is True
    assert final_mt.source_text == "Hello team."
    assert final_mt.translated_text == "Xin chào các bạn, hôm nay trời đẹp."
    wire = json.loads(dump_camel_json(final_mt))
    assert wire["eventType"] == "finalMt"
    assert wire["translatedText"] == "Xin chào các bạn, hôm nay trời đẹp."
    assert wire["utteranceId"] == "utt-1"

    tts_status = next(
        event for event in received if event.event_type == SidecarEventType.TTS_STATUS
    )
    assert tts_status.latency is not None
    assert tts_status.latency.capture_ms == 32.0
    assert tts_status.latency.asr_ms == 120.0
    assert tts_status.latency.mt_ttft_ms == 40.0
    assert tts_status.latency.tts_ttfa_ms == 25.0
    assert tts_status.latency.total_ttfa_ms > 0.0
    assert orchestrator.stats().last_total_ttfa_ms == tts_status.latency.total_ttfa_ms
    assert harness.playback is not None and len(harness.playback.enqueued) == 1

    assert harness.ducker is not None
    harness.ducker.emit(_ducking_stats(is_ducked=True))
    ducking = await _next_event(events, event_type=SidecarEventType.DUCKING_STATE)
    assert ducking.ducking_active is True

    history = orchestrator.get_transcript_history()
    assert len(history) == 1
    assert history[0].utterance_id == "utt-1"
    assert history[0].source_text == "Hello team."
    assert history[0].translated_text == "Xin chào các bạn, hôm nay trời đẹp."
    assert history[0].started_at.tzinfo is not None
    orchestrator.clear_transcript_history()
    assert orchestrator.get_transcript_history() == []

    await orchestrator.stop_session()


async def test_tts_starts_before_mt_final_token() -> None:
    order: list[str] = []
    gate = asyncio.Event()

    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token("Xin chào các bạn, ", "Xin chào các bạn, ")
        await asyncio.wait_for(gate.wait(), timeout=2.0)
        order.append("mt.final")
        yield _mt_token("", "Xin chào các bạn, hôm nay trời đẹp.", is_final=True)

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Hello everyone.", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = FakeTtsRouter(order=order, gate=gate)
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        await _next_event(events, event_type=SidecarEventType.TTS_STATUS)
        assert "tts" in order and "mt.final" in order
        assert order.index("tts") < order.index("mt.final")
        assert tts.calls[0][0] == "Xin chào các bạn,"
    finally:
        await orchestrator.stop_session()


async def test_same_language_auto_skips_mt_and_tts() -> None:
    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(
            segment.segment_id, "Good morning.", is_final=True, language="en"
        )
    )
    mt = FakeMtClient(_clause_script())
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config(source_lang=AUTO, target_lang=EN))
    try:
        final_mt = await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        assert final_mt.source_lang is EN
        assert final_mt.translated_text == "Good morning."
        assert mt.calls == []
        assert tts.calls == []
        history = orchestrator.get_transcript_history()
        assert len(history) == 1 and history[0].translated_text == "Good morning."
    finally:
        await orchestrator.stop_session()


# --------------------------------------------------------------------------------------
# Backpressure
# --------------------------------------------------------------------------------------


async def test_asr_inbox_always_pops_final_before_partial() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    inbox = _AsrPriorityInbox(maxsize=4)
    orchestrator._asr_queue = inbox
    orchestrator._enqueue_asr(_segment(2, is_final=False))
    orchestrator._enqueue_asr(_segment(1, is_final=True))

    first = inbox.get_nowait()
    second = inbox.get_nowait()
    assert (first.segment_id, first.is_final) == (1, True)
    assert (second.segment_id, second.is_final) == (2, False)
    assert orchestrator.stats().dropped_partials == 0


async def test_asr_inbox_coalesces_partials_to_latest_slot() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    orchestrator._asr_queue = _AsrPriorityInbox(maxsize=4)
    orchestrator._enqueue_asr(_segment(1, is_final=False))
    orchestrator._enqueue_asr(_segment(2, is_final=False))
    orchestrator._enqueue_asr(_segment(3, is_final=False))

    stats = orchestrator.stats()
    assert stats.dropped_partials == 2
    pending = orchestrator._asr_queue.get_nowait()
    assert (pending.segment_id, pending.is_final) == (3, False)


async def test_asr_final_evicts_stale_partial() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    orchestrator._asr_queue = _AsrPriorityInbox(maxsize=2)
    orchestrator._enqueue_asr(_segment(1, is_final=False))
    orchestrator._enqueue_asr(_segment(1, is_final=True))
    orchestrator._enqueue_asr(_segment(2, is_final=True))

    stats = orchestrator.stats()
    assert stats.dropped_partials == 1
    assert stats.dropped_finals == 0
    remaining = [orchestrator._asr_queue.get_nowait() for _ in range(2)]
    assert [segment.segment_id for segment in remaining] == [1, 2]
    assert all(segment.is_final for segment in remaining)


async def test_asr_inbox_overflow_drops_oldest_final() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    orchestrator._asr_queue = _AsrPriorityInbox(maxsize=2)
    for segment_id in (1, 2, 3):
        orchestrator._enqueue_asr(_segment(segment_id, is_final=True))

    stats = orchestrator.stats()
    assert stats.dropped_finals == 1
    assert stats.dropped_partials == 0
    remaining = [orchestrator._asr_queue.get_nowait() for _ in range(2)]
    assert [segment.segment_id for segment in remaining] == [2, 3]


async def test_asr_inbox_get_awaits_put_and_closes_with_sentinel() -> None:
    inbox = _AsrPriorityInbox(maxsize=2)
    waiter = asyncio.create_task(inbox.get())
    await asyncio.sleep(0)
    assert waiter.done() is False

    inbox.put_nowait(_segment(1, is_final=True))
    received = await asyncio.wait_for(waiter, timeout=1.0)
    assert (received.segment_id, received.is_final) == (1, True)

    inbox.close()
    assert await asyncio.wait_for(inbox.get(), timeout=1.0) is _SENTINEL


async def test_mt_queue_drops_oldest_utterance() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    orchestrator._mt_queue = asyncio.Queue(maxsize=2)
    for segment_id in (1, 2, 3):
        orchestrator._enqueue_mt(_asr_event(segment_id, f"line {segment_id}", is_final=True))

    assert orchestrator.stats().dropped_mt_utterances == 1
    remaining = [orchestrator._mt_queue.get_nowait() for _ in range(2)]
    assert [event.segment_id for event in remaining] == [2, 3]


def _clause_task(
    text: str,
    *,
    commit_timestamp_s: float,
    is_first: bool = True,
    utterance_id: str | None = None,
) -> _TtsClauseTask:
    return _TtsClauseTask(
        utterance_id=utterance_id or f"utt-{text[:4]}",
        clause=ClauseChunk(
            index=0,
            text=text,
            is_first=is_first,
            is_final=True,
            reason="flush",
        ),
        target_lang=VI,
        commit_timestamp_s=commit_timestamp_s,
        asr_ms=120.0,
        mt_ttft_ms=40.0,
    )


async def test_tts_unstarted_first_clause_is_skipped_only_after_five_seconds() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config(speed_mode=SpeedMode.ULTRA_FAST))
    try:
        queue = orchestrator._tts_queue
        assert queue is not None
        queue.put_nowait(
            _clause_task("stale clause", commit_timestamp_s=time.perf_counter() - 10.0)
        )
        queue.put_nowait(_clause_task("fresh clause", commit_timestamp_s=time.perf_counter()))
        await _wait_until(lambda: len(tts.calls) == 1)
        await asyncio.sleep(0.05)
        assert [text for text, _lang, _speed in tts.calls] == ["fresh clause"]
        stats = orchestrator.stats()
        assert stats.dropped_tts_clauses == 1
        assert stats.dropped_continuation_clauses == 0
    finally:
        await orchestrator.stop_session()


async def test_tts_iron_law_never_drops_a_started_sentence_continuation() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config(speed_mode=SpeedMode.ULTRA_FAST))
    try:
        assert harness.playback is not None
        now = time.perf_counter()
        queue = orchestrator._tts_queue
        assert queue is not None

        # A non-first clause is never stale, even for an utterance that never started.
        orphan_tail = _clause_task(
            "orphan tail", commit_timestamp_s=now - 10.0, is_first=False, utterance_id="utt-9"
        )
        assert orchestrator._is_stale_tts_clause(orphan_tail, has_newer=True) is False

        # Speak Clause 0 of utt-7, which locks the sentence in.
        queue.put_nowait(_clause_task("first clause", commit_timestamp_s=now, utterance_id="utt-7"))
        await _wait_until(lambda: "utt-7" in orchestrator._started_tts_utterances)
        assert [text for text, _lang, _speed in tts.calls] == ["first clause"]

        # Deep speaker backlog + a very old continuation: it must still be voiced.
        harness.playback.queued = 3.0
        queue.put_nowait(
            _clause_task(
                "tail clause",
                commit_timestamp_s=time.perf_counter() - 10.0,
                is_first=False,
                utterance_id="utt-7",
            )
        )
        await _wait_until(lambda: len(tts.calls) == 2)
        assert [text for text, _lang, _speed in tts.calls] == ["first clause", "tail clause"]
        stats = orchestrator.stats()
        assert stats.dropped_continuation_clauses == 0
        assert stats.dropped_tts_clauses == 0
    finally:
        await orchestrator.stop_session()


async def test_tts_balanced_mode_never_drops_even_unstarted_clauses() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config(speed_mode=SpeedMode.BALANCED))
    try:
        stale = _clause_task("stale clause", commit_timestamp_s=time.perf_counter() - 10.0)
        assert orchestrator._is_stale_tts_clause(stale, has_newer=True) is False
        queue = orchestrator._tts_queue
        assert queue is not None
        queue.put_nowait(stale)
        await _wait_until(lambda: len(tts.calls) == 1)
        assert [text for text, _lang, _speed in tts.calls] == ["stale clause"]
        assert orchestrator.stats().dropped_tts_clauses == 0
    finally:
        await orchestrator.stop_session()


def test_estimate_speaking_rate_factor_tracks_wpm_and_cps() -> None:
    assert estimate_speaking_rate_factor("", 1_000.0, EN) == 1.0
    assert estimate_speaking_rate_factor("hello there", 200.0, EN) == 1.0
    assert estimate_speaking_rate_factor("one two", 1_000.0, EN) == 1.0
    three_wps = "one two three"
    assert estimate_speaking_rate_factor(three_wps, 1_000.0, EN) == pytest.approx(1.045)
    four_wps = " ".join(["word"] * 4)
    assert estimate_speaking_rate_factor(four_wps, 1_000.0, VI) == pytest.approx(1.26)
    six_wps = " ".join(["word"] * 6)
    assert estimate_speaking_rate_factor(six_wps, 1_000.0, AUTO) == 1.48
    assert estimate_speaking_rate_factor("你好", 1_000.0, ZH) == 1.0
    assert estimate_speaking_rate_factor("我们今天讨论新的服务架构", 1_000.0, ZH) == 1.48


async def test_fast_speech_raises_the_playback_speed_floor() -> None:
    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(
            segment.segment_id,
            "one two three four five six",
            is_final=True,
        )
    )
    mt = FakeMtClient(_clause_script())
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])

    await orchestrator.start_session(_config())
    try:
        await _wait_until(lambda: bool(harness.playback and harness.playback.source_rate_factors))
        assert harness.playback is not None
        assert harness.playback.source_rate_factors[-1] == pytest.approx(1.48)
    finally:
        await orchestrator.stop_session()


async def test_slow_subscriber_never_blocks_pipeline() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(
        vad=vad, asr=asr, mt=mt, tts=tts, subscriber_queue_maxsize=2
    )
    queue = orchestrator.subscribe_events()

    for _ in range(5):
        orchestrator._emit(SidecarEventType.TELEMETRY)

    assert queue.qsize() == 2
    assert orchestrator.stats().dropped_subscriber_events == 3
    first = queue.get_nowait()
    second = queue.get_nowait()
    assert (first.sequence, second.sequence) == (4, 5)
    orchestrator.unsubscribe_events(queue)
    orchestrator._emit(SidecarEventType.TELEMETRY)
    assert orchestrator.stats().dropped_subscriber_events == 3


# --------------------------------------------------------------------------------------
# Shield, cancellation and hot config
# --------------------------------------------------------------------------------------


async def test_hallucination_shield_none_calls_neither_mt_nor_tts() -> None:
    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(lambda segment: None)
    mt = FakeMtClient(_clause_script())
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        await _wait_until(lambda: len(asr.calls) == 1)
        await asyncio.sleep(0.05)
        assert mt.calls == []
        assert tts.calls == []
        assert orchestrator.stats().utterances_completed == 0
        assert orchestrator.stats().state is SessionState.RUNNING
    finally:
        await orchestrator.stop_session()


async def test_barge_in_cancels_turn_and_session_keeps_working() -> None:
    call_count = 0

    async def script(text: str, target_lang: LanguageCode) -> Any:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            yield _mt_token("Xin chào các bạn, ", "Xin chào các bạn, ")
            await asyncio.Event().wait()
            return
        yield _mt_token("Câu hai, ", "Câu hai, ")
        yield _mt_token("", "Câu hai, xong.", is_final=True)

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(
            segment.segment_id,
            f"utterance {segment.segment_id}",
            is_final=True,
        )
    )
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        await _next_event(events, event_type=SidecarEventType.PARTIAL_MT)
        await orchestrator.cancel_current_utterance()
        await _wait_until(lambda: orchestrator.stats().cancellations == 1)
        assert orchestrator._tts_queue is not None
        assert orchestrator._tts_queue.qsize() == 0
        assert harness.playback is not None and harness.playback.flush_calls >= 1
        assert orchestrator.stats().state is SessionState.RUNNING

        assert harness.ring is not None
        harness.ring.frames.append(_frame(1))
        vad.decisions.append(_final(2))
        final_mt = await _next_event(
            events,
            event_type=SidecarEventType.FINAL_MT,
            predicate=lambda event: event.utterance_id == "utt-2",
        )
        assert final_mt.translated_text == "Câu hai, xong."
        history = orchestrator.get_transcript_history()
        assert history[-1].source_text == "utterance 2"
    finally:
        await orchestrator.stop_session()


async def test_update_config_applies_hot_and_validates_source_mode() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config())
    try:
        updated = _config(
            source_lang=EN,
            target_lang=ZH,
            speed_mode=SpeedMode.BALANCED,
            auto_ducking_enabled=False,
            ducking_level=0.5,
            adaptive_speed_enabled=False,
        )
        status = await orchestrator.update_config(updated)
        assert status.config.target_lang is ZH
        assert vad.mode is SpeedMode.BALANCED
        assert asr.source_lang is EN
        assert harness.playback is not None and harness.playback.adaptive_speed is False
        assert harness.playback is not None
        assert harness.playback.max_queue_seconds == pytest.approx(6.0)
        assert harness.ducker is not None
        assert harness.ducker.enabled is False
        assert harness.ducker.level == 0.5

        with pytest.raises(ValueError, match="source_mode"):
            await orchestrator.update_config(_config(source_mode=AudioSourceMode.BROWSER_TAB))
        assert orchestrator.session_status().config.source_mode is AudioSourceMode.MICROPHONE
    finally:
        await orchestrator.stop_session()

    with pytest.raises(RuntimeError, match="No active session"):
        await orchestrator.update_config(_config())


async def test_update_config_rejects_process_pid_change_while_capturing() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(
        _config(source_mode=AudioSourceMode.PROCESS_LOOPBACK, target_process_pid=4242)
    )
    try:
        with pytest.raises(ValueError, match="target_process_pid"):
            await orchestrator.update_config(
                _config(source_mode=AudioSourceMode.PROCESS_LOOPBACK, target_process_pid=4343)
            )
        status = await orchestrator.update_config(
            _config(
                source_mode=AudioSourceMode.PROCESS_LOOPBACK,
                target_process_pid=4242,
                ducking_level=0.4,
            )
        )
        assert status.config.target_process_pid == 4242
    finally:
        await orchestrator.stop_session()


async def test_set_glossary_syncs_asr_and_mt_formatter() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    entry = GlossaryEntryDto(
        source_term="zero-shot",
        target_term="không cần huấn luyện",
        source_lang=EN,
        target_lang=VI,
    )
    applied = orchestrator.set_glossary([entry])

    assert applied == [entry]
    assert asr.glossary == [entry]
    assert orchestrator.get_glossary() == [entry]


async def test_ingest_browser_pcm16_only_in_browser_mode() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    assert orchestrator.ingest_browser_pcm16(b"\x00" * 8) == 0

    await orchestrator.start_session(_config(source_mode=AudioSourceMode.BROWSER_TAB))
    try:
        assert orchestrator.ingest_browser_pcm16(b"\x00" * 8) == 4
        assert harness.capture is not None and harness.capture.ingested == [b"\x00" * 8]
    finally:
        await orchestrator.stop_session()

    assert orchestrator.ingest_browser_pcm16(b"\x00" * 8) == 0

    await orchestrator.start_session(_config(source_mode=AudioSourceMode.MICROPHONE))
    try:
        assert orchestrator.ingest_browser_pcm16(b"\x00" * 8) == 0
    finally:
        await orchestrator.stop_session()


# --------------------------------------------------------------------------------------
# Errors and idle status
# --------------------------------------------------------------------------------------


async def test_mt_failure_emits_error_and_keeps_session_running() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        raise MtTranslationError("llama-server HTTP 500")
        yield _mt_token("", "", is_final=True)  # pragma: no cover - generator shape

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Hello again.", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        error = await _next_event(events, event_type=SidecarEventType.ERROR)
        assert "llama-server HTTP 500" in (error.error_message or "")
        assert orchestrator.stats().errors == 1
        assert orchestrator.stats().state is SessionState.RUNNING
        assert tts.calls == []
    finally:
        await orchestrator.stop_session()


async def test_tts_failure_emits_error_and_keeps_session_running() -> None:
    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Hello again.", is_final=True)
    )
    mt = FakeMtClient(_clause_script())
    tts = FakeTtsRouter()
    tts.failure = TtsSynthesisError("voice missing")
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        error = await _next_event(events, event_type=SidecarEventType.ERROR)
        assert "voice missing" in (error.error_message or "")
        assert orchestrator.stats().errors >= 1
        assert orchestrator.stats().state is SessionState.RUNNING
    finally:
        await orchestrator.stop_session()


async def test_session_status_and_stats_before_first_start() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    status = orchestrator.session_status()
    assert status.state is SessionState.IDLE
    assert status.session_id == ""
    assert status.started_at.tzinfo is not None
    assert status.config.source_lang is not status.config.target_lang

    stats = orchestrator.stats()
    assert isinstance(stats, OrchestratorStats)
    assert stats.state is SessionState.IDLE
    assert stats.session_id is None
    assert stats.utterances_completed == 0
    assert stats.dropped_subscriber_events == 0
    assert stats.last_total_ttfa_ms == 0.0


async def test_async_context_manager_stops_session() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    async with orchestrator as active:
        await active.start_session(_config())
    assert orchestrator.session_status().state is SessionState.IDLE
    assert harness.ducker is not None and harness.ducker.stop_calls == 1


# --------------------------------------------------------------------------------------
# ADR-008 semantic coalescing & ToBI boundary pauses
# --------------------------------------------------------------------------------------


class RecordingPauseTtsRouter(FakeTtsRouter):
    """Fake router exposing the ADR-008 pause + predictive speech budget."""

    def __init__(self) -> None:
        super().__init__()
        self.pauses: list[tuple[str, float]] = []
        self.speeds: list[tuple[str, float, float | None]] = []

    def synthesize(
        self,
        text: str,
        target_lang: LanguageCode,
        *,
        speed: float = 1.0,
        on_chunk: Any = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
    ) -> FakeTtsResult:
        self.pauses.append((text, boundary_pause_ms))
        self.speeds.append((text, speed, max_speech_duration_s))
        return super().synthesize(text, target_lang, speed=speed, on_chunk=on_chunk)


async def test_semantic_coalescer_merges_a_cut_vietnamese_question_before_mt() -> None:
    def handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
        if segment.segment_id == 1:
            return _asr_event(
                1,
                "Mọi người đã xem lại bản báo cáo",
                is_final=True,
                language="vi",
                commit_reason="max_duration",
            )
        return _asr_event(2, "của tuần này chưa?", is_final=True, language="vi")

    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token("", "Everyone has reviewed this week's report?", is_final=True)

    vad = FakeVad([_final(1, commit_reason="max_duration"), _final(2)])
    asr = FakeAsrWorker(handler)
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame(), _frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config(source_lang=LanguageCode.VI, target_lang=EN))
    try:
        final_mt = await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        merged = "Mọi người đã xem lại bản báo cáo của tuần này chưa?"
        assert [call["text"] for call in mt.calls] == [merged]
        assert final_mt.source_text == merged
        assert final_mt.utterance_id == "utt-2"
    finally:
        await orchestrator.stop_session()


async def test_semantic_coalescer_flushes_a_held_question_after_the_hold_window() -> None:
    def handler(segment: VadSpeechSegment) -> AsrTranscriptEvent:
        return _asr_event(
            1,
            "Bạn có nghĩ là chúng ta nên",
            is_final=True,
            language="vi",
            commit_reason="max_duration",
        )

    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token("", "Do you think we should go ahead?", is_final=True)

    vad = FakeVad([_final(1, commit_reason="max_duration")])
    asr = FakeAsrWorker(handler)
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config(source_lang=LanguageCode.VI, target_lang=EN))
    try:
        # The held fragment is released by the 750 ms timeout watcher, never lost.
        await _next_event(events, event_type=SidecarEventType.FINAL_MT, timeout=3.0)
        assert len(mt.calls) == 1
        assert mt.calls[0]["text"].endswith("?")
    finally:
        await orchestrator.stop_session()


async def test_tts_loop_applies_clause_and_sentence_boundary_pauses() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token("Xin chào các bạn, ", "Xin chào các bạn, ")
        yield _mt_token(
            "hôm nay trời đẹp.",
            "Xin chào các bạn, hôm nay trời đẹp.",
            is_final=True,
        )

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Hello everyone.", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = RecordingPauseTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        await _wait_until(lambda: len(tts.pauses) == 2)
        assert tts.pauses[0] == (
            "Xin chào các bạn,",
            compute_boundary_pause_ms("Xin chào các bạn,", is_utterance_final=False, speed=1.35),
        )
        assert tts.pauses[1] == (
            "hôm nay trời đẹp.",
            compute_boundary_pause_ms("hôm nay trời đẹp.", is_utterance_final=True, speed=1.35),
        )
    finally:
        await orchestrator.stop_session()


async def test_tts_loop_adds_the_longer_question_boundary_pause() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        question = "Bạn đã xem lại báo cáo chưa?"
        yield _mt_token(question, question, is_final=True)

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Did you review the report?", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = RecordingPauseTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        await _wait_until(lambda: len(tts.pauses) == 1)
        assert tts.pauses[0] == (
            "Bạn đã xem lại báo cáo chưa?",
            compute_boundary_pause_ms(
                "Bạn đã xem lại báo cáo chưa?", is_utterance_final=True, speed=1.35
            ),
        )
    finally:
        await orchestrator.stop_session()


def test_prosody_speed_compensation_pays_for_the_boundary_pause() -> None:
    orchestrator, _ = _build(
        vad=FakeVad(),
        asr=FakeAsrWorker(_echo_final()),
        mt=FakeMtClient(lambda text, target: None),
        tts=FakeTtsRouter(),
    )
    assert orchestrator._prosody_compensated_speed("Xin chào các bạn.", 1.0, 0.0) == 1.0
    sentence = orchestrator._prosody_compensated_speed("Xin chào các bạn.", 1.0, 260.0)
    assert 1.0 < sentence <= 1.55
    capped = orchestrator._prosody_compensated_speed("Xin chào.", 1.5, 320.0)
    assert capped <= 1.55


def test_continuation_hold_budget_adapts_to_the_measured_ttfa() -> None:
    orchestrator, _ = _build(
        vad=FakeVad(),
        asr=FakeAsrWorker(_echo_final()),
        mt=FakeMtClient(lambda text, target: None),
        tts=FakeTtsRouter(),
    )
    assert orchestrator._continuation_hold_budget() == pytest.approx(0.40)
    orchestrator._last_total_ttfa_ms = 560.0
    assert orchestrator._continuation_hold_budget() == pytest.approx(0.36)
    orchestrator._last_total_ttfa_ms = 5_000.0
    assert orchestrator._continuation_hold_budget() == pytest.approx(0.20)


async def test_tts_loop_predicts_the_post_enqueue_queue_budget() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        sentence = "Xin chào các bạn, hôm nay trời đẹp."
        yield _mt_token("Xin chào các bạn, ", "Xin chào các bạn, ")
        yield _mt_token("hôm nay trời đẹp.", sentence, is_final=True)

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Hello everyone.", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = RecordingPauseTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config(adaptive_speed_enabled=True))
    try:
        await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        await _wait_until(lambda: len(tts.speeds) == 2)
        _, clause_speed, clause_budget = tts.speeds[0]
        _, final_speed, final_budget = tts.speeds[1]
        clause_pause = compute_boundary_pause_ms(
            "Xin chào các bạn,", is_utterance_final=False, speed=1.35
        )
        final_pause = compute_boundary_pause_ms(
            "hôm nay trời đẹp.", is_utterance_final=True, speed=1.35
        )
        assert clause_budget == pytest.approx(0.90 - clause_pause / 1000.0)
        assert final_budget == pytest.approx(0.90 - final_pause / 1000.0)
        assert clause_speed > 1.0
        assert final_speed > 1.0
        assert final_speed <= 1.55
    finally:
        await orchestrator.stop_session()


async def test_tts_loop_uses_congested_pause_floors_and_minimum_budget() -> None:
    congested = FakePlayback([])
    congested.queued = 0.70

    async def script(text: str, target_lang: LanguageCode) -> Any:
        sentence = "Xin chào các bạn, hôm nay trời đẹp."
        yield _mt_token("Xin chào các bạn, ", "Xin chào các bạn, ")
        yield _mt_token("hôm nay trời đẹp.", sentence, is_final=True)

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Hello everyone.", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = RecordingPauseTtsRouter()
    orchestrator, _ = _build(
        vad=vad,
        asr=asr,
        mt=mt,
        tts=tts,
        frames=[_frame()],
        playback_factory_override=lambda config: congested,
    )
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config(adaptive_speed_enabled=True))
    try:
        await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        await _wait_until(lambda: len(tts.pauses) == 2)
        final_text, final_pause = tts.pauses[1]
        assert final_text == "hôm nay trời đẹp."
        assert 180.0 <= final_pause < 260.0
        assert tts.speeds[1][2] == pytest.approx(0.30)
    finally:
        await orchestrator.stop_session()


async def test_tts_loop_never_boosts_speed_when_adaptive_speed_is_disabled() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token(
            "Bạn đã xem lại báo cáo chưa?",
            "Bạn đã xem lại báo cáo chưa?",
            is_final=True,
        )

    vad = FakeVad([_final(1)])
    asr = FakeAsrWorker(
        lambda segment: _asr_event(segment.segment_id, "Did you review it?", is_final=True)
    )
    mt = FakeMtClient(script)
    tts = RecordingPauseTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts, frames=[_frame()])
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config(adaptive_speed_enabled=False))
    try:
        await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        await _wait_until(lambda: len(tts.speeds) == 1)
        text, speed, budget = tts.speeds[0]
        assert text == "Bạn đã xem lại báo cáo chưa?"
        assert speed == pytest.approx(1.0)
        assert budget is None
        assert tts.pauses[0][1] == 320.0
    finally:
        await orchestrator.stop_session()


async def test_duplicate_asr_echo_is_suppressed_within_three_seconds() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(_clause_script())
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config())
    try:
        orchestrator._handle_final_event(
            _asr_event(1, "Quarterly revenue increased.", is_final=True)
        )
        orchestrator._handle_final_event(
            _asr_event(2, "quarterly revenue increased", is_final=True)
        )
        await _wait_until(lambda: len(mt.calls) >= 1)
        await asyncio.sleep(0.2)
        assert len(mt.calls) == 1
        assert orchestrator._dropped_echo_finals == 1

        orchestrator._last_final_at_s -= 4.0
        orchestrator._context_manager.clear()
        orchestrator._handle_final_event(
            _asr_event(3, "Quarterly revenue increased.", is_final=True)
        )
        await _wait_until(lambda: len(mt.calls) == 2)
    finally:
        await orchestrator.stop_session()

# --------------------------------------------------------------------------------------
# ADR-010 cabin-interpreting discourse integration
# --------------------------------------------------------------------------------------


async def test_salami_continuation_glues_chunks_and_keeps_short_context() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        if text.startswith("The committee"):
            line = "Ủy ban đã xem xét các báo cáo tác động môi trường."
        else:
            line = "quyết định hoãn dự án."
        yield _mt_token(line, line, is_final=True)

    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        orchestrator._handle_final_event(
            _asr_event(
                1,
                "The committee, which has been reviewing the environmental impact "
                "reports submitted by regional agencies over the past six months,",
                is_final=True,
                commit_reason="max_duration",
            )
        )
        orchestrator._handle_final_event(
            _asr_event(2, "decided to postpone.", is_final=True)
        )
        final_mt = await _next_event(
            events,
            event_type=SidecarEventType.FINAL_MT,
            predicate=lambda event: event.utterance_id == "utt-2",
        )
        assert final_mt.translated_text == "nên quyết định hoãn dự án."
        # ADR-011: a short continuation (<= 5 words) NEVER passes prior context.
        assert "context_turns" not in mt.calls[1]["extra"]
        assert mt.calls[1]["extra"]["is_continuation_from_previous"] is True
        expected = "nên quyết định hoãn dự án."
        # ADR-012 ULTRA_FAST chunks the 5-word reply into 4 + 1 spoken clauses.
        await _wait_until(
            lambda: len(tts.calls) == 4
            and " ".join(text for text, _l, _s in tts.calls[-2:]) == expected
        )
        assert " ".join(text for text, _l, _s in tts.calls[-2:]) == expected
        assert orchestrator.get_transcript_history()[-1].translated_text == (
            "nên quyết định hoãn dự án."
        )
    finally:
        await orchestrator.stop_session()


async def test_seamless_pivot_prepends_zero_apology_cue() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        if text.startswith("Many people"):
            line = "Nhiều người tin chính sách này sẽ giảm chi phí ngay lập tức."
        else:
            line = "hoàn toàn là lầm tưởng."
        yield _mt_token(line, line, is_final=True)

    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        orchestrator._handle_final_event(
            _asr_event(
                1,
                "Many people believe this policy will reduce costs immediately.",
                is_final=True,
            )
        )
        orchestrator._handle_final_event(
            _asr_event(2, "is a complete myth.", is_final=True)
        )
        final_mt = await _next_event(
            events,
            event_type=SidecarEventType.FINAL_MT,
            predicate=lambda event: event.utterance_id == "utt-2",
        )
        assert final_mt.translated_text == "nhưng thực tế hoàn toàn là lầm tưởng."
        lowered = final_mt.translated_text.casefold()
        for apology in ("xin lỗi", "sorry", "抱歉"):
            assert apology not in lowered
    finally:
        await orchestrator.stop_session()


async def test_prosodic_suspension_flag_reaches_tts_for_open_chunk() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        line = "Mặc dù kế hoạch tốt,"
        yield _mt_token(line, line, is_final=True)

    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config())
    try:
        orchestrator._handle_final_event(
            _asr_event(
                1,
                "Although the plan looked good,",
                is_final=True,
                commit_reason="max_duration",
            )
        )
        # ADR-012 ULTRA_FAST chunks the 5-word open clause into 4 + 1; only the
        # final continuation chunk carries the open-continuation suspension flag.
        await _wait_until(lambda: len(tts.extra_calls) == 2)
        assert tts.extra_calls[0]["is_continuation_open"] is False
        call = tts.extra_calls[-1]
        assert call["is_continuation_open"] is True
        assert 50.0 <= call["boundary_pause_ms"] <= 75.0
    finally:
        await orchestrator.stop_session()


# --------------------------------------------------------------------------------------
# ADR-011 anti-replay, spoken economy & voice hot switch
# --------------------------------------------------------------------------------------


async def test_medium_continuation_strips_replayed_prefix_and_condenses_tts() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        if text.startswith("These"):
            line = "Những biến đổi này vẫn còn là một bí ẩn."
        else:
            line = "Những biến đổi này vẫn là bí ẩn ở nhiều khía cạnh."
        yield _mt_token(line, line, is_final=True)

    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        orchestrator._handle_final_event(
            _asr_event(1, "These transformations are still a mystery.", is_final=True)
        )
        await _next_event(
            events,
            event_type=SidecarEventType.FINAL_MT,
            predicate=lambda event: event.utterance_id == "utt-1",
        )
        orchestrator._handle_final_event(
            _asr_event(
                2,
                "and these transformations still remain unclear in many ways.",
                is_final=True,
            )
        )
        final_mt = await _next_event(
            events,
            event_type=SidecarEventType.FINAL_MT,
            predicate=lambda event: event.utterance_id == "utt-2",
        )
        assert "context_turns" in mt.calls[1]["extra"]
        assert final_mt.translated_text == "ở nhiều khía cạnh."
        await _wait_until(lambda: "ở nhiều khía cạnh." in [text for text, _l, _s in tts.calls])
        second_utterance_spoken = [text for text, _l, _s in tts.calls][-1:]
        assert second_utterance_spoken == ["ở nhiều khía cạnh."]
        assert all("Những biến đổi này" not in text for text in second_utterance_spoken)
    finally:
        await orchestrator.stop_session()


async def test_spoken_lexical_economy_reaches_tts_and_final_mt() -> None:
    line = "Tiến hành xem xét tài liệu ngay."

    async def script(text: str, target_lang: LanguageCode) -> Any:
        yield _mt_token(line, line, is_final=True)

    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    await orchestrator.start_session(_config())
    try:
        orchestrator._handle_final_event(
            _asr_event(1, "Review the documents right away.", is_final=True)
        )
        final_mt = await _next_event(events, event_type=SidecarEventType.FINAL_MT)
        expected = "Xem xét tài liệu ngay."
        assert final_mt.translated_text == expected
        await _wait_until(
            lambda: " ".join(text for text, _l, _s in tts.calls) == expected
        )
        spoken_text = " ".join(text for text, _l, _s in tts.calls)
        assert spoken_text == expected
        assert "tiến hành" not in spoken_text
        assert orchestrator.get_transcript_history()[-1].translated_text == expected
    finally:
        await orchestrator.stop_session()


async def test_update_config_hot_switches_tts_voice_without_restart() -> None:
    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(lambda text, target: None)
    tts = FakeTtsRouter()
    orchestrator, _ = _build(vad=vad, asr=asr, mt=mt, tts=tts)

    await orchestrator.start_session(_config(tts_voice_id="vi_vieneu_xuantien"))
    try:
        started = orchestrator.session_status()
        assert tts.voice_calls[-1] == ("vi_vieneu_xuantien", VI)
        status = await orchestrator.update_config(
            _config(tts_voice_id="vi_vieneu_adam")
        )
        assert status.state is SessionState.RUNNING
        assert status.session_id == started.session_id
        assert status.config.tts_voice_id == "vi_vieneu_adam"
        assert tts.voice_calls[-1] == ("vi_vieneu_adam", VI)
    finally:
        await orchestrator.stop_session()


async def test_stable_2_3s_locks_tts_speed_and_widens_context_and_buffers() -> None:
    async def script(text: str, target_lang: LanguageCode) -> Any:
        reply = f"Bản dịch đầy đủ cho câu: {text}"
        yield _mt_token(reply, reply, is_final=True)

    vad = FakeVad()
    asr = FakeAsrWorker(_echo_final())
    mt = FakeMtClient(script)
    tts = FakeTtsRouter()
    orchestrator, harness = _build(vad=vad, asr=asr, mt=mt, tts=tts)
    events = orchestrator.subscribe_events()

    cfg = _config(
        speed_mode=SpeedMode.STABLE_2_3S,
        adaptive_speed_enabled=False,
        tts_speed=0.85,
    )
    await orchestrator.start_session(cfg)
    try:
        assert vad.mode is SpeedMode.STABLE_2_3S
        assert harness.playback is not None
        assert harness.playback.adaptive_speed is False
        assert harness.playback.max_queue_seconds == pytest.approx(8.0)
        assert orchestrator._continuation_hold_budget() == pytest.approx(1.0)

        for idx in range(1, 5):
            orchestrator._handle_final_event(
                _asr_event(
                    idx,
                    f"Sentence number {idx} with enough words to carry full context cleanly.",
                    is_final=True,
                )
            )
            await _next_event(
                events,
                event_type=SidecarEventType.FINAL_MT,
                predicate=lambda event, expected=f"utt-{idx}": event.utterance_id == expected,
            )

        await _wait_until(lambda: len(tts.calls) >= 4)
        # Every synthesized clause is strictly locked to 0.85x (no WSOLA/prosody speedup).
        assert all(speed == pytest.approx(0.85) for _text, _lang, speed in tts.calls)
        # 4th turn receives 3 prior context turns in STABLE_2_3S (vs 2 in legacy modes).
        assert len(mt.calls[3]["extra"]["context_turns"]) == 3
    finally:
        await orchestrator.stop_session()
