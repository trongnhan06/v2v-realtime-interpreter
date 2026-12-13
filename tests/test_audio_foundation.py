"""Tests for the Phase 2 audio foundation (``P2-T01``).

Covers the PCM16/float32 converters, polyphase resampling to the frozen
16 kHz mono format, the thread-safe :class:`AudioRingBuffer` (FIFO framing,
wrap-around, pre-speech history, overflow accounting, close semantics) and the
:class:`AudioDiscoveryService` (WASAPI preference, ``camelCase`` contract parity,
process deduplication, self-PID exclusion, graceful degradation) plus one live
smoke test against the real Windows audio stack.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_audio_foundation.py -v
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.audio.discovery import (  # noqa: E402  (the path bootstrap must run first)
    EXCLUDED_PROCESS_NAMES,
    KNOWN_MEETING_APPS,
    AudioDiscoveryService,
    query_active_audio_pids,
)
from app.audio.ring_buffer import (  # noqa: E402
    FRAME_SAMPLES,
    TARGET_SAMPLE_RATE_HZ,
    AudioRingBuffer,
    compute_rms_dbfs,
    float32_to_pcm16_bytes,
    normalize_to_mono_16k,
    pcm16_bytes_to_float32,
)
from app.core.schemas import dump_camel_json  # noqa: E402

SILENCE_DBFS = -120.0


def _sine(
    frequency: float,
    seconds: float,
    *,
    rate: int,
    amplitude: float = 0.5,
    channels: int = 1,
) -> np.ndarray:
    time_axis = np.arange(int(round(seconds * rate)), dtype=np.float64) / rate
    wave = (amplitude * np.sin(2.0 * math.pi * frequency * time_axis)).astype(np.float32)
    if channels == 1:
        return wave
    return np.repeat(wave[:, None], channels, axis=1)


# --------------------------------------------------------------------------- PCM


def test_pcm16_round_trip_is_lossless_and_empty_decodes() -> None:
    original = np.random.default_rng(1234).integers(-32768, 32768, size=2048, dtype=np.int16)
    decoded = pcm16_bytes_to_float32(original.tobytes())

    assert decoded.dtype == np.float32
    assert decoded.shape == (2048,)
    assert float(np.max(np.abs(decoded))) <= 1.0
    assert float32_to_pcm16_bytes(decoded) == original.tobytes()
    np.testing.assert_array_equal(pcm16_bytes_to_float32(bytearray(original.tobytes())), decoded)
    np.testing.assert_array_equal(pcm16_bytes_to_float32(memoryview(original.tobytes())), decoded)
    assert pcm16_bytes_to_float32(b"").size == 0
    assert pcm16_bytes_to_float32(memoryview(b"")).size == 0


def test_pcm16_decoder_rejects_odd_byte_length() -> None:
    with pytest.raises(ValueError, match="even byte length"):
        pcm16_bytes_to_float32(b"\x00\x01\x02")


def test_float32_encoder_rejects_non_finite_and_clips_out_of_range() -> None:
    with pytest.raises(ValueError, match="NaN|infinite"):
        float32_to_pcm16_bytes(np.array([0.0, np.nan], dtype=np.float32))
    with pytest.raises(ValueError, match="NaN|infinite"):
        float32_to_pcm16_bytes(np.array([np.inf], dtype=np.float32))
    with pytest.raises(ValueError, match="1-D"):
        float32_to_pcm16_bytes(np.zeros((2, 2), dtype=np.float32))

    encoded = float32_to_pcm16_bytes(np.array([-2.0, 2.0, 0.5], dtype=np.float32))
    np.testing.assert_array_equal(
        np.frombuffer(encoded, dtype="<i2"), np.array([-32768, 32767, 16384], dtype=np.int16)
    )


def test_compute_rms_dbfs_reports_silence_and_full_scale() -> None:
    assert compute_rms_dbfs(np.empty(0, dtype=np.float32)) == SILENCE_DBFS
    assert compute_rms_dbfs(np.zeros(FRAME_SAMPLES, dtype=np.float32)) == SILENCE_DBFS
    assert compute_rms_dbfs(np.ones(FRAME_SAMPLES, dtype=np.float32)) == pytest.approx(0.0)
    assert compute_rms_dbfs(np.full(FRAME_SAMPLES, 0.5, dtype=np.float32)) == pytest.approx(
        20.0 * math.log10(0.5)
    )


# -------------------------------------------------------------------- Resampling


def test_normalize_stereo_48k_preserves_tone_and_length() -> None:
    stereo = _sine(440.0, 0.5, rate=48000, amplitude=0.5, channels=2)
    assert stereo.shape == (24000, 2)

    mono = normalize_to_mono_16k(stereo, input_sample_rate=48000, input_channels=2)

    assert mono.dtype == np.float32
    assert mono.shape == (8000,)
    assert mono.flags["C_CONTIGUOUS"]
    assert np.all(np.isfinite(mono))
    assert float(np.max(np.abs(mono))) <= 0.6
    spectrum = np.abs(np.fft.rfft(mono))
    peak_hz = np.fft.rfftfreq(mono.size, d=1.0 / TARGET_SAMPLE_RATE_HZ)[int(np.argmax(spectrum))]
    assert peak_hz == pytest.approx(440.0, abs=2.0)


def test_normalize_accepts_44100_int16_and_interleaved_1d() -> None:
    tone = _sine(1000.0, 0.25, rate=44100, amplitude=0.4)
    pcm = (tone * 32767.0).astype(np.int16)

    mono = normalize_to_mono_16k(pcm, input_sample_rate=44100)
    interleaved = normalize_to_mono_16k(
        np.repeat(pcm, 2), input_sample_rate=44100, input_channels=2
    )

    assert mono.shape == (4000,)
    assert np.all(np.isfinite(mono))
    np.testing.assert_allclose(interleaved, mono, atol=1e-6)


def test_normalize_rejects_invalid_rate_channels_and_bad_shape() -> None:
    samples = np.zeros(1024, dtype=np.float32)
    with pytest.raises(ValueError, match="input_sample_rate"):
        normalize_to_mono_16k(samples, input_sample_rate=0)
    with pytest.raises(ValueError, match="input_channels"):
        normalize_to_mono_16k(samples, input_sample_rate=16000, input_channels=0)
    with pytest.raises(ValueError, match="not divisible"):
        normalize_to_mono_16k(samples[:1023], input_sample_rate=16000, input_channels=2)
    with pytest.raises(ValueError, match="channels"):
        normalize_to_mono_16k(
            np.zeros((100, 3), dtype=np.float32), input_sample_rate=16000, input_channels=2
        )
    with pytest.raises(ValueError, match="NaN|infinite"):
        normalize_to_mono_16k(np.array([np.nan], dtype=np.float32), input_sample_rate=16000)


# -------------------------------------------------------------------- Ring buffer


def test_ring_buffer_emits_512_sample_frames_in_order() -> None:
    buffer = AudioRingBuffer(1.0)
    assert buffer.capacity_samples == 16000
    assert buffer.frame_samples == FRAME_SAMPLES
    assert buffer.sample_rate_hz == TARGET_SAMPLE_RATE_HZ

    partial = AudioRingBuffer(1.0)
    partial.push_float32(np.zeros(FRAME_SAMPLES - 1, dtype=np.float32))
    assert partial.try_read_frame() is None

    values = (0.1, 0.2, 0.3)
    for value in values:
        assert buffer.push_float32(np.full(FRAME_SAMPLES, value, dtype=np.float32)) == FRAME_SAMPLES

    frames = [buffer.try_read_frame() for _ in values]
    for index, frame in enumerate(frames):
        assert frame is not None
        assert frame.sequence == index
        assert frame.samples.shape == (FRAME_SAMPLES,)
        assert frame.samples.dtype == np.float32
        assert frame.samples.flags["C_CONTIGUOUS"]
        assert frame.rms_dbfs == pytest.approx(20.0 * math.log10(values[index]))

    assert frames[0] is not None
    frames[0].samples[:] = 9.0
    assert buffer.try_read_frame() is None


def test_ring_buffer_wrap_around_preserves_fifo_values() -> None:
    buffer = AudioRingBuffer(0.6)
    assert buffer.capacity_samples == 9600

    for step in range(40):
        chunk = np.full(FRAME_SAMPLES, step * 0.02, dtype=np.float32)
        buffer.push_float32(chunk)
        frame = buffer.try_read_frame()
        assert frame is not None
        assert frame.sequence == step
        np.testing.assert_allclose(frame.samples, chunk, atol=1e-6)

    stats = buffer.stats()
    assert stats.total_frames_emitted == 40
    assert stats.buffered_samples == 0
    assert stats.overflow_events == 0


def test_read_pre_speech_returns_latest_256ms_without_consuming() -> None:
    buffer = AudioRingBuffer(1.0)
    ramp = np.linspace(-0.5, 0.5, 10000, dtype=np.float32)
    buffer.push_float32(ramp)

    before = buffer.stats()
    history = buffer.read_pre_speech(256)
    after = buffer.stats()

    assert history.shape == (4096,)
    np.testing.assert_allclose(history, ramp[-4096:], atol=1e-7)
    assert before.buffered_samples == after.buffered_samples == 10000
    assert buffer.read_pre_speech(32).shape == (512,)
    assert buffer.read_pre_speech(1).shape == (16,)
    with pytest.raises(ValueError):
        buffer.read_pre_speech(0)

    assert AudioRingBuffer(1.0).read_pre_speech(256).size == 0


def test_overflow_drops_oldest_samples_and_counts() -> None:
    buffer = AudioRingBuffer(0.6)
    first = np.linspace(-1.0, 1.0, 8000, dtype=np.float32)
    second = np.linspace(0.0, 0.5, 4000, dtype=np.float32)
    assert buffer.push_float32(first) == 8000
    assert buffer.push_float32(second) == 4000

    stats = buffer.stats()
    assert stats.buffered_samples == 9600
    assert stats.dropped_samples == 2400
    assert stats.overflow_events == 1

    frame = buffer.try_read_frame()
    assert frame is not None
    np.testing.assert_allclose(
        frame.samples, np.concatenate((first, second))[2400 : 2400 + FRAME_SAMPLES], atol=1e-7
    )
    assert buffer.read_pre_speech(600).shape == (9600,)

    oversized = AudioRingBuffer(0.6)
    ramp = np.linspace(-1.0, 1.0, 12000, dtype=np.float32)
    assert oversized.push_float32(ramp) == 9600
    oversized_stats = oversized.stats()
    assert oversized_stats.total_samples_written == 9600
    assert oversized_stats.dropped_samples == 2400
    assert oversized_stats.overflow_events == 1
    np.testing.assert_allclose(oversized.read_pre_speech(600), ramp[-9600:], atol=1e-7)


def test_close_wakes_blocked_reader_and_ignores_further_pushes() -> None:
    buffer = AudioRingBuffer(1.0)
    results: list[Any] = []
    started = threading.Event()

    def reader() -> None:
        started.set()
        results.append(buffer.read_frame(timeout_s=None))

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    assert started.wait(2.0)
    time.sleep(0.05)
    buffer.close()
    thread.join(timeout=2.0)

    assert not thread.is_alive()
    assert results == [None]
    assert buffer.push_float32(np.zeros(FRAME_SAMPLES, dtype=np.float32)) == 0
    assert buffer.push_pcm16_bytes(b"\x00\x00" * FRAME_SAMPLES) == 0
    assert buffer.stats().closed is True
    buffer.close()


def test_multithreaded_48k_stereo_producer_feeds_all_frames() -> None:
    buffer = AudioRingBuffer(10.0)
    chunk_frames = 1536  # 48 kHz stereo, 32 ms -> 512 mono samples at 16 kHz
    total_chunks = 220
    expected_frames = total_chunks  # one 512-sample frame per 32 ms chunk

    received: list[Any] = []
    errors: list[BaseException] = []

    def producer() -> None:
        try:
            for index in range(total_chunks):
                block = np.full((chunk_frames, 2), index / 1000.0, dtype=np.float32)
                buffer.push_float32(block, input_sample_rate=48000, input_channels=2)
        except BaseException as exc:  # pragma: no cover - failure path only
            errors.append(exc)

    def consumer() -> None:
        try:
            while len(received) < expected_frames:
                frame = buffer.read_frame(timeout_s=5.0)
                if frame is None:
                    break
                received.append(frame)
        except BaseException as exc:  # pragma: no cover - failure path only
            errors.append(exc)

    threads = [threading.Thread(target=producer), threading.Thread(target=consumer)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)
        assert not thread.is_alive()

    assert errors == []
    assert len(received) == expected_frames == 220
    assert [frame.sequence for frame in received] == list(range(expected_frames))
    levels = np.array([float(np.mean(frame.samples)) for frame in received])
    assert levels[0] == pytest.approx(0.0, abs=0.01)
    assert levels[-1] == pytest.approx(0.219, abs=0.01)
    assert float(np.min(np.diff(levels))) > -0.005
    assert buffer.stats().total_samples_written == total_chunks * FRAME_SAMPLES


def test_stats_snapshot_and_clear_preserve_cumulative_counters() -> None:
    buffer = AudioRingBuffer(1.0)
    buffer.push_float32(np.zeros(2048, dtype=np.float32))
    assert buffer.try_read_frame() is not None

    stats = buffer.stats()
    assert stats.total_samples_written == 2048
    assert stats.total_frames_emitted == 1
    assert stats.buffered_samples == 1536
    assert stats.buffered_ms == pytest.approx(96.0)
    assert buffer.read_pre_speech(256).shape == (2048,)

    buffer.clear()
    cleared = buffer.stats()
    assert cleared.buffered_samples == 0
    assert cleared.total_samples_written == 0
    assert cleared.total_frames_emitted == 1
    assert buffer.try_read_frame() is None
    assert buffer.read_pre_speech(256).size == 0

    with pytest.raises(ValueError):
        AudioRingBuffer(0.0)
    with pytest.raises(ValueError):
        AudioRingBuffer(0.1)
    with pytest.raises(ValueError):
        AudioRingBuffer(30.0, frame_samples=256)
    with pytest.raises(ValueError):
        AudioRingBuffer(30.0, sample_rate_hz=48000)


# --------------------------------------------------------------------- Discovery

HOST_APIS: Final[tuple[dict[str, Any], ...]] = (
    {"name": "MME", "default_input_device": 0, "default_output_device": 1},
    {"name": "Windows WASAPI", "default_input_device": 2, "default_output_device": 3},
)

DEVICES: Final[tuple[dict[str, Any], ...]] = (
    {
        "name": "Mic (MME)",
        "hostapi": 0,
        "max_input_channels": 2,
        "max_output_channels": 0,
        "default_samplerate": 48000.0,
    },
    {
        "name": "Speaker (MME)",
        "hostapi": 0,
        "max_input_channels": 0,
        "max_output_channels": 2,
        "default_samplerate": 48000.0,
    },
    {
        "name": "Headset Mic (WASAPI)",
        "hostapi": 1,
        "max_input_channels": 1,
        "max_output_channels": 0,
        "default_samplerate": 48000.0,
    },
    {
        "name": "Headphones (WASAPI)",
        "hostapi": 1,
        "max_input_channels": 0,
        "max_output_channels": 2,
        "default_samplerate": 48000.0,
    },
)


def _proc(pid: int, name: str, ppid: int = 1) -> SimpleNamespace:
    return SimpleNamespace(info={"pid": pid, "ppid": ppid, "name": name})


def _service(**overrides: Any) -> AudioDiscoveryService:
    kwargs: dict[str, Any] = {
        "device_querier": lambda: [dict(device) for device in DEVICES],
        "hostapi_querier": lambda: [dict(host_api) for host_api in HOST_APIS],
        "default_device_getter": lambda: [0, 1],
        "process_iter_fn": lambda attrs: [],
        "active_audio_pids_fn": lambda: set(),
        "self_pid": 999_999,
    }
    kwargs.update(overrides)
    return AudioDiscoveryService(**kwargs)


def test_list_devices_prefers_wasapi_and_matches_wire_contract() -> None:
    response = _service().list_devices()

    assert [device.name for device in response.inputs] == ["Headset Mic (WASAPI)"]
    assert [device.name for device in response.outputs] == ["Headphones (WASAPI)"]
    assert response.inputs[0].host_api == "Windows WASAPI"
    assert response.inputs[0].channels == 1
    assert response.outputs[0].default_sample_rate == 48000

    payload = json.loads(dump_camel_json(response))
    assert payload["inputs"][0] == {
        "id": 2,
        "name": "Headset Mic (WASAPI)",
        "hostApi": "Windows WASAPI",
        "channels": 1,
        "defaultSampleRate": 48000,
        "isDefault": True,
    }
    assert set(payload["outputs"][0]) == {
        "id",
        "name",
        "hostApi",
        "channels",
        "defaultSampleRate",
        "isDefault",
    }

    extended = (
        *DEVICES,
        {
            "name": "Aux Mic (WASAPI)",
            "hostapi": 1,
            "max_input_channels": 1,
            "max_output_channels": 0,
            "default_samplerate": 44100.0,
        },
    )
    sorted_response = _service(
        device_querier=lambda: [dict(device) for device in extended]
    ).list_devices()
    assert [device.name for device in sorted_response.inputs] == [
        "Headset Mic (WASAPI)",
        "Aux Mic (WASAPI)",
    ]


def test_list_devices_falls_back_to_all_host_apis_without_wasapi() -> None:
    host_apis = ({"name": "MME", "default_input_device": 0, "default_output_device": 1},)
    devices = (DEVICES[0], DEVICES[1])
    service = _service(
        device_querier=lambda: [dict(device) for device in devices],
        hostapi_querier=lambda: [dict(host_api) for host_api in host_apis],
    )

    response = service.list_devices()
    assert [device.name for device in response.inputs] == ["Mic (MME)"]
    assert [device.name for device in response.outputs] == ["Speaker (MME)"]
    assert response.inputs[0].host_api == "MME"

    unfiltered = _service().list_devices(prefer_wasapi=False)
    assert len(unfiltered.inputs) == 2
    assert len(unfiltered.outputs) == 2


def test_list_devices_degrades_gracefully_when_enumeration_fails() -> None:
    def failing_querier() -> Sequence[Any]:
        raise OSError("Windows audio service unavailable")

    response = _service(device_querier=failing_querier).list_devices()

    assert response.inputs == []
    assert response.outputs == []
    assert json.loads(dump_camel_json(response)) == {"inputs": [], "outputs": []}


def test_process_discovery_keeps_active_tabs_and_single_root() -> None:
    chrome = [_proc(200, "chrome.exe", ppid=1)] + [
        _proc(201 + offset, "chrome.exe", ppid=200) for offset in range(14)
    ]
    zoom = _proc(400, "zoom.exe", ppid=1)
    spotify = _proc(500, "Spotify.exe", ppid=1)
    processes = [*chrome, zoom, spotify]

    active_service = _service(
        process_iter_fn=lambda attrs: processes, active_audio_pids_fn=lambda: {205}
    )
    active_response = active_service.list_capturable_processes()
    assert [
        (dto.pid, dto.display_name, dto.is_audio_active) for dto in active_response.processes
    ] == [
        (205, "Google Chrome", True),
        (400, "Zoom", False),
    ]

    silent_service = _service(
        process_iter_fn=lambda attrs: processes, active_audio_pids_fn=lambda: set()
    )
    silent_response = silent_service.list_capturable_processes()
    assert [(dto.pid, dto.is_audio_active) for dto in silent_response.processes] == [
        (200, False),
        (400, False),
    ]

    spotify_service = _service(
        process_iter_fn=lambda attrs: processes, active_audio_pids_fn=lambda: {500}
    )
    spotify_response = spotify_service.list_capturable_processes()
    assert (spotify_response.processes[0].pid, spotify_response.processes[0].display_name) == (
        500,
        "Spotify",
    )
    assert spotify_response.processes[0].is_audio_active is True
    filtered = spotify_service.list_capturable_processes(include_all_audio_active=False)
    assert all(dto.pid != 500 for dto in filtered.processes)


def test_process_discovery_excludes_self_system_and_tiny_pids() -> None:
    processes = [
        _proc(4, "System", ppid=0),
        _proc(8, "svchost.exe", ppid=4),
        _proc(999, "audiodg.exe", ppid=4),
        _proc(1234, "Zoom.exe", ppid=1),
        _proc(4321, "Teams.exe", ppid=1),
    ]
    service = _service(
        process_iter_fn=lambda attrs: processes,
        active_audio_pids_fn=lambda: {4, 8, 1234},
        self_pid=4321,
    )

    response = service.list_capturable_processes()

    assert [dto.pid for dto in response.processes] == [1234]
    for dto in response.processes:
        assert dto.pid > 4
        assert dto.pid != 4321
        assert dto.name.lower() not in EXCLUDED_PROCESS_NAMES
    assert "zoom.exe" in KNOWN_MEETING_APPS


def test_process_probe_failures_degrade_to_empty_or_inactive() -> None:
    def failing_pids() -> set[int]:
        raise OSError("COM unavailable")

    service = _service(
        process_iter_fn=lambda attrs: [_proc(300, "zoom.exe", ppid=1)],
        active_audio_pids_fn=failing_pids,
    )
    response = service.list_capturable_processes()
    assert [(dto.pid, dto.is_audio_active) for dto in response.processes] == [(300, False)]

    def failing_iter(attrs: Iterable[str]) -> Iterable[Any]:
        raise OSError("psutil failed")

    assert _service(process_iter_fn=failing_iter).list_capturable_processes().processes == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only audio stack")
def test_live_windows_audio_discovery_smoke() -> None:
    service = AudioDiscoveryService()

    devices = service.list_devices()
    assert isinstance(devices.inputs, list)
    assert isinstance(devices.outputs, list)
    for dto in [*devices.inputs, *devices.outputs]:
        assert dto.id >= 0
        assert dto.name.strip()
        assert dto.channels >= 1
        assert dto.default_sample_rate >= 0
    payload = json.loads(dump_camel_json(devices))
    assert set(payload) == {"inputs", "outputs"}
    assert len(devices.inputs) + len(devices.outputs) >= 1

    processes = service.list_capturable_processes()
    own_pid = os.getpid()
    for dto in processes.processes:
        assert dto.pid > 4
        assert dto.pid != own_pid
        assert dto.display_name.strip()
    json.loads(dump_camel_json(processes))

    active = query_active_audio_pids()
    assert isinstance(active, set)
    assert all(pid > 4 for pid in active)
