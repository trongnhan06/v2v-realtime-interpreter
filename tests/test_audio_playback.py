"""Tests for the Phase 2 headphone playback engine (``P2-T03``).

Covers the adaptive speed state machine, the pitch-preserving WSOLA time-scaler,
the resample/fade preparation helpers, and :class:`HeadphoneOutputEngine`:
device-rate negotiation with native-rate fallback, FIFO playback into mono and
stereo buffers, bounded-queue drop-oldest behaviour, flush/barge-in, the
off-callback speaking notifier (including a slow ``pycaw``-style listener), and
one live Windows ``sounddevice.OutputStream`` smoke test that plays silence.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_audio_playback.py -v
"""

from __future__ import annotations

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

from app.audio.playback import (  # noqa: E402  (the path bootstrap must run first)
    MAX_SPEED_FACTOR,
    AdaptiveSpeedController,
    AudioPlaybackError,
    HeadphoneOutputEngine,
    PlaybackStats,
    apply_edge_fade,
    prepare_playback_pcm,
    query_default_render_endpoint,
    time_scale_wsola,
)

LIVE = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only audio stack")
DEVICE_48K = {"default_samplerate": 48000.0, "max_output_channels": 2}
_ENGINES: list[HeadphoneOutputEngine] = []


class _FakeOutputStream:
    """Minimal ``sounddevice.OutputStream`` stand-in driven by the test."""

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

    @property
    def callback(self) -> Any:
        return self.kwargs["callback"]


class _StreamFactory:
    def __init__(
        self,
        fail_rates: set[int] | None = None,
        fail_devices: set[int | None] | None = None,
        fail_times: int = 0,
    ) -> None:
        self.created: list[_FakeOutputStream] = []
        self.attempted: list[dict[str, Any]] = []
        self.fail_rates = fail_rates or set()
        self.fail_devices = fail_devices or set()
        self.fail_times = fail_times

    def __call__(self, **kwargs: Any) -> _FakeOutputStream:
        self.attempted.append(kwargs)
        if kwargs["samplerate"] in self.fail_rates:
            raise RuntimeError(f"WASAPI refused {kwargs['samplerate']} Hz")
        if kwargs.get("device") in self.fail_devices:
            raise RuntimeError(f"device {kwargs.get('device')} unavailable")
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("output device is not ready yet")
        stream = _FakeOutputStream(**kwargs)
        self.created.append(stream)
        return stream


class _EndpointProbe:
    """Mutable stand-in for the Windows default render endpoint GUID."""

    def __init__(self, endpoint_id: str = "dev-A", name: str = "Speakers A") -> None:
        self.endpoint_id = endpoint_id
        self.name = name
        self.calls = 0

    def __call__(self) -> tuple[str, str]:
        self.calls += 1
        return (self.endpoint_id, self.name)

    def switch(self, endpoint_id: str, name: str) -> None:
        self.endpoint_id = endpoint_id
        self.name = name


class _DeviceInfo:
    """Mutable PortAudio device descriptor shared by every hot-swap attempt."""

    def __init__(
        self,
        rate: float = 48000.0,
        channels: int = 2,
        name: str = "Speakers A",
    ) -> None:
        self.rate = rate
        self.channels = channels
        self.name = name

    def __call__(self, device_id: int | None) -> dict[str, Any]:
        return {
            "default_samplerate": self.rate,
            "max_output_channels": self.channels,
            "name": self.name,
        }


class _UnderflowStatus:
    output_underflow = True


def _wait_until(predicate: Any, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _tone(sample_rate_hz: int, seconds: float, hz: float = 440.0) -> np.ndarray:
    t = np.arange(round(sample_rate_hz * seconds), dtype=np.float32) / sample_rate_hz
    return (0.6 * np.sin(2.0 * np.pi * hz * t)).astype(np.float32)


def _dominant_frequency(samples: np.ndarray, sample_rate_hz: int) -> float:
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(samples.size)))
    freqs = np.fft.rfftfreq(samples.size, 1.0 / sample_rate_hz)
    return float(freqs[int(np.argmax(spectrum))])


def _engine(
    factory: _StreamFactory,
    *,
    device_info: Any = None,
    **kwargs: Any,
) -> HeadphoneOutputEngine:
    engine = HeadphoneOutputEngine(
        device_info_fn=device_info or (lambda device: dict(DEVICE_48K)),
        stream_factory=factory,
        **kwargs,
    )
    _ENGINES.append(engine)
    return engine


