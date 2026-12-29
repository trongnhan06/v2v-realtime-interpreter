"""Tests for the Phase 2 capture sources (``P2-T02``).

Covers the echo-loop guards and lifecycle of :class:`ProcessLoopbackCapture`
(blocks, counters, EOF/FAILURE/CANCELLED handling, idempotent stop), the
microphone's 16 kHz → native-rate fallback and callback safety, the browser
PCM16 ingestor, the unified factory, and two live Windows probes: real WASAPI
per-process loopback on a silent child PID (0% bleed) and a real microphone.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_audio_capture.py -v
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.audio.capture import (  # noqa: E402  (the path bootstrap must run first)
    AudioCaptureError,
    BrowserTabAudioIngestor,
    CaptureStats,
    MicrophoneCapture,
    ProcessLoopbackCapture,
    create_capture_source,
)
from app.audio.noise_suppression import StreamingMicNoiseSuppressor  # noqa: E402
from app.audio.ring_buffer import (  # noqa: E402
    FRAME_SAMPLES,
    TARGET_SAMPLE_RATE_HZ,
    AudioFrame,
    AudioRingBuffer,
    compute_rms_dbfs,
)
from app.core.schemas import (  # noqa: E402
    AudioSourceMode,
    LanguageCode,
    SessionConfigDto,
    SpeedMode,
)

LIVE = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only audio stack")


class _FakeCancellation:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def is_cancelled(self) -> bool:
        return self.cancelled


class _FakeBlock:
    def __init__(self, samples: Any, *, rate: int = 16000, channels: int = 1) -> None:
        self._samples = np.asarray(samples, dtype=np.float32)
        self.rate = rate
        self.channels = channels
        self.frames = int(self._samples.shape[0])

    def to_numpy(self, copy: bool = True) -> np.ndarray:
        return self._samples.copy() if copy else self._samples


class _FakeOutcome:
    def __init__(self, blocks: Any = (), reason: str = "timeout", failure: str | None = None):
        self.blocks = list(blocks)
        self.reason = reason
        self.failure = failure


class _FakeLoopbackStream:
    """Feed scripted outcomes, then idle with TIMEOUT until the read is cancelled."""

    def __init__(self, outcomes: Any = (), *, read_error: Exception | None = None) -> None:
        self._outcomes = list(outcomes)
        self._read_error = read_error
        self.stop_modes: list[Any] = []
        self.cleanups = 0

    def read(self, frames: int, timeout_ms: int, cancel: Any) -> _FakeOutcome:
        if self._read_error is not None:
            raise self._read_error
        if self._outcomes:
            return self._outcomes.pop(0)
        if cancel is not None and cancel.is_cancelled():
            return _FakeOutcome(reason="cancelled")
        time.sleep(0.002)
        return _FakeOutcome(reason="timeout")

    def stop(self, mode: Any = None) -> None:
        self.stop_modes.append(mode)

    def wait_cleanup(self) -> bool:
        self.cleanups += 1
        return True


class _FakeMicStream:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.started = 0
        self.stopped = 0
        self.closed = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def close(self) -> None:
        self.closed += 1


class _OverflowStatus:
    input_overflow = True


def _wait_until(predicate: Any, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _session_config(
    mode: AudioSourceMode,
    *,
    pid: int | None = None,
    device: int | None = None,
) -> SessionConfigDto:
    return SessionConfigDto(
        source_mode=mode,
        target_process_pid=pid,
        input_device_id=device,
        output_device_id=None,
        source_lang=LanguageCode.EN,
        target_lang=LanguageCode.VI,
        speed_mode=SpeedMode.ULTRA_FAST,
        auto_ducking_enabled=True,
        ducking_level=0.25,
        adaptive_speed_enabled=True,
    )


# ----------------------------------------------------------- echo-loop guards


def test_process_loopback_rejects_self_pid_and_system_pids() -> None:
    ring = AudioRingBuffer(1.0)
    with pytest.raises(ValueError, match="greater than"):
        ProcessLoopbackCapture(4, ring)
    with pytest.raises(ValueError, match="echo-loop"):
        ProcessLoopbackCapture(os.getpid(), ring)
    with pytest.raises(ValueError, match="echo-loop"):
        ProcessLoopbackCapture(4242, ring, self_pid=4242)
    with pytest.raises(ValueError, match="scope"):
        ProcessLoopbackCapture(1234, ring, scope="session")


# ------------------------------------------------------ per-process loopback


def test_process_loopback_pushes_blocks_and_counts() -> None:
    ring = AudioRingBuffer(1.0)
    fake_cancel = _FakeCancellation()
    tone = np.full(FRAME_SAMPLES, 0.25, dtype=np.float32)
    stream = _FakeLoopbackStream(
        [
            _FakeOutcome(
                blocks=[
                    _FakeBlock(tone, rate=16000, channels=1),
                    _FakeBlock(np.zeros((1536, 2), dtype=np.float32), rate=48000, channels=2),
                ],
                reason="complete",
            )
        ]
    )
    capture = ProcessLoopbackCapture(
        4242,
        ring,
        stream_factory=lambda **kwargs: stream,
        cancellation_factory=lambda: fake_cancel,
    )

    capture.start()
    frame = ring.read_frame(timeout_s=1.0)

    assert capture.is_running
    assert any(
        thread.name == "wasapi-loopback-pid-4242" for thread in threading.enumerate()
    )
    assert frame is not None
    assert frame.samples.shape == (FRAME_SAMPLES,)
    assert _wait_until(lambda: capture.stats().blocks_received == 2)

    capture.stop()
    stats = capture.stats()
    assert stats.running is False
    assert stats.samples_pushed == FRAME_SAMPLES * 2
    assert stats.sample_rate_hz == 48000
    assert stats.channels == 2
    assert stats.last_error is None
    assert fake_cancel.cancelled is True
    assert len(stream.stop_modes) == 1
    assert stream.cleanups == 1
    assert not any(
        thread.name == "wasapi-loopback-pid-4242" for thread in threading.enumerate()
    )


def test_process_loopback_stop_is_idempotent() -> None:
    ring = AudioRingBuffer(1.0)
    stream = _FakeLoopbackStream()
    capture = ProcessLoopbackCapture(4243, ring, stream_factory=lambda **kwargs: stream)

    capture.start()
    capture.start()
    capture.stop()
    capture.stop()

    assert capture.stats().running is False
    assert len(stream.stop_modes) == 1
    assert stream.cleanups == 1
    assert not any(
        thread.name == "wasapi-loopback-pid-4243" for thread in threading.enumerate()
    )


def test_process_loopback_eof_reports_error_and_cleans_up() -> None:
    errors: list[str] = []
    stream = _FakeLoopbackStream([_FakeOutcome(reason="eof")])
    capture = ProcessLoopbackCapture(
        4244,
        AudioRingBuffer(1.0),
        stream_factory=lambda **kwargs: stream,
        on_error=errors.append,
    )

    capture.start()
    assert _wait_until(lambda: not capture.stats().running)

    stats = capture.stats()
    assert stats.last_error is not None and "exited" in stats.last_error
    assert len(errors) == 1 and "4244" in errors[0]
    assert len(stream.stop_modes) == 1
    assert stream.cleanups == 1

    capture.stop()
    assert stream.cleanups == 1


def test_process_loopback_failure_and_read_errors_are_reported() -> None:
    failure_errors: list[str] = []
    failure_stream = _FakeLoopbackStream(
        [_FakeOutcome(reason="failure", failure="backend")]
    )
    failure_capture = ProcessLoopbackCapture(
        4245,
        AudioRingBuffer(1.0),
        stream_factory=lambda **kwargs: failure_stream,
        on_error=failure_errors.append,
    )
    failure_capture.start()
    assert _wait_until(lambda: not failure_capture.stats().running)
    assert "failure" in (failure_capture.stats().last_error or "").lower()
    assert "backend" in failure_errors[0]
    failure_capture.stop()

    read_errors: list[str] = []
    broken_stream = _FakeLoopbackStream(read_error=RuntimeError("device unplugged"))
    broken_capture = ProcessLoopbackCapture(
        4246,
        AudioRingBuffer(1.0),
        stream_factory=lambda **kwargs: broken_stream,
        on_error=read_errors.append,
    )
    broken_capture.start()
    assert _wait_until(lambda: not broken_capture.stats().running)
    assert "device unplugged" in (broken_capture.stats().last_error or "")
    assert len(read_errors) == 1
    broken_capture.stop()


def test_process_loopback_context_manager_starts_and_stops() -> None:
    ring = AudioRingBuffer(1.0)
    stream = _FakeLoopbackStream()
    capture = ProcessLoopbackCapture(4247, ring, stream_factory=lambda **kwargs: stream)

    with capture as entered:
        assert entered is capture
        assert capture.is_running

    assert capture.is_running is False
    assert stream.cleanups == 1


def test_process_loopback_skips_empty_blocks_and_counts_bad_blocks() -> None:
    ring = AudioRingBuffer(1.0)
    stream = _FakeLoopbackStream(
        [
            _FakeOutcome(
                blocks=[_FakeBlock(np.zeros(0, dtype=np.float32)), _FakeBlock(np.zeros(256))],
                reason="boundary",
            )
        ]
    )
    capture = ProcessLoopbackCapture(4248, ring, stream_factory=lambda **kwargs: stream)

    capture.start()
    assert _wait_until(lambda: capture.stats().blocks_received == 1)
    capture.stop()

    stats = capture.stats()
    assert stats.blocks_received == 1
    assert stats.samples_pushed == 256
    assert stats.dropped_or_malformed == 0


# ------------------------------------------------------------------ microphone


def test_microphone_opens_at_16k_and_counts_callbacks() -> None:
    ring = AudioRingBuffer(1.0)
    created: list[_FakeMicStream] = []

    def factory(**kwargs: Any) -> _FakeMicStream:
        stream = _FakeMicStream(**kwargs)
        created.append(stream)
        return stream

    mic = MicrophoneCapture(ring, device_id=7, stream_factory=factory)

    with mic as running:
        assert running is mic
        assert mic.is_running
        assert mic.active_sample_rate == 16000
        assert created[0].kwargs["device"] == 7
        assert created[0].kwargs["samplerate"] == 16000
        assert created[0].kwargs["channels"] == 1
        assert created[0].kwargs["dtype"] == "float32"
        assert created[0].kwargs["blocksize"] == FRAME_SAMPLES

        callback = created[0].kwargs["callback"]
        callback(np.full((512, 1), 0.1, dtype=np.float32), 512, None, None)
        callback(np.full((512, 1), 0.2, dtype=np.float32), 512, None, _OverflowStatus())

    stats = mic.stats()
    assert stats.running is False
    assert stats.blocks_received == 2
    assert stats.samples_pushed == 1024
    assert stats.input_overflows == 1
    assert stats.last_error is None
    assert created[0].started == 1
    assert created[0].stopped == 1
    assert created[0].closed == 1


def test_microphone_falls_back_to_native_sample_rate() -> None:
    ring = AudioRingBuffer(2.0)
    attempts: list[dict[str, Any]] = []
    created: list[_FakeMicStream] = []

    def factory(**kwargs: Any) -> _FakeMicStream:
        attempts.append(kwargs)
        if kwargs["samplerate"] == 16000:
            raise RuntimeError("Invalid sample rate")
        stream = _FakeMicStream(**kwargs)
        created.append(stream)
        return stream

    mic = MicrophoneCapture(
        ring,
        device_id=3,
        device_info_fn=lambda device: {"default_samplerate": 44100.0},
        stream_factory=factory,
    )

    mic.start()
    assert [attempt["samplerate"] for attempt in attempts] == [16000, 44100]
    assert attempts[1]["blocksize"] == 1411
    assert mic.active_sample_rate == 44100

    callback = created[0].kwargs["callback"]
    callback(np.zeros((441, 1), dtype=np.float32), 441, None, None)
    assert mic.stats().samples_pushed == 160

    mic.stop()
    assert created[0].closed == 1
    assert mic.stats().running is False


def test_microphone_failures_raise_audio_capture_error() -> None:
    def always_fail(**kwargs: Any) -> _FakeMicStream:
        raise RuntimeError("WASAPI refused")

    with pytest.raises(AudioCaptureError, match="16000"):
        MicrophoneCapture(
            AudioRingBuffer(1.0),
            device_info_fn=lambda device: {"default_samplerate": 16000.0},
            stream_factory=always_fail,
        ).start()

    def broken_info(device: int | None) -> dict[str, Any]:
        raise OSError("device gone")

    with pytest.raises(AudioCaptureError, match="16000"):
        MicrophoneCapture(
            AudioRingBuffer(1.0),
            device_info_fn=broken_info,
            stream_factory=always_fail,
        ).start()


def test_microphone_callback_survives_bad_input() -> None:
    ring = AudioRingBuffer(1.0)
    created: list[_FakeMicStream] = []
    errors: list[str] = []

    def factory(**kwargs: Any) -> _FakeMicStream:
        stream = _FakeMicStream(**kwargs)
        created.append(stream)
        return stream

    mic = MicrophoneCapture(ring, stream_factory=factory, on_error=errors.append)
    mic.start()
    callback = created[0].kwargs["callback"]
    callback(np.array([[np.nan]], dtype=np.float32), 1, None, None)

    stats = mic.stats()
    assert stats.dropped_or_malformed == 1
    assert stats.last_error is not None and "callback" in stats.last_error.lower()
    assert len(errors) == 1
    assert mic.is_running
    assert created[0].stopped == 0

    mic.stop()


# --------------------------------------------------------------- browser tab


def test_browser_ingestor_streams_pcm16_and_guards_state() -> None:
    ring = AudioRingBuffer(1.0)
    ingestor = BrowserTabAudioIngestor(ring)

    assert ingestor.ingest_pcm16(b"\x00\x00" * FRAME_SAMPLES) == 0
    assert ingestor.stats().dropped_or_malformed == 1

    ingestor.start()
    payload = (np.full(FRAME_SAMPLES, 0.25, dtype=np.float32) * 32767.0).astype("<i2")
    assert ingestor.ingest_pcm16(payload.tobytes()) == FRAME_SAMPLES
    frame = ring.read_frame(timeout_s=0.2)
    assert frame is not None
    assert frame.rms_dbfs == pytest.approx(-12.04, abs=0.1)

    assert ingestor.ingest_pcm16(b"") == 0
    stats = ingestor.stats()
    assert stats.blocks_received == 1
    assert stats.samples_pushed == FRAME_SAMPLES
    assert stats.running is True

    ingestor.stop()
    ingestor.stop()
    assert ingestor.stats().running is False
    assert ingestor.ingest_pcm16(payload.tobytes()) == 0
    assert ingestor.stats().dropped_or_malformed == 2


def test_browser_ingestor_rejects_malformed_multichannel_packets() -> None:
    ring = AudioRingBuffer(1.0)
    ingestor = BrowserTabAudioIngestor(ring, sample_rate_hz=16000, channels=2)
    ingestor.start()

    assert ingestor.ingest_pcm16(b"\x00\x00\x00") == 0
    stats = ingestor.stats()
    assert stats.dropped_or_malformed == 1
    assert stats.last_error is not None and "Malformed" in stats.last_error

    assert ingestor.ingest_pcm16(b"\x00\x00\x00\x00") == 1
    assert ingestor.stats().blocks_received == 1
    ingestor.stop()


# -------------------------------------------------------------------- factory


def test_create_capture_source_routes_all_modes() -> None:
    ring = AudioRingBuffer(1.0)

    loopback = create_capture_source(
        _session_config(AudioSourceMode.PROCESS_LOOPBACK, pid=4249), ring
    )
    assert isinstance(loopback, ProcessLoopbackCapture)
    assert loopback.target_pid == 4249

    mic = create_capture_source(_session_config(AudioSourceMode.MICROPHONE, device=5), ring)
    assert isinstance(mic, MicrophoneCapture)

    browser = create_capture_source(_session_config(AudioSourceMode.BROWSER_TAB), ring)
    assert isinstance(browser, BrowserTabAudioIngestor)

    with pytest.raises(ValueError, match="target_process_pid"):
        create_capture_source(_session_config(AudioSourceMode.PROCESS_LOOPBACK), ring)


def test_capture_stats_snapshot_is_immutable() -> None:
    stats = CaptureStats(
        source_mode=AudioSourceMode.BROWSER_TAB,
        running=True,
        samples_pushed=10,
        blocks_received=1,
        dropped_or_malformed=0,
        input_overflows=0,
        sample_rate_hz=16000,
        channels=1,
        last_error=None,
    )
    with pytest.raises(FrozenInstanceError):
        stats.samples_pushed = 11  # type: ignore[misc]


# ------------------------------------------------------------- live Windows


@LIVE
def test_live_process_loopback_captures_silence_without_echo() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    ring = AudioRingBuffer(5.0)
    capture = ProcessLoopbackCapture(child.pid, ring, silence_on_idle=True)
    try:
        started_at = time.perf_counter()
        capture.start()
        frame = ring.read_frame(timeout_s=1.5)
        elapsed = time.perf_counter() - started_at

        assert capture.is_running
        assert frame is not None
        assert elapsed < 1.5
        assert frame.samples.shape == (FRAME_SAMPLES,)
        assert frame.rms_dbfs <= -90.0
        assert capture.stats().blocks_received >= 1

        stop_started_at = time.perf_counter()
        capture.stop()
        stop_elapsed = time.perf_counter() - stop_started_at
        assert stop_elapsed < 2.5
        assert capture.stats().running is False
        assert not any(
            thread.name == f"wasapi-loopback-pid-{child.pid}"
            for thread in threading.enumerate()
        )
    finally:
        capture.stop()
        child.terminate()
        child.wait(timeout=5.0)
    assert child.poll() is not None


@LIVE
@pytest.mark.filterwarnings("ignore:Setting the shape on a NumPy array:DeprecationWarning")
def test_live_microphone_captures_frames_and_stops() -> None:
    ring = AudioRingBuffer(2.0)
    microphone = MicrophoneCapture(ring)
    started_at = time.perf_counter()
    try:
        microphone.start()
        start_elapsed = time.perf_counter() - started_at

        assert microphone.is_running
        assert microphone.active_sample_rate in (16000, 44100, 48000)
        frame = ring.read_frame(timeout_s=2.0)
        assert frame is not None
        assert frame.samples.shape == (FRAME_SAMPLES,)
        assert start_elapsed < 3.0
        assert microphone.stats().blocks_received >= 1
    finally:
        microphone.stop()
    assert microphone.is_running is False
    assert microphone.stats().running is False


# ------------------------------------------------ CPU active mic noise filter


def test_mic_noise_suppressor_attenuates_hum_and_fan_noise_while_preserving_speech() -> None:
    suppressor = StreamingMicNoiseSuppressor()
    rng = np.random.default_rng(2026)

    # 1. Stationary 50 Hz mains hum + wideband fan noise for 16 frames (~512 ms).
    t_total = np.arange(FRAME_SAMPLES * 24, dtype=np.float64) / TARGET_SAMPLE_RATE_HZ
    hum = 0.08 * np.sin(2.0 * np.pi * 50.0 * t_total)
    fan = rng.normal(0.0, 0.025, size=t_total.size)
    noise_signal = (hum + fan).astype(np.float32)

    noise_outputs: list[np.ndarray] = []
    for idx in range(16):
        chunk = noise_signal[idx * FRAME_SAMPLES : (idx + 1) * FRAME_SAMPLES]
        noise_outputs.append(suppressor.process_frame(chunk))

    raw_noise_dbfs = compute_rms_dbfs(noise_signal[8 * FRAME_SAMPLES : 16 * FRAME_SAMPLES])
    clean_noise_dbfs = compute_rms_dbfs(np.concatenate(noise_outputs[8:]))
    assert clean_noise_dbfs <= raw_noise_dbfs - 10.0

    # 2. Speech-band burst (440 Hz + 880 Hz) over the same noise floor stays strong.
    speech_outputs: list[np.ndarray] = []
    for idx in range(16, 24):
        sl = slice(idx * FRAME_SAMPLES, (idx + 1) * FRAME_SAMPLES)
        voice = (
            0.35 * np.sin(2.0 * np.pi * 440.0 * t_total[sl])
            + 0.15 * np.sin(2.0 * np.pi * 880.0 * t_total[sl])
        ).astype(np.float32)
        speech_outputs.append(suppressor.process_frame(noise_signal[sl] + voice))

    speech_out = np.concatenate(speech_outputs[2:])
    assert speech_out.dtype == np.float32
    assert np.all(np.isfinite(speech_out))
    assert compute_rms_dbfs(speech_out) > clean_noise_dbfs + 14.0

    suppressor.reset()
    with pytest.raises(ValueError, match="512"):
        suppressor.process_frame(np.zeros(128, dtype=np.float32))
    with pytest.raises(ValueError, match="NaN"):
        bad = np.zeros(FRAME_SAMPLES, dtype=np.float32)
        bad[0] = np.nan
        suppressor.process_frame(bad)


def test_orchestrator_noise_filter_runs_only_for_microphone_when_enabled() -> None:
    from unittest.mock import MagicMock

    from app.orchestrator import PipelineOrchestrator

    orchestrator = PipelineOrchestrator(
        vad=MagicMock(),  # type: ignore[arg-type]
        asr_worker=MagicMock(),  # type: ignore[arg-type]
        mt_client=MagicMock(),  # type: ignore[arg-type]
        tts_router=MagicMock(),  # type: ignore[arg-type]
    )
    t = np.arange(FRAME_SAMPLES, dtype=np.float32) / TARGET_SAMPLE_RATE_HZ
    hum_samples = (0.2 * np.sin(2.0 * np.pi * 50.0 * t)).astype(np.float32)
    frame = AudioFrame(
        samples=hum_samples,
        sequence=1,
        timestamp_s=0.0,
        rms_dbfs=compute_rms_dbfs(hum_samples),
    )

    # Disabled by default -> frame passes through untouched.
    orchestrator._config = _session_config(AudioSourceMode.MICROPHONE)
    assert orchestrator._preprocess_capture_frame(frame) is frame

    # Loopback with flag True -> still bypassed (clean digital source).
    orchestrator._config = _session_config(
        AudioSourceMode.PROCESS_LOOPBACK, pid=4242
    ).model_copy(update={"noise_suppression_enabled": True})
    assert orchestrator._preprocess_capture_frame(frame) is frame

    # Microphone with flag True -> denoiser runs and returns a filtered frame.
    orchestrator._config = _session_config(AudioSourceMode.MICROPHONE).model_copy(
        update={"noise_suppression_enabled": True}
    )
    processed = orchestrator._preprocess_capture_frame(frame)
    assert processed is not frame
    assert processed.samples.shape == (FRAME_SAMPLES,)
    assert processed.samples.dtype == np.float32
    assert not np.array_equal(processed.samples, frame.samples)