@pytest.fixture(autouse=True)
def _stop_engines() -> Any:
    """Always release output streams, even when an assertion fails mid-test."""
    yield
    while _ENGINES:
        engine = _ENGINES.pop()
        try:
            engine.stop()
        except Exception as exc:  # pragma: no cover - teardown must never raise
            print(f"engine teardown failed: {exc}")


def _drive(stream: _FakeOutputStream, blocks: int, frames: int) -> list[np.ndarray]:
    buffers: list[np.ndarray] = []
    channels = int(stream.kwargs["channels"])
    for _ in range(blocks):
        outdata = np.zeros((frames, channels), dtype=np.float32)
        stream.callback(outdata, frames, None, None)
        buffers.append(outdata.copy())
    return buffers


# ---------------------------------------------------------------- speed state


def test_adaptive_speed_target_regions_and_validation() -> None:
    controller = AdaptiveSpeedController()
    assert MAX_SPEED_FACTOR == 1.55

    assert controller.compute_target_speed(0.0) == pytest.approx(1.0)
    assert controller.compute_target_speed(0.24) == pytest.approx(1.0)
    assert controller.compute_target_speed(0.25) == pytest.approx(1.0)
    assert controller.compute_target_speed(0.525) == pytest.approx(1.11)
    assert controller.compute_target_speed(0.80) == pytest.approx(1.22)
    assert controller.compute_target_speed(1.15) == pytest.approx(1.31)
    assert controller.compute_target_speed(1.5) == pytest.approx(MAX_SPEED_FACTOR)
    assert controller.compute_target_speed(30.0) == pytest.approx(MAX_SPEED_FACTOR)
    # Pure function: reading the target never moves the machine.
    assert controller.current_speed == pytest.approx(1.0)

    # Speaking-rate floor: fast source speech lifts the tempo with an empty queue.
    assert controller.compute_target_speed(
        0.0, source_rate_factor=1.4
    ) == pytest.approx(1.4)
    assert controller.compute_target_speed(
        0.0, source_rate_factor=9.0
    ) == pytest.approx(MAX_SPEED_FACTOR)
    with pytest.raises(ValueError, match="finite"):
        controller.compute_target_speed(0.0, source_rate_factor=float("nan"))

    with pytest.raises(ValueError, match="min_speed"):
        AdaptiveSpeedController(min_speed=1.3, max_speed=1.2)
    with pytest.raises(ValueError, match="min_speed"):
        AdaptiveSpeedController(max_speed=1.6)
    with pytest.raises(ValueError, match="smoothing_alpha"):
        AdaptiveSpeedController(smoothing_alpha=0.0)


def test_adaptive_speed_ema_smoothing_disable_and_reset() -> None:
    controller = AdaptiveSpeedController(smoothing_alpha=0.40)

    speeds = [controller.update(backlog) for backlog in (0.5, 1.2, 1.6, 2.4, 3.5)]
    assert 1.0 < speeds[0] < 1.15
    assert all(earlier < later for earlier, later in zip(speeds, speeds[1:], strict=False))
    assert all(step <= 0.30 for step in np.diff(speeds))
    assert speeds[-1] <= MAX_SPEED_FACTOR
    assert controller.update(3.5) <= MAX_SPEED_FACTOR

    # Upswings are faster than downswings (0.40 * 1.5 up vs 0.40 down).
    proactive = AdaptiveSpeedController()
    up = proactive.update(0.0, source_rate_factor=1.5)
    assert up == pytest.approx(1.30)
    down = proactive.update(0.0, source_rate_factor=1.0)
    assert down == pytest.approx(1.18)

    controller.set_enabled(False)
    assert controller.update(5.0) == pytest.approx(1.0)
    assert controller.enabled is False
    assert controller.compute_target_speed(5.0) == pytest.approx(1.0)

    controller.set_enabled(True)
    controller.update(4.0)
    assert controller.current_speed > 1.0
    controller.reset()
    assert controller.current_speed == pytest.approx(1.0)
    # A fully drained queue snaps the tempo back to exactly 1.0x.
    assert controller.update(0.0) == pytest.approx(1.0)



# --------------------------------------------------------------------- WSOLA


def test_wsola_preserves_pitch_at_155x_linear_compression() -> None:
    sample_rate = 44100
    tone = _tone(sample_rate, 1.0)
    stretched = time_scale_wsola(tone, sample_rate, 1.55)

    assert stretched.dtype == np.float32
    assert stretched.size / tone.size == pytest.approx(1.0 / 1.55, rel=0.03)
    assert _dominant_frequency(stretched, sample_rate) == pytest.approx(440.0, abs=1.5)
    assert np.all(np.isfinite(stretched))
    assert float(np.max(np.abs(stretched))) <= 1.0


def test_wsola_preserves_pitch_while_shortening_440hz_tone() -> None:
    sample_rate = 44100
    tone = _tone(sample_rate, 1.0)
    started_at = time.perf_counter()
    stretched = time_scale_wsola(tone, sample_rate, 1.25)
    elapsed_ms = (time.perf_counter() - started_at) * 1000.0

    assert stretched.dtype == np.float32
    assert stretched.ndim == 1
    assert stretched.size / tone.size == pytest.approx(0.80, rel=0.03)
    assert _dominant_frequency(stretched, sample_rate) == pytest.approx(440.0, abs=12.0)
    assert np.all(np.isfinite(stretched))
    assert float(np.max(np.abs(stretched))) <= 1.0
    assert float(np.max(np.abs(stretched))) > 0.4
    assert elapsed_ms < 250.0


def test_engine_source_rate_factor_lifts_speed_floor_and_resets() -> None:
    engine = _engine(_StreamFactory())
    engine.start()

    assert engine.source_rate_factor == pytest.approx(1.0)
    engine.set_source_rate_factor(1.4)
    assert engine.source_rate_factor == pytest.approx(1.4)
    assert engine.recommended_tts_speed() > 1.1

    engine.set_source_rate_factor(9.0)
    assert engine.source_rate_factor == pytest.approx(MAX_SPEED_FACTOR)
    with pytest.raises(ValueError, match="finite"):
        engine.set_source_rate_factor(float("nan"))

    engine.stop()
    assert engine.source_rate_factor == pytest.approx(1.0)


def test_wsola_preserves_pitch_at_slower_speeds_without_overflow() -> None:
    sample_rate = 44100
    tone = _tone(sample_rate, 1.0)
    for speed in (0.85, 0.90):
        stretched = time_scale_wsola(tone, sample_rate, speed)
        assert stretched.dtype == np.float32
        assert stretched.size / tone.size == pytest.approx(1.0 / speed, rel=0.04)
        assert _dominant_frequency(stretched, sample_rate) == pytest.approx(440.0, abs=12.0)
        assert np.all(np.isfinite(stretched))
        assert float(np.max(np.abs(stretched))) <= 1.0


def test_engine_fixed_speed_locks_when_adaptive_disabled() -> None:
    engine = _engine(_StreamFactory(), adaptive_speed_enabled=False, fixed_speed=0.85)
    engine.start()

    assert engine.fixed_speed == pytest.approx(0.85)
    assert engine.recommended_tts_speed() == pytest.approx(0.85)
    engine.set_source_rate_factor(1.45)
    assert engine.recommended_tts_speed() == pytest.approx(0.85)
    applied = engine.enqueue(
        _tone(24000, 1.0), sample_rate_hz=24000, already_speed_adjusted=True
    )
    assert applied == pytest.approx(0.85)
    assert engine.stats().current_speed == pytest.approx(0.85)

    engine.set_fixed_speed(0.90)
    assert engine.recommended_tts_speed() == pytest.approx(0.90)
    with pytest.raises(ValueError, match="fixed_speed"):
        engine.set_fixed_speed(0.50)

    engine.stop()


def test_engine_playout_prebuffer_holds_until_threshold_or_max_wait() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, channels=1, adaptive_speed_enabled=False)
    engine.set_playout_prebuffer_seconds(0.50, max_wait_seconds=0.20)
    engine.start()
    stream = factory.created[0]

    # Enqueue 0.10 s (< 0.50 s prebuffer): audio stays buffered until max_wait elapses.
    chunk = np.full(4800, 0.25, dtype=np.float32)
    engine.enqueue(chunk, sample_rate_hz=48000, already_speed_adjusted=True)
    assert engine.is_speaking is False

    # First 0.10 s of callbacks output silence while waiting.
    first_wait = _drive(stream, blocks=1, frames=4800)
    assert float(np.max(np.abs(first_wait[0]))) == pytest.approx(0.0)
    assert engine.stats().samples_played == 0

    # After waiting >= max_wait_seconds (0.20 s), playback releases the buffered audio.
    released = _drive(stream, blocks=3, frames=4800)
    assert any(float(np.max(np.abs(buf))) > 0.1 for buf in released)
    assert engine.stats().samples_played == 4800
    engine.stop()


def test_wsola_identity_short_and_invalid_inputs() -> None:
    tone = _tone(24000, 0.5)
    identity = time_scale_wsola(tone, 24000, 1.0)
    assert np.array_equal(identity, tone)
    assert identity is not tone

    short = np.ones(100, dtype=np.float32)
    assert np.array_equal(time_scale_wsola(short, 24000, 1.25), short)

    empty = time_scale_wsola(np.zeros(0, dtype=np.float32), 24000, 1.25)
    assert empty.size == 0

    with pytest.raises(ValueError, match="1-D"):
        time_scale_wsola(np.zeros((10, 2), dtype=np.float32), 24000, 1.25)
    with pytest.raises(ValueError, match="finite"):
        time_scale_wsola(np.array([0.0, np.nan, 0.1], dtype=np.float32), 24000, 1.25)
    with pytest.raises(ValueError, match="speed"):
        time_scale_wsola(tone, 24000, 0.25)
    with pytest.raises(ValueError, match="sample_rate_hz"):
        time_scale_wsola(tone, 0, 1.25)


# ------------------------------------------------------- preparation helpers


def test_apply_edge_fade_tapers_edges_only() -> None:
    signal = np.ones(4410, dtype=np.float32)
    faded = apply_edge_fade(signal, 44100, fade_ms=5.0)

    assert faded[0] == pytest.approx(0.0, abs=1e-6)
    assert faded[-1] == pytest.approx(0.0, abs=1e-6)
    assert faded[220] == pytest.approx(1.0)
    assert faded[2205] == pytest.approx(1.0)
    assert signal[0] == pytest.approx(1.0)  # input untouched

    assert np.array_equal(apply_edge_fade(signal, 44100, fade_ms=0.0), signal)
    tiny = np.ones(3, dtype=np.float32)
    assert apply_edge_fade(tiny, 44100).size == 3
    with pytest.raises(ValueError, match="sample_rate_hz"):
        apply_edge_fade(signal, 0)
    with pytest.raises(ValueError, match="fade_ms"):
        apply_edge_fade(signal, 44100, fade_ms=-1.0)


def test_prepare_playback_pcm_downmixes_resamples_and_applies_gain() -> None:
    sample_rate = 24000
    mono = _tone(sample_rate, 0.5)
    stereo = np.stack([mono, mono], axis=1)

    prepared = prepare_playback_pcm(
        stereo,
        input_sample_rate=sample_rate,
        output_sample_rate=48000,
        speed=1.0,
        gain=0.5,
    )
    assert prepared.ndim == 1
    assert prepared.dtype == np.float32
    assert prepared.size == pytest.approx(24000, rel=0.01)
    assert float(np.max(np.abs(prepared))) <= 0.35  # 0.6 tone * 0.5 gain * fade

    scaled = prepare_playback_pcm(
        mono,
        input_sample_rate=sample_rate,
        output_sample_rate=48000,
        speed=1.25,
    )
    assert scaled.size == pytest.approx(prepared.size / 1.25, rel=0.05)

    with pytest.raises(ValueError, match="gain"):
        prepare_playback_pcm(
            mono, input_sample_rate=sample_rate, output_sample_rate=48000, gain=2.5
        )
    with pytest.raises(ValueError, match="input_sample_rate"):
        prepare_playback_pcm(mono, input_sample_rate=0, output_sample_rate=48000)
    with pytest.raises(ValueError, match="finite"):
        prepare_playback_pcm(
            np.array([0.0, np.inf], dtype=np.float32),
            input_sample_rate=24000,
            output_sample_rate=48000,
        )


# ------------------------------------------------------------ engine startup


def test_engine_start_opens_device_native_stream() -> None:
    factory = _StreamFactory()
    engine = _engine(factory)
    assert engine.is_running is False

    engine.start()
    engine.start()  # idempotent

    assert engine.is_running is True
    assert len(factory.created) == 1
    kwargs = factory.created[0].kwargs
    assert kwargs["samplerate"] == 48000
    assert kwargs["channels"] == 1
    assert kwargs["dtype"] == "float32"
    assert kwargs["device"] is None
    assert factory.created[0].started == 1

    stats = engine.stats()
    assert stats.running is True
    assert stats.sample_rate_hz == 48000
    assert stats.channels == 1
    assert stats.is_speaking is False
    assert stats.current_speed == pytest.approx(1.0)
    assert stats.last_error is None

    engine.stop()
    assert factory.created[0].stopped == 1
    assert factory.created[0].closed == 1
    assert engine.is_running is False


def test_engine_falls_back_from_preferred_to_native_rate() -> None:
    factory = _StreamFactory(fail_rates={44100})
    engine = _engine(factory, preferred_sample_rate=44100)

    engine.start()

    assert [attempt["samplerate"] for attempt in factory.attempted] == [44100, 48000]
    assert engine.active_sample_rate == 48000
    engine.stop()


def test_engine_start_failure_raises_audio_playback_error() -> None:
    errors: list[str] = []

    def always_fail(**kwargs: Any) -> _FakeOutputStream:
        raise RuntimeError("no output device")

    def broken_info(device: int | None) -> dict[str, Any]:
        raise OSError("endpoint gone")

    engine = HeadphoneOutputEngine(
        device_info_fn=broken_info,
        stream_factory=always_fail,
        on_error=errors.append,
    )
    with pytest.raises(AudioPlaybackError, match="Cannot open headphone output stream"):
        engine.start()

    assert engine.is_running is False
    assert errors and "device query failed" in errors[0]
    assert engine.stats().last_error is not None


def test_engine_rejects_enqueue_before_start() -> None:
    engine = _engine(_StreamFactory())
    with pytest.raises(AudioPlaybackError, match="not started"):
        engine.enqueue(np.zeros(480, dtype=np.float32), sample_rate_hz=48000)


# -------------------------------------------------------------- FIFO playback


def test_engine_plays_fifo_into_stereo_and_counts_samples() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, channels=2, gain=1.0)
    engine.start()
    stream = factory.created[0]
    assert stream.kwargs["channels"] == 2

    chunk = np.full(1000, 0.25, dtype=np.float32)
    speed = engine.enqueue(chunk, sample_rate_hz=16000)
    assert speed == pytest.approx(1.0)
    assert engine.stats().queued_samples == pytest.approx(3000, abs=2)
    assert engine.is_speaking is True

    buffers = _drive(stream, blocks=3, frames=1024)
    midpoint = buffers[1]
    assert np.array_equal(midpoint[:, 0], midpoint[:, 1])
    assert np.allclose(midpoint[:, 0], 0.25, atol=1e-3)

    stats = engine.stats()
    assert stats.samples_played == 3000
    assert stats.chunks_enqueued == 1
    assert stats.chunks_played == 1
    assert stats.queued_samples == 0
    assert engine.wait_until_idle(timeout_s=0.5) is True
    engine.stop()


def test_engine_reports_underflow_and_fills_silence() -> None:
    factory = _StreamFactory()
    engine = _engine(factory)
    engine.start()
    stream = factory.created[0]

    outdata = np.full((512, 1), 9.0, dtype=np.float32)
    stream.callback(outdata, 512, None, _UnderflowStatus())

    assert np.all(outdata == 0.0)
    assert engine.stats().output_underflows == 1
    engine.stop()


def test_engine_bounded_queue_drops_oldest_samples() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, max_queue_seconds=0.01)
    engine.start()

    for _ in range(4):
        engine.enqueue(np.full(400, 0.2, dtype=np.float32), sample_rate_hz=48000)

    stats = engine.stats()
    assert stats.queued_samples <= 480
    assert stats.dropped_samples > 0
    engine.stop()


def test_engine_set_max_queue_seconds_sheds_immediately_and_validates() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, max_queue_seconds=5.0)
    engine.start()

    engine.enqueue(np.full(48000, 0.6, dtype=np.float32), sample_rate_hz=48000)
    assert engine.stats().queued_samples == 48000

    engine.set_max_queue_seconds(0.5)
    stats = engine.stats()
    assert stats.queued_samples == 24000
    assert stats.dropped_samples == 24000

    engine.set_max_queue_seconds(6.0)
    assert engine.stats().queued_samples == 24000
    with pytest.raises(ValueError, match="max_queue_seconds"):
        engine.set_max_queue_seconds(0.4)
    engine.stop()


def test_engine_shedding_fades_in_at_the_new_playhead() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, max_queue_seconds=5.0)
    engine.start()
    stream = factory.created[0]

    engine.enqueue(np.full(48000, 0.6, dtype=np.float32), sample_rate_hz=48000)
    engine.set_max_queue_seconds(0.5)  # drop the first 24000 samples

    head = _drive(stream, blocks=1, frames=240)[0][:, 0]
    assert abs(float(head[0])) < 0.02
    assert float(head[120]) > 0.3
    assert float(head[239]) == pytest.approx(0.6, abs=0.1)
    engine.stop()


def test_engine_enqueue_overflow_fades_in_the_incoming_chunk() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, max_queue_seconds=0.5)
    engine.start()
    stream = factory.created[0]

    engine.enqueue(np.full(48000, 0.6, dtype=np.float32), sample_rate_hz=48000)
    assert engine.stats().queued_samples == 24000

    head = _drive(stream, blocks=1, frames=240)[0][:, 0]
    assert abs(float(head[0])) < 0.02
    assert float(head[120]) > 0.3
    assert float(head[239]) == pytest.approx(0.6, abs=0.1)
    engine.stop()


def test_engine_flush_clears_queue_and_reports_barge_in() -> None:
    states: list[bool] = []
    factory = _StreamFactory()
    engine = _engine(factory, on_playback_state_change=states.append)
    engine.start()

    engine.enqueue(np.full(2000, 0.3, dtype=np.float32), sample_rate_hz=48000)
    assert _wait_until(lambda: states == [True])

    dropped = engine.flush()

    assert dropped == 2000
    assert engine.stats().queued_samples == 0
    assert engine.is_speaking is False
    assert _wait_until(lambda: states == [True, False])
    assert engine.flush() == 0
    engine.stop()


def test_engine_already_speed_adjusted_skips_double_time_scaling() -> None:
    factory = _StreamFactory()
    engine = _engine(factory, max_queue_seconds=12.0)
    engine.start()

    engine.enqueue(np.full(22050 * 3, 0.1, dtype=np.float32), sample_rate_hz=22050)
    for _ in range(5):  # the TTS loop polls the recommendation once per chunk
        engine.recommended_tts_speed()
    assert engine.recommended_tts_speed() > 1.2
    engine.flush()
    assert engine.recommended_tts_speed() > 1.05

    samples = 2205
    engine.enqueue(
        np.full(samples, 0.1, dtype=np.float32),
        sample_rate_hz=22050,
        already_speed_adjusted=True,
    )
    assert engine.stats().queued_samples == 4800
    engine.stop()

    plain_factory = _StreamFactory()
    plain = _engine(plain_factory)
    plain.start()
    plain.enqueue(np.full(samples, 0.1, dtype=np.float32), sample_rate_hz=22050)
    assert plain.stats().queued_samples == 4800  # 1.0x: no WSOLA shortening
    plain.stop()


def test_engine_set_gain_and_adaptive_speed_toggle() -> None:
    factory = _StreamFactory()
    engine = _engine(factory)
    engine.start()

    engine.set_gain(0.5)
    engine.set_adaptive_speed(False)
    assert engine.recommended_tts_speed() == pytest.approx(1.0)

    with pytest.raises(ValueError, match="gain"):
        engine.set_gain(3.0)
    with pytest.raises(ValueError, match="timeout_s"):
        engine.wait_until_idle(timeout_s=-1.0)
    engine.stop()


# ------------------------------------------------- off-callback state notify


def test_engine_notifies_speaking_from_dedicated_thread() -> None:
    seen: list[tuple[bool, str]] = []
    factory = _StreamFactory()

    def slow_listener(speaking: bool) -> None:
        time.sleep(0.02)  # a pycaw COM volume change is not instant
        seen.append((speaking, threading.current_thread().name))

    engine = _engine(
        factory,
        on_playback_state_change=slow_listener,
        idle_debounce_ms=50.0,
    )
    engine.start()
    stream = factory.created[0]

    engine.enqueue(np.full(480, 0.2, dtype=np.float32), sample_rate_hz=48000)
    assert _wait_until(lambda: any(item[0] is True for item in seen))

    started_at = time.perf_counter()
    while engine.is_speaking and time.perf_counter() - started_at < 2.0:
        outdata = np.zeros((1500, 1), dtype=np.float32)
        callback_started_at = time.perf_counter()
        stream.callback(outdata, 1500, None, None)
        assert (time.perf_counter() - callback_started_at) * 1000.0 < 20.0

    assert _wait_until(lambda: [item[0] for item in seen] == [True, False])
    assert all(name == "playback-state-notifier" for _, name in seen)
    engine.stop()
    assert "playback-state-notifier" not in {t.name for t in threading.enumerate()}


def test_engine_stop_is_idempotent_and_joins_threads() -> None:
    states: list[bool] = []
    factory = _StreamFactory()
    engine = _engine(factory, on_playback_state_change=states.append)

    with engine as entered:
        assert entered is engine
        engine.enqueue(np.full(640, 0.2, dtype=np.float32), sample_rate_hz=48000)
        assert _wait_until(lambda: states == [True])

    engine.stop()

    assert engine.is_running is False
    assert _wait_until(lambda: states == [True, False])
    assert factory.created[0].stopped == 1
    assert factory.created[0].closed == 1
    assert not any(t.name == "playback-state-notifier" for t in threading.enumerate())
    assert engine.stats().queued_samples == 0


def test_playback_stats_snapshot_is_immutable() -> None:
    stats = PlaybackStats(
        running=False,
        is_speaking=False,
        device_id=None,
        sample_rate_hz=48000,
        channels=1,
        queued_samples=0,
        queued_seconds=0.0,
        current_speed=1.0,
        chunks_enqueued=0,
        chunks_played=0,
        samples_played=0,
        dropped_samples=0,
        output_underflows=0,
        last_error=None,
    )
    with pytest.raises(FrozenInstanceError):
        stats.queued_samples = 1  # type: ignore[misc]


# ------------------------------------------------- dynamic default device swap


def test_default_endpoint_hot_swap_preserves_fifo_and_notifies() -> None:
    factory = _StreamFactory()
    probe = _EndpointProbe()
    refreshes: list[int] = []
    names: list[str] = []
    engine = _engine(
        factory,
        device_id=None,
        default_endpoint_probe=probe,
        portaudio_refresher=lambda: refreshes.append(1),
        on_device_changed=names.append,
        default_endpoint_poll_s=0.02,
    )
    engine.start()
    old_stream = factory.created[0]

    engine.enqueue(np.full(1000, 0.4, dtype=np.float32), sample_rate_hz=16000)
    queued = engine.stats().queued_samples
    assert queued == pytest.approx(3000, abs=2)
    _drive(old_stream, blocks=1, frames=500)
    remaining = engine.stats().queued_samples
    assert remaining == queued - 500

    probe.switch("dev-B", "Speakers B")
    assert _wait_until(lambda: engine.stats().device_swaps == 1)

    assert old_stream.stopped == 1
    assert old_stream.closed == 1
    assert len(factory.created) == 2
    assert factory.created[1].kwargs["device"] is None
    stats = engine.stats()
    assert stats.queued_samples == remaining
    assert stats.active_device_name == "Speakers B"
    assert names == ["Speakers B"]
    assert refreshes
    engine.stop()
    assert _wait_until(
        lambda: not any(t.name == "playback-device-watcher" for t in threading.enumerate())
    )


def test_hot_swap_resamples_fifo_when_sample_rate_changes() -> None:
    factory = _StreamFactory()
    probe = _EndpointProbe()
    info = _DeviceInfo(rate=44100.0, channels=1, name="Speakers A")
    engine = _engine(
        factory,
        device_info=info,
        device_id=None,
        default_endpoint_probe=probe,
        portaudio_refresher=lambda: None,
        default_endpoint_poll_s=0.02,
    )
    engine.start()
    assert engine.active_sample_rate == 44100
    engine.enqueue(np.full(8000, 0.3, dtype=np.float32), sample_rate_hz=16000)
    assert engine.stats().queued_samples == pytest.approx(22050, abs=2)

    info.rate = 48000.0
    info.name = "USB Headset"
    probe.switch("dev-B", "USB Headset")
    assert _wait_until(lambda: engine.stats().device_swaps == 1)

    stats = engine.stats()
    assert stats.sample_rate_hz == 48000
    assert stats.active_device_name == "USB Headset"
    assert stats.queued_samples == pytest.approx(24000, abs=60)
    head = _drive(factory.created[-1], blocks=1, frames=480)[0][:, 0]
    assert float(np.max(np.abs(head[240:]))) > 0.05
    engine.stop()


def test_hot_swap_reopens_stream_with_two_output_channels() -> None:
    factory = _StreamFactory()
    probe = _EndpointProbe()
    info = _DeviceInfo(rate=48000.0, channels=1, name="Mono Jack")
    engine = _engine(
        factory,
        device_info=info,
        channels=2,
        device_id=None,
        default_endpoint_probe=probe,
        portaudio_refresher=lambda: None,
        default_endpoint_poll_s=0.02,
    )
    engine.start()
    assert engine.stats().channels == 1
    engine.enqueue(np.full(4800, 0.25, dtype=np.float32), sample_rate_hz=48000)

    info.channels = 2
    info.name = "Stereo Headphones"
    probe.switch("dev-B", "Stereo Headphones")
    assert _wait_until(lambda: engine.stats().device_swaps == 1)

    assert engine.stats().channels == 2
    buffers = _drive(factory.created[-1], blocks=1, frames=2048)
    stereo = buffers[0]
    assert np.array_equal(stereo[:, 0], stereo[:, 1])
    assert np.allclose(stereo[300:, 0], 0.25, atol=1e-3)
    engine.stop()


def test_hot_swap_failure_keeps_fifo_and_retries_next_poll() -> None:
    factory = _StreamFactory()
    probe = _EndpointProbe()
    engine = _engine(
        factory,
        device_id=None,
        default_endpoint_probe=probe,
        portaudio_refresher=lambda: None,
        default_endpoint_poll_s=0.02,
    )
    engine.start()
    engine.enqueue(np.full(1600, 0.3, dtype=np.float32), sample_rate_hz=16000)
    queued = engine.stats().queued_samples

    factory.fail_rates.add(48000)
    probe.switch("dev-B", "Broken Headset")
    assert _wait_until(lambda: "hot-swap" in (engine.stats().last_error or ""))
    assert engine.stats().device_swaps == 0
    assert engine.stats().queued_samples == queued
    assert engine.is_running is True

    factory.fail_rates.clear()
    assert _wait_until(lambda: engine.stats().device_swaps == 1)
    assert engine.stats().last_error is None
    assert engine.stats().queued_samples == queued
    assert engine.stats().active_device_name == "Broken Headset"
    engine.stop()


def test_set_output_device_pins_and_restores_follow_default() -> None:
    factory = _StreamFactory()
    probe = _EndpointProbe()
    engine = _engine(
        factory,
        device_id=None,
        default_endpoint_probe=probe,
        portaudio_refresher=lambda: None,
        default_endpoint_poll_s=0.02,
    )
    engine.start()
    assert engine.follows_system_default is True

    engine.set_output_device(5)
    assert engine.follows_system_default is False
    assert engine.stats().device_id == 5
    assert factory.created[-1].kwargs["device"] == 5
    assert not any(t.name == "playback-device-watcher" for t in threading.enumerate())

    engine.set_output_device(None)
    assert engine.follows_system_default is True
    assert factory.created[-1].kwargs["device"] is None
    assert engine.stats().device_swaps == 2
    assert _wait_until(
        lambda: any(t.name == "playback-device-watcher" for t in threading.enumerate())
    )

    with pytest.raises(ValueError, match="device_id"):
        engine.set_output_device(-1)
    engine.stop()


def test_failing_default_endpoint_probe_never_crashes_start() -> None:
    def broken_probe() -> tuple[str, str]:
        raise RuntimeError("COM unavailable")

    engine = _engine(
        _StreamFactory(),
        device_id=None,
        default_endpoint_probe=broken_probe,
        default_endpoint_poll_s=0.02,
    )
    engine.start()
    assert engine.is_running is True
    assert engine.stats().active_device_name == ""
    assert engine.stats().device_swaps == 0
    engine.stop()


def test_stop_joins_device_watcher_and_is_idempotent() -> None:
    engine = _engine(
        _StreamFactory(),
        device_id=None,
        default_endpoint_probe=_EndpointProbe(),
        default_endpoint_poll_s=0.01,
    )
    engine.start()
    assert any(t.name == "playback-device-watcher" for t in threading.enumerate())

    engine.stop()
    engine.stop()

    assert engine.is_running is False
    assert not any(t.name == "playback-device-watcher" for t in threading.enumerate())


# --------------------------------------------------------------- live Windows


@LIVE
@pytest.mark.filterwarnings("ignore:Setting the shape on a NumPy array:DeprecationWarning")
def test_live_headphone_output_plays_silence_and_cleans_up() -> None:
    states: list[bool] = []
    engine = HeadphoneOutputEngine(
        on_playback_state_change=states.append,
        idle_debounce_ms=60.0,
    )
    _ENGINES.append(engine)
    started_at = time.perf_counter()
    try:
        engine.start()
        start_elapsed = time.perf_counter() - started_at
        stats = engine.stats()
        assert stats.running is True
        assert stats.sample_rate_hz in (44100, 48000)
        assert start_elapsed < 3.0

        engine.enqueue(np.zeros(3307, dtype=np.float32), sample_rate_hz=22050)
        assert engine.wait_until_idle(timeout_s=3.0) is True
        assert engine.stats().samples_played > 0
        assert _wait_until(lambda: states == [True, False])
    finally:
        engine.stop()

    assert engine.is_running is False
    assert engine.stats().running is False
    assert not any(t.name == "playback-state-notifier" for t in threading.enumerate())


@LIVE
def test_live_query_default_render_endpoint_is_safe() -> None:
    endpoint = query_default_render_endpoint()
    assert endpoint is None or (
        isinstance(endpoint, tuple)
        and len(endpoint) == 2
        and endpoint[0] != ""
        and endpoint[1] != ""
    )
