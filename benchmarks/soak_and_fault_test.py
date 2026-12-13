"""Stability soak and live fault-injection proof for the production Sidecar (``P6-T02``).

The script boots the **real** FastAPI Sidecar (:func:`app.main.build_production_runtime`
+ :func:`app.main.create_app`, every GPU/CPU engine resident), replaces only the
speaker output with the :class:`~benchmarks.verify_e2e_sla.RecordingPlaybackSink`
used by ``P6-T01``, and drives the frozen wire contract for a dense meeting-length
soak:

* ``>= 36`` real utterances across all six ``VI<->EN<->ZH`` directions with hot
  ``PATCH /api/session/config`` switches between ``ultraFast`` and ``balanced``,
* ``>= 9`` speech-free stress clips (zero hallucinated subtitles),
* ``>= 3`` barge-ins through ``POST /api/session/cancel``,
* five live fault injections: kill the real ``llama-server.exe`` and prove
  auto-restart, 20 abrupt ``/ws/events`` churn connections + 10 malformed
  ``/ws/audio-in`` frames, barge-in recovery, a real ``pycaw`` auto-ducking
  restore probe, and 10 Blazor circuit connect/dispose cycles through
  ``dotnet test``.

Every figure comes from the RTX 3050 6 GB workstation. ``benchmarks/soak_report.json``
is written even when a gate fails; the process exits ``0`` only when every gate
passes.

Usage::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\soak_and_fault_test.py \
        --duration-minutes 4.0 --min-utterances 36
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import os
import platform
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import httpx
import numpy as np
import psutil
import websockets

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_BACKEND_DIR: Final[Path] = _REPO_ROOT / "backend"
for _import_root in (_REPO_ROOT, _BACKEND_DIR):
    if str(_import_root) not in sys.path:
        sys.path.insert(0, str(_import_root))

from benchmarks.harness import VramPeakMonitor, load_golden_manifest, load_wav_pcm16  # noqa: E402
from benchmarks.verify_e2e_sla import (  # noqa: E402
    EventCollector,
    RecordingPlaybackSink,
    compute_percentiles,
    silent_pcm16_frames,
    slice_wav_to_pcm16_frames,
    summarize_playback_chunks,
)

SCHEMA_VERSION: Final[str] = "p6-t02-soak-v1"
MANIFEST_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "golden_manifest.json"
OUTPUT_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "soak_report.json"
WEB_DIR: Final[Path] = _REPO_ROOT / "web"
WEB_SOLUTION: Final[Path] = WEB_DIR / "V2VInterpreter.sln"

STREAM_PACE_S: Final[float] = 0.032
TRAILING_SILENCE_FRAMES: Final[int] = 25
DEFAULT_PORT: Final[int] = 8001
DEFAULT_DURATION_MINUTES: Final[float] = 4.0
DEFAULT_MIN_UTTERANCES: Final[int] = 36
MIN_STRESS_CLIPS: Final[int] = 9
VRAM_BUDGET_MB: Final[float] = 4800.0
VRAM_DRIFT_LIMIT_MB: Final[float] = 150.0
RSS_DRIFT_LIMIT_MB: Final[float] = 250.0
THREAD_DRIFT_LIMIT: Final[int] = 4
TTFA_P50_LIMIT_MS: Final[float] = 850.0
TTFA_P95_LIMIT_MS: Final[float] = 1000.0
BARGE_IN_TARGET: Final[int] = 3
WS_CHURN_CONNECTIONS: Final[int] = 20
BAD_AUDIO_FRAMES: Final[int] = 10
C_SHARP_FILTER: Final[str] = "FullyQualifiedName~Live_RepeatedCircuitConnectAndDispose_ZeroLeaks"
C_SHARP_TEST_ENV: Final[str] = "V2V_LIVE_SIDECAR_URL"

DIRECTIONS: Final[tuple[tuple[str, str], ...]] = (
    ("vi", "en"),
    ("vi", "zh"),
    ("en", "vi"),
    ("en", "zh"),
    ("zh", "vi"),
    ("zh", "en"),
)
CLIPS_BY_SOURCE: Final[dict[str, tuple[str, ...]]] = {
    "vi": ("vi_01", "vi_02", "vi_03", "vi_04", "vi_05", "vi_06"),
    "en": ("en_01", "en_02", "en_03", "en_04", "en_05", "en_06"),
    "zh": ("zh_01", "zh_02", "zh_03", "zh_04", "zh_05", "zh_06"),
}
STRESS_CLIPS: Final[tuple[str, ...]] = (
    "stress_01_silence",
    "stress_02_hvac_hum",
    "stress_03_keyboard_clicks",
)
FAULT_NAMES: Final[tuple[str, ...]] = (
    "llama_crash_recovery",
    "ws_churn_resilience",
    "barge_in_recovery",
    "volume_restore_verified",
    "csharp_circuit_cleanup",
)
FINAL_EVENT_TYPES: Final[frozenset[str]] = frozenset({"finalAsr", "finalMt"})

_LOGGER: Final[logging.Logger] = logging.getLogger("soak_and_fault_test")

VolumeProbeResult = dict[str, Any]


class SoakError(RuntimeError):
    """Raised when a live soak stage cannot be completed."""


# --------------------------------------------------------------------------------------
# Pure helpers (unit-tested by tests/test_soak_and_faults.py)
# --------------------------------------------------------------------------------------


def compute_drift(samples: Sequence[float | int]) -> dict[str, float | int]:
    """Return start/end/drift/min/max of one ordered metric series."""
    values = [float(sample) for sample in samples]
    if not values:
        raise ValueError("samples must contain at least one value")
    if any(not math.isfinite(value) for value in values):
        raise ValueError("every drifted sample must be a finite number")

    return {
        "count": len(values),
        "start": round(values[0], 2),
        "end": round(values[-1], 2),
        "drift": round(values[-1] - values[0], 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def _gate(passed: bool, detail: str) -> dict[str, Any]:
    return {"passed": bool(passed), "detail": detail}


def evaluate_soak_gates(report: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate every ``P6-T02`` stability/fault gate from a finished report."""
    config = report.get("config") or {}
    min_utterances = config.get("min_utterances")
    if not isinstance(min_utterances, int):
        min_utterances = 0
    utterances = report.get("utterances_completed")
    if not isinstance(utterances, int):
        utterances = 0

    audio_valid_rate = report.get("audio_valid_rate")
    ultra = report.get("ultra_fast") or {}
    p50 = ultra.get("ttfa_p50_ms")
    p95 = ultra.get("ttfa_p95_ms")
    turns = [turn for turn in (ultra.get("turns") or []) if isinstance(turn, Mapping)]
    samples_ms = [
        float(turn["total_ttfa_ms"])
        for turn in turns
        if isinstance(turn.get("total_ttfa_ms"), int | float)
    ]
    if not isinstance(p50, int | float) and samples_ms:
        p50 = compute_percentiles(samples_ms)["p50_ms"]
    if not isinstance(p95, int | float) and samples_ms:
        p95 = compute_percentiles(samples_ms)["p95_ms"]

    hardware = report.get("hardware") or {}
    peak_vram = hardware.get("peak_vram_mb")
    drift = report.get("drift") or {}
    vram_drift = (drift.get("vram") or {}).get("drift")
    rss_drift = (drift.get("rss") or {}).get("drift")
    thread_drift = (drift.get("threads") or {}).get("drift")

    stress = report.get("stress") or {}
    stress_clips = [clip for clip in (stress.get("clips") or []) if isinstance(clip, Mapping)]
    hallucinations = stress.get("hallucinations")
    if not isinstance(hallucinations, int):
        hallucinations = sum(int(clip.get("final_events") or 0) for clip in stress_clips)

    faults = report.get("faults") or {}

    def fault_passed(name: str) -> bool:
        entry = faults.get(name)
        return isinstance(entry, Mapping) and entry.get("passed") is True

    fault_failures = [name for name in FAULT_NAMES if not fault_passed(name)]
    cleanup = report.get("cleanup") or {}
    zombies = cleanup.get("zombie_llama_processes")

    gates = {
        "utterances_completed": _gate(
            utterances >= min_utterances,
            f"utterances={utterances} min={min_utterances}",
        ),
        "audio_valid_rate": _gate(
            isinstance(audio_valid_rate, int | float) and float(audio_valid_rate) == 1.0,
            f"audio_valid_rate={audio_valid_rate!r}",
        ),
        "ttfa_p50": _gate(
            isinstance(p50, int | float) and float(p50) < TTFA_P50_LIMIT_MS,
            f"p50={p50!r} ms (limit < {TTFA_P50_LIMIT_MS})",
        ),
        "ttfa_p95": _gate(
            isinstance(p95, int | float) and float(p95) < TTFA_P95_LIMIT_MS,
            f"p95={p95!r} ms (limit < {TTFA_P95_LIMIT_MS})",
        ),
        "peak_vram": _gate(
            isinstance(peak_vram, int | float) and float(peak_vram) <= VRAM_BUDGET_MB,
            f"peak_vram_mb={peak_vram!r} (limit <= {VRAM_BUDGET_MB})",
        ),
        "vram_drift": _gate(
            isinstance(vram_drift, int | float) and float(vram_drift) <= VRAM_DRIFT_LIMIT_MB,
            f"vram_drift_mb={vram_drift!r} (limit <= {VRAM_DRIFT_LIMIT_MB})",
        ),
        "rss_drift": _gate(
            isinstance(rss_drift, int | float) and float(rss_drift) <= RSS_DRIFT_LIMIT_MB,
            f"rss_drift_mb={rss_drift!r} (limit <= {RSS_DRIFT_LIMIT_MB})",
        ),
        "thread_drift": _gate(
            isinstance(thread_drift, int | float) and float(thread_drift) <= THREAD_DRIFT_LIMIT,
            f"thread_drift={thread_drift!r} (limit <= {THREAD_DRIFT_LIMIT})",
        ),
        "stress_hallucinations": _gate(
            hallucinations == 0 and len(stress_clips) >= MIN_STRESS_CLIPS,
            f"hallucinations={hallucinations!r} clips={len(stress_clips)} "
            f"(need >= {MIN_STRESS_CLIPS})",
        ),
        "fault_injection": _gate(
            not fault_failures,
            f"failed_faults={fault_failures}",
        ),
        "zero_zombie_llama_processes": _gate(
            zombies == 0,
            f"zombie_llama_processes={zombies!r}",
        ),
    }
    failures = [name for name, gate in gates.items() if not gate["passed"]]
    return {"all_passed": not failures, "gates": gates, "failures": failures}


# --------------------------------------------------------------------------------------
# REST / WebSocket helpers
# --------------------------------------------------------------------------------------


async def _request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """Send one REST request, retrying transient loopback transport resets."""
    last_error: httpx.TransportError | None = None
    for attempt in range(3):
        try:
            return await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            last_error = exc
            if attempt == 2:
                raise
            await asyncio.sleep(0.2 * (attempt + 1))
    raise last_error if last_error is not None else SoakError("REST request failed silently")


def _config_payload(source: str, target: str, speed: str) -> dict[str, Any]:
    return {
        "sourceMode": "browserTab",
        "targetProcessPid": None,
        "inputDeviceId": None,
        "outputDeviceId": None,
        "sourceLang": source,
        "targetLang": target,
        "speedMode": speed,
        "autoDuckingEnabled": False,
        "duckingLevel": 0.3,
        "adaptiveSpeedEnabled": False,
    }


async def _apply_config(client: httpx.AsyncClient, source: str, target: str, speed: str) -> None:
    payload = _config_payload(source, target, speed)
    response = await _request(client, "PATCH", "/api/session/config", json=payload)
    if response.status_code != 200:
        raise SoakError(
            f"PATCH /api/session/config {source}->{target} {speed} failed: "
            f"{response.status_code} {response.text}"
        )


async def _wait_for_health(client: httpx.AsyncClient, timeout_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_state: Any = "no response"
    while time.monotonic() < deadline:
        try:
            response = await client.get("/api/health")
            if response.status_code == 200:
                health = response.json()
                models = health.get("loadedModels") or {}
                ready = (
                    health.get("status") == "ok"
                    and health.get("llamaServerReady") is True
                    and all(models.get(key) for key in ("asr", "mt", "ttsVi", "ttsEnZh"))
                )
                if ready:
                    return health
                last_state = {
                    "status": health.get("status"),
                    "llamaServerReady": health.get("llamaServerReady"),
                    "loadedModels": models,
                }
        except httpx.HTTPError as exc:  # startup window: connection refused is expected
            last_state = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(1.0)
    raise SoakError(f"Sidecar health never became ready within {timeout_s:.0f}s: {last_state}")


async def _pump_events(socket: Any, collector: EventCollector) -> None:
    try:
        async for raw in socket:
            if isinstance(raw, bytes):
                continue
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                _LOGGER.warning("Dropped a non-JSON /ws/events frame")
                continue
            if isinstance(event, dict):
                collector.feed(event)
    except websockets.ConnectionClosed:
        return


async def _send_frames(socket: Any, frames: Sequence[bytes], pace_s: float = STREAM_PACE_S) -> None:
    for frame in frames:
        await socket.send(frame)
        await asyncio.sleep(pace_s)


async def _send_clip(socket: Any, samples: np.ndarray) -> None:
    frames = [*slice_wav_to_pcm16_frames(samples), *silent_pcm16_frames(TRAILING_SILENCE_FRAMES)]
    await _send_frames(socket, frames)


async def _run_turn(
    client: httpx.AsyncClient,
    audio_socket: Any,
    collector: EventCollector,
    sink: RecordingPlaybackSink,
    samples: np.ndarray,
    source: str,
    target: str,
    speed: str,
    *,
    timeout_s: float,
) -> dict[str, Any]:
    """Run one full utterance and return its latency/audio row."""
    await _apply_config(client, source, target, speed)
    await asyncio.sleep(0.1)
    event_start = len(collector.events)
    chunk_start = len(sink.chunks)

    await _send_clip(audio_socket, samples)

    final_event, latency_event = await collector.wait_for_turn(event_start, timeout_s)
    await asyncio.sleep(0.2)

    latency = latency_event["latency"]
    audio = summarize_playback_chunks(sink.chunks[chunk_start:])
    return {
        "direction": f"{source}->{target}",
        "source_lang": source,
        "target_lang": target,
        "speed_mode": speed,
        "translated_text": str(final_event.get("translatedText") or ""),
        "capture_ms": round(float(latency.get("captureMs") or 0.0), 2),
        "asr_ms": round(float(latency.get("asrMs") or 0.0), 2),
        "mt_ttft_ms": round(float(latency.get("mtTtftMs") or 0.0), 2),
        "tts_ttfa_ms": round(float(latency.get("ttsTtfaMs") or 0.0), 2),
        "total_ttfa_ms": round(float(latency.get("totalTtfaMs") or 0.0), 2),
        "tts_samples": int(audio["samples"]),
        "audio_valid": bool(audio["valid"]),
    }


async def _sample_metrics(runtime: Any) -> dict[str, Any]:
    snapshot = await asyncio.to_thread(runtime.telemetry.snapshot)
    process = psutil.Process(os.getpid())
    return {
        "vram_mb": round(float(snapshot.vram_used_mb), 2),
        "rss_mb": round(process.memory_info().rss / (1024.0 * 1024.0), 2),
        "threads": int(process.num_threads()),
    }


def _count_llama_processes() -> int:
    count = 0
    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").casefold() == "llama-server.exe":
            count += 1
    return count


def _current_vram_mb() -> float:
    import pynvml

    pynvml.nvmlInit()
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        info = pynvml.nvmlDeviceGetMemoryInfo(handle)
        return round(float(info.used) / (1024.0 * 1024.0), 2)
    finally:
        pynvml.nvmlShutdown()


def _engine_versions() -> dict[str, Any]:
    from importlib.metadata import PackageNotFoundError, version

    def package(name: str) -> str | None:
        with contextlib.suppress(PackageNotFoundError):
            return version(name)
        return None

    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "faster_whisper": package("faster-whisper"),
        "ctranslate2": package("ctranslate2"),
        "sherpa_onnx": package("sherpa-onnx"),
        "onnxruntime": package("onnxruntime"),
        "fastapi": package("fastapi"),
        "uvicorn": package("uvicorn"),
    }


# --------------------------------------------------------------------------------------
# Fault injection
# --------------------------------------------------------------------------------------


async def _fault_llama_crash(
    runtime: Any,
    client: httpx.AsyncClient,
    audio_socket: Any,
    collector: EventCollector,
    sink: RecordingPlaybackSink,
    samples: np.ndarray,
    collector_started: float,
    *,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    """Kill the real ``llama-server.exe`` and prove the next turn auto-restarts it."""
    manager = runtime.llama_server
    old_status = manager.status()
    old_pid = old_status.pid
    if not isinstance(old_pid, int) or old_pid <= 0:
        return {"passed": False, "detail": "no live llama-server PID to kill"}

    killed_at = time.perf_counter()
    with contextlib.suppress(psutil.NoSuchProcess):
        psutil.Process(old_pid).kill()
    for _ in range(100):
        if not psutil.pid_exists(old_pid):
            break
        await asyncio.sleep(0.1)
    old_process_gone = not psutil.pid_exists(old_pid)

    row = await _run_turn(
        client,
        audio_socket,
        collector,
        sink,
        samples,
        "en",
        "vi",
        "ultraFast",
        timeout_s=timeout_s,
    )
    new_status = manager.status()
    new_pid = new_status.pid
    passed = (
        old_process_gone
        and isinstance(new_pid, int)
        and new_pid > 0
        and new_pid != old_pid
        and bool(row["translated_text"].strip())
        and row["audio_valid"] is True
    )
    return {
        "passed": passed,
        "killed_pid": old_pid,
        "new_pid": new_pid,
        "old_process_gone": old_process_gone,
        "restart_count": new_status.restart_count,
        "recovery_ms": round((time.perf_counter() - killed_at) * 1000.0, 2),
        "turn": row,
        "detail": (
            f"killed_pid={old_pid} new_pid={new_pid} translated="
            f"{bool(row['translated_text'].strip())} audio_valid={row['audio_valid']}"
        ),
        "elapsed_s": round(time.perf_counter() - collector_started, 2),
    }


async def _fault_ws_churn(
    client: httpx.AsyncClient,
    collector: EventCollector,
    events_uri: str,
    audio_uri: str,
) -> dict[str, Any]:
    """Abruptly drop 20 event sockets and push 10 malformed audio frames."""
    started = time.perf_counter()
    before = len(collector.events)
    dropped = 0
    for _ in range(WS_CHURN_CONNECTIONS):
        socket = await websockets.connect(events_uri, max_size=4 * 1024 * 1024)
        socket.transport.abort()
        dropped += 1
        await asyncio.sleep(0.03)

    bad_frames = 0
    async with websockets.connect(audio_uri, max_size=4 * 1024 * 1024) as bad_socket:
        for _ in range(BAD_AUDIO_FRAMES // 2):
            await bad_socket.send(bytes([0x01, 0x02, 0x03]))
            bad_frames += 1
        for _ in range(BAD_AUDIO_FRAMES // 2):
            await bad_socket.send("malformed text frame")
            bad_frames += 1
        await asyncio.sleep(0.2)

    await asyncio.sleep(1.5)
    after = len(collector.events)
    status_response = await _request(client, "GET", "/api/session/status")
    session_state = (
        status_response.json().get("state") if status_response.status_code == 200 else None
    )
    passed = (
        dropped == WS_CHURN_CONNECTIONS
        and bad_frames == BAD_AUDIO_FRAMES
        and after > before
        and session_state == "running"
    )
    return {
        "passed": passed,
        "abrupt_connections": dropped,
        "bad_frames": bad_frames,
        "events_before": before,
        "events_after": after,
        "session_state": session_state,
        "detail": (
            f"churn={dropped} bad_frames={bad_frames} events={before}->{after} "
            f"state={session_state}"
        ),
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }


def _volume_restore_probe() -> VolumeProbeResult:
    """Live ``pycaw`` duck/restore probe against a disposable audio-playing child."""
    import comtypes
    from app.audio.ducking import AutoDuckingController, PycawVolumeBackend

    child_script = (
        "import time\n"
        "import numpy as np\n"
        "import sounddevice as sd\n"
        "stream = sd.OutputStream(samplerate=44100, channels=1, dtype='float32')\n"
        "stream.start()\n"
        "silence = np.zeros((2205, 1), dtype='float32')\n"
        "for _ in range(220):\n"
        "    stream.write(silence)\n"
        "stream.stop()\n"
        "stream.close()\n"
        "time.sleep(0.5)\n"
    )
    # ``.venv\\python.exe`` is a redirector on Windows: it hands off to the base
    # interpreter and exits, so the audio session would belong to another PID.
    # Launching the base interpreter directly (with the venv packages on
    # PYTHONPATH) keeps ``Popen.pid`` == the session owner PID.
    base_python = Path(sys.base_prefix) / "python.exe"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(sys.prefix) / "Lib" / "site-packages")
    child = subprocess.Popen(
        [str(base_python), "-c", child_script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
    )
    comtypes.CoInitialize()
    try:
        probe = PycawVolumeBackend()
        pid = child.pid
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and pid not in probe.get_volumes({pid}):
            time.sleep(0.25)
        if pid not in probe.get_volumes({pid}):
            return {"passed": False, "detail": "no WASAPI session appeared for the probe child"}

        probe.set_volume(pid, 1.0)
        time.sleep(0.25)
        baseline = float(probe.get_volumes({pid}).get(pid, 1.0))
        target_level = round(baseline * 0.25, 4)

        def wait_for_level(expected: float, tolerance: float, timeout_s: float = 4.0) -> float:
            end = time.monotonic() + timeout_s
            current = probe.get_volumes({pid}).get(pid, -1.0)
            while time.monotonic() < end:
                current = probe.get_volumes({pid}).get(pid, -1.0)
                if current >= 0.0 and abs(current - expected) <= tolerance:
                    return float(current)
                time.sleep(0.05)
            return float(current)

        def duck_cycle(controller: AutoDuckingController) -> float:
            controller.start()
            controller.on_speaking_changed(True)
            controller.wait_until_settled(4.0)
            return wait_for_level(target_level, 0.02)

        stop_controller = AutoDuckingController(
            target_pid=pid,
            ducking_level=0.25,
            duck_ramp_ms=40.0,
            restore_ramp_ms=40.0,
            ramp_step_ms=10.0,
        )
        ducked_stop = duck_cycle(stop_controller)
        stop_controller.stop()
        restored_stop = wait_for_level(baseline, 0.01)

        exit_controller = AutoDuckingController(
            target_pid=pid,
            ducking_level=0.25,
            duck_ramp_ms=40.0,
            restore_ramp_ms=40.0,
            ramp_step_ms=10.0,
        )
        ducked_exit = duck_cycle(exit_controller)
        exit_controller.__exit__(None, None, None)
        restored_exit = wait_for_level(baseline, 0.01)

        passed = (
            abs(ducked_stop - target_level) <= 0.02
            and abs(restored_stop - baseline) <= 0.01
            and abs(ducked_exit - target_level) <= 0.02
            and abs(restored_exit - baseline) <= 0.01
        )
        return {
            "passed": passed,
            "pid": pid,
            "baseline": round(baseline, 4),
            "target_level": target_level,
            "ducked_stop": round(ducked_stop, 4),
            "restored_stop": round(restored_stop, 4),
            "ducked_exit": round(ducked_exit, 4),
            "restored_exit": round(restored_exit, 4),
            "detail": (
                f"baseline={baseline:.4f} duck={ducked_stop:.4f} stop_restored={restored_stop:.4f} "
                f"exit_restored={restored_exit:.4f}"
            ),
        }
    finally:
        comtypes.CoUninitialize()
        child.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=5.0)
        if child.poll() is None:
            child.kill()


async def _fault_csharp_circuits(base_url: str, timeout_s: float = 300.0) -> dict[str, Any]:
    environment = os.environ.copy()
    environment[C_SHARP_TEST_ENV] = base_url
    command = [
        "dotnet",
        "test",
        str(WEB_SOLUTION),
        "--configuration",
        "Release",
        "--no-build",
        "--filter",
        C_SHARP_FILTER,
        "--verbosity",
        "minimal",
        "--nologo",
    ]
    started = time.perf_counter()
    try:
        completed = await asyncio.to_thread(
            subprocess.run,
            command,
            cwd=str(WEB_DIR),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "passed": False,
            "exit_code": None,
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "output_tail": f"dotnet test timed out after {timeout_s:.0f}s: {exc}",
            "detail": "dotnet test timed out",
        }

    output = (completed.stdout or "") + (completed.stderr or "")
    lines = [line for line in output.strip().splitlines() if line.strip()]
    return {
        "passed": completed.returncode == 0,
        "exit_code": completed.returncode,
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
        "output_tail": "\n".join(lines[-20:]),
        "detail": f"dotnet test exit={completed.returncode}",
    }


# --------------------------------------------------------------------------------------
# Soak orchestration
# --------------------------------------------------------------------------------------


def _clip_for(source: str, index: int) -> str:
    clips = CLIPS_BY_SOURCE[source]
    return clips[index % len(clips)]


async def _soak_loop(
    args: argparse.Namespace,
    *,
    client: httpx.AsyncClient,
    audio_socket: Any,
    collector: EventCollector,
    sink: RecordingPlaybackSink,
    runtime: Any,
    samples: Mapping[str, Any],
    report: dict[str, Any],
) -> None:
    """Drive the dense meeting-length soak until duration + utterance + stress goals."""
    started = time.monotonic()
    duration_s = max(float(args.duration_minutes), 0.0) * 60.0
    normal_rows: list[dict[str, Any]] = []
    time_series: list[dict[str, Any]] = []
    stress_events: list[dict[str, Any]] = []
    barge_records: list[dict[str, Any]] = []
    hot_switch_count = 0
    current_direction: tuple[str, str] | None = None
    current_speed: str | None = None
    turn_index = 0
    stress_index = 0
    barge_points = {9, 19, 29}

    while True:
        elapsed = time.monotonic() - started
        finished = (
            elapsed >= duration_s
            and len(normal_rows) >= args.min_utterances
            and len(stress_events) >= MIN_STRESS_CLIPS
        )
        if finished:
            break
        if turn_index > 400:
            raise SoakError("Soak loop exceeded 400 turns without meeting its goals")

        source, target = DIRECTIONS[turn_index % len(DIRECTIONS)]
        speed = "balanced" if turn_index % 4 == 3 else "ultraFast"
        if (source, target) != current_direction or speed != current_speed:
            hot_switch_count += 1
            current_direction = (source, target)
            current_speed = speed

        clip_id = _clip_for(source, turn_index)
        clip_samples, _samplerate = load_wav_pcm16(samples[clip_id].wav_path)

        if turn_index in barge_points and len(barge_records) < BARGE_IN_TARGET:
            await _apply_config(client, source, target, speed)
            await asyncio.sleep(0.1)
            cancel_started = time.perf_counter()
            await _send_clip(audio_socket, clip_samples)
            cancel_response = await _request(client, "POST", "/api/session/cancel")
            await asyncio.sleep(0.8)
            follow_up = await _run_turn(
                client,
                audio_socket,
                collector,
                sink,
                clip_samples,
                source,
                target,
                speed,
                timeout_s=args.turn_timeout,
            )
            recovered = (
                cancel_response.status_code == 200
                and bool(follow_up["translated_text"].strip())
                and follow_up["audio_valid"] is True
            )
            barge_records.append(
                {
                    "turn": turn_index,
                    "direction": f"{source}->{target}",
                    "cancel_status": cancel_response.status_code,
                    "cancel_after_ms": round((time.perf_counter() - cancel_started) * 1000.0, 2),
                    "follow_up_ttfa_ms": follow_up["total_ttfa_ms"],
                    "recovered": recovered,
                }
            )
            _LOGGER.info(
                "barge-in %d: cancel=%s follow_up_valid=%s",
                len(barge_records),
                cancel_response.status_code,
                follow_up["audio_valid"],
            )
            turn_index += 1
            continue

        row = await _run_turn(
            client,
            audio_socket,
            collector,
            sink,
            clip_samples,
            source,
            target,
            speed,
            timeout_s=args.turn_timeout,
        )
        row["turn"] = turn_index
        normal_rows.append(row)
        metrics = await _sample_metrics(runtime)
        metrics.update(
            {
                "turn": turn_index,
                "elapsed_s": round(time.monotonic() - started, 2),
                "ttfa_ms": row["total_ttfa_ms"],
                "direction": row["direction"],
                "speed_mode": speed,
                "kind": "speech",
            }
        )
        time_series.append(metrics)
        _LOGGER.info(
            "soak %d %s %s: %.1f ms valid=%s",
            len(normal_rows),
            row["direction"],
            clip_id,
            row["total_ttfa_ms"],
            row["audio_valid"],
        )
        turn_index += 1

        if len(normal_rows) % 4 == 0 and (
            len(stress_events) < MIN_STRESS_CLIPS or len(normal_rows) % 8 == 0
        ):
            stress_clip = STRESS_CLIPS[stress_index % len(STRESS_CLIPS)]
            await collector.wait_until_finals_quiet(quiet_s=0.5, timeout_s=5.0)
            before = collector.count_final_events()
            stress_samples, _samplerate = load_wav_pcm16(samples[stress_clip].wav_path)
            await _send_clip(audio_socket, stress_samples)
            await asyncio.sleep(2.0)
            emitted = max(collector.count_final_events() - before, 0)
            stress_events.append({"clip": stress_clip, "final_events": emitted})
            stress_index += 1
            metrics = await _sample_metrics(runtime)
            metrics.update(
                {
                    "turn": turn_index,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "ttfa_ms": None,
                    "direction": "stress",
                    "speed_mode": speed,
                    "kind": "stress",
                }
            )
            time_series.append(metrics)
            _LOGGER.info("soak stress %s: final events=%d", stress_clip, emitted)

    ultra_rows = [row for row in normal_rows if row["speed_mode"] == "ultraFast"]
    valid_turns = sum(1 for row in normal_rows if row["audio_valid"])
    ultra_stats = compute_percentiles([row["total_ttfa_ms"] for row in ultra_rows])
    hallucinations = sum(int(item["final_events"]) for item in stress_events)

    report["utterances_completed"] = len(normal_rows)
    report["directions"] = sorted({row["direction"] for row in normal_rows})
    report["hot_switch_count"] = hot_switch_count
    report["samples"] = time_series
    report["audio_valid_rate"] = round(valid_turns / len(normal_rows), 4) if normal_rows else 0.0
    report["ultra_fast"] = {
        "turns": ultra_rows,
        "ttfa_stats": ultra_stats,
        "ttfa_p50_ms": ultra_stats["p50_ms"],
        "ttfa_p95_ms": ultra_stats["p95_ms"],
    }
    report["balanced_turn_count"] = sum(1 for row in normal_rows if row["speed_mode"] == "balanced")
    report["stress"] = {
        "clips": stress_events,
        "clip_count": len(stress_events),
        "hallucinations": hallucinations,
    }
    report["barge_in"] = {
        "attempts": len(barge_records),
        "recovered": sum(1 for record in barge_records if record["recovered"]),
        "records": barge_records,
    }
    report["elapsed_s"] = round(time.monotonic() - started, 2)


async def _run_soak_async(args: argparse.Namespace) -> dict[str, Any]:
    import app as backend_app

    backend_app.register_cuda_dll_dirs()

    import uvicorn
    from app.core.config import AppSettings
    from app.main import build_production_runtime, create_app

    clips = {clip.clip_id: clip for clip in load_golden_manifest(MANIFEST_PATH)}
    required = (*STRESS_CLIPS, "vi_01", "en_01", "zh_01")
    missing = [clip_id for clip_id in required if clip_id not in clips]
    if missing:
        raise SoakError(f"Golden manifest is missing required clips: {missing}")

    base_url = f"http://127.0.0.1:{args.port}"
    ws_base = f"ws://127.0.0.1:{args.port}"
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "base_url": base_url,
        "engines": _engine_versions(),
        "config": {
            "duration_minutes": float(args.duration_minutes),
            "min_utterances": int(args.min_utterances),
            "stream_pace_s": STREAM_PACE_S,
            "barge_in_target": BARGE_IN_TARGET,
            "ws_churn_connections": WS_CHURN_CONNECTIONS,
            "bad_audio_frames": BAD_AUDIO_FRAMES,
            "min_stress_clips": MIN_STRESS_CLIPS,
        },
        "warm_start": {},
        "end": {},
        "drift": {},
        "samples": [],
        "utterances_completed": 0,
        "directions": [],
        "hot_switch_count": 0,
        "audio_valid_rate": 0.0,
        "ultra_fast": {},
        "balanced_turn_count": 0,
        "stress": {},
        "barge_in": {},
        "faults": {},
        "hardware": {},
        "cleanup": {},
        "soak_gates": {},
    }

    settings = AppSettings()
    runtime = build_production_runtime(settings)
    sink = RecordingPlaybackSink()
    runtime.orchestrator._playback_factory = lambda _config: sink

    application = create_app(
        runtime=runtime,
        settings=settings,
        preload_models=True,
        telemetry_interval_s=0.5,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=args.port,
            log_level="warning",
            access_log=False,
            timeout_keep_alive=30,
        )
    )

    failure: str | None = None
    monitor = VramPeakMonitor(vram_budget_mb=VRAM_BUDGET_MB, interval_s=0.05)
    monitor.__enter__()
    serve_task = asyncio.create_task(server.serve(), name="p6-soak-uvicorn")
    try:
        try:
            async with httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(180.0)) as client:
                report["health"] = await _wait_for_health(client, args.health_timeout)
                events_uri = f"{ws_base}/ws/events"
                audio_uri = f"{ws_base}/ws/audio-in"
                async with (
                    websockets.connect(events_uri, max_size=4 * 1024 * 1024) as events_socket,
                    websockets.connect(audio_uri, max_size=4 * 1024 * 1024) as audio_socket,
                ):
                    collector = EventCollector()
                    pump = asyncio.create_task(_pump_events(events_socket, collector))
                    try:
                        session_response = await _request(
                            client,
                            "POST",
                            "/api/session/start",
                            json=_config_payload("vi", "en", "ultraFast"),
                        )
                        if session_response.status_code != 200:
                            raise SoakError(
                                f"POST /api/session/start failed: {session_response.status_code}"
                            )
                        report["session"] = {"start": session_response.json()}
                        await asyncio.sleep(0.5)

                        warm_samples, _samplerate = load_wav_pcm16(clips["en_01"].wav_path)
                        await _run_turn(
                            client,
                            audio_socket,
                            collector,
                            sink,
                            warm_samples,
                            "en",
                            "vi",
                            "ultraFast",
                            timeout_s=args.turn_timeout,
                        )
                        await asyncio.sleep(1.0)
                        warm_metrics = await _sample_metrics(runtime)
                        warm_metrics["elapsed_s"] = 0.0
                        report["warm_start"] = warm_metrics

                        soak_started = time.perf_counter()
                        await _soak_loop(
                            args,
                            client=client,
                            audio_socket=audio_socket,
                            collector=collector,
                            sink=sink,
                            runtime=runtime,
                            samples=clips,
                            report=report,
                        )
                        _LOGGER.info("soak loop complete; running live fault injections")

                        report["faults"]["llama_crash_recovery"] = await _fault_llama_crash(
                            runtime,
                            client,
                            audio_socket,
                            collector,
                            sink,
                            load_wav_pcm16(clips["en_06"].wav_path)[0],
                            soak_started,
                            timeout_s=args.fault_timeout,
                        )
                        _LOGGER.info(
                            "fault llama_crash_recovery passed=%s",
                            report["faults"]["llama_crash_recovery"]["passed"],
                        )

                        report["faults"]["ws_churn_resilience"] = await _fault_ws_churn(
                            client,
                            collector,
                            f"{ws_base}/ws/events",
                            f"{ws_base}/ws/audio-in",
                        )
                        _LOGGER.info(
                            "fault ws_churn_resilience passed=%s",
                            report["faults"]["ws_churn_resilience"]["passed"],
                        )

                        barge = report.get("barge_in") or {}
                        report["faults"]["barge_in_recovery"] = {
                            "passed": int(barge.get("attempts") or 0) >= BARGE_IN_TARGET
                            and int(barge.get("recovered") or 0) >= BARGE_IN_TARGET,
                            "attempts": barge.get("attempts"),
                            "recovered": barge.get("recovered"),
                            "detail": (
                                f"attempts={barge.get('attempts')} "
                                f"recovered={barge.get('recovered')}"
                            ),
                        }

                        volume_result = await asyncio.to_thread(_volume_restore_probe)
                        report["faults"]["volume_restore_verified"] = volume_result
                        _LOGGER.info(
                            "fault volume_restore_verified passed=%s",
                            volume_result["passed"],
                        )

                        report["faults"]["csharp_circuit_cleanup"] = await _fault_csharp_circuits(
                            base_url, args.csharp_timeout
                        )
                        _LOGGER.info(
                            "fault csharp_circuit_cleanup passed=%s",
                            report["faults"]["csharp_circuit_cleanup"]["passed"],
                        )

                        end_metrics = await _sample_metrics(runtime)
                        end_metrics["elapsed_s"] = round(time.perf_counter() - soak_started, 2)
                        report["end"] = end_metrics

                        stop_response = await _request(client, "POST", "/api/session/stop")
                        report["session"]["stop"] = {
                            "status": stop_response.status_code,
                            "state": (
                                stop_response.json().get("state")
                                if stop_response.status_code == 200
                                else None
                            ),
                        }
                    finally:
                        pump.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await pump
        except Exception as exc:  # noqa: BLE001 - report the live failure, then tear down
            failure = f"{type(exc).__name__}: {exc}"
            _LOGGER.exception("Soak verification failed; writing the partial report")
    finally:
        if not serve_task.done():
            server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(serve_task, timeout=90.0)
        await asyncio.sleep(1.5)

        resources: Any | None = None
        with contextlib.suppress(Exception):
            resources = monitor.summary()
        monitor.__exit__(None, None, None)

        vram_after = 0.0
        with contextlib.suppress(Exception):
            vram_after = _current_vram_mb()

        if resources is not None:
            report["hardware"] = {
                "gpu_name": monitor.gpu_name,
                "peak_vram_mb": round(resources.peak_vram_mb, 2),
                "baseline_vram_mb": round(resources.baseline_vram_mb, 2),
                "delta_vram_mb": round(resources.delta_vram_mb, 2),
                "budget_mb": VRAM_BUDGET_MB,
                "within_budget": resources.within_budget,
                "avg_cpu_percent": round(resources.avg_cpu_percent, 2),
                "peak_cpu_percent": round(resources.peak_cpu_percent, 2),
                "samples": resources.samples,
                "vram_after_teardown_mb": vram_after,
            }
        else:
            report["hardware"] = {
                "gpu_name": monitor.gpu_name,
                "peak_vram_mb": None,
                "budget_mb": VRAM_BUDGET_MB,
                "within_budget": False,
                "vram_after_teardown_mb": vram_after,
            }

        samples = [sample for sample in report.get("samples") or [] if isinstance(sample, Mapping)]
        if samples:
            report["drift"] = {
                "vram": compute_drift([float(sample["vram_mb"]) for sample in samples]),
                "rss": compute_drift([float(sample["rss_mb"]) for sample in samples]),
                "threads": compute_drift([float(sample["threads"]) for sample in samples]),
            }
        else:
            report["drift"] = {}

        report["cleanup"] = {
            "zombie_llama_processes": _count_llama_processes(),
            "vram_after_mb": vram_after,
            "session_stopped": bool((report.get("session") or {}).get("stop")),
        }
        report["soak_gates"] = evaluate_soak_gates(report)
        report["status"] = (
            "ok" if failure is None and report["soak_gates"]["all_passed"] else "error"
        )
        if failure is not None:
            report["error"] = failure
        _write_report(Path(args.output), report)

    if failure is not None:
        raise SoakError(f"Soak verification failed: {failure}")
    return report


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(
        report,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
        default=lambda value: value.item() if hasattr(value, "item") else str(value),
    )
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the P6-T02 real-hardware soak and live fault injection suite."
    )
    parser.add_argument("--duration-minutes", type=float, default=DEFAULT_DURATION_MINUTES)
    parser.add_argument("--min-utterances", type=int, default=DEFAULT_MIN_UTTERANCES)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--health-timeout", type=float, default=300.0)
    parser.add_argument("--turn-timeout", type=float, default=30.0)
    parser.add_argument("--fault-timeout", type=float, default=120.0)
    parser.add_argument("--csharp-timeout", type=float, default=300.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    if args.duration_minutes <= 0.0:
        print("--duration-minutes must be positive", file=sys.stderr)
        return 2
    if args.min_utterances < 1:
        print("--min-utterances must be at least 1", file=sys.stderr)
        return 2

    try:
        report = asyncio.run(_run_soak_async(args))
    except Exception as exc:  # noqa: BLE001 - the CLI turns any failure into exit code 1
        print(f"Soak verification failed: {exc}", file=sys.stderr)
        return 1

    ultra = report["ultra_fast"]
    drift = report["drift"]
    faults = report["faults"]
    print(
        "SOAK: "
        f"utterances={report['utterances_completed']} | "
        f"directions={len(report['directions'])}/6 | "
        f"hot_switches={report['hot_switch_count']} | "
        f"ttfa p50={ultra['ttfa_p50_ms']} ms / p95={ultra['ttfa_p95_ms']} ms | "
        f"peak_vram={report['hardware']['peak_vram_mb']} MB | "
        f"drift vram={drift['vram']['drift']} MB rss={drift['rss']['drift']} MB "
        f"threads={drift['threads']['drift']} | "
        f"stress={report['stress']['clip_count']} clips/"
        f"{report['stress']['hallucinations']} halluc | "
        f"faults={sum(1 for name in FAULT_NAMES if faults.get(name, {}).get('passed'))}/5 | "
        f"zombies={report['cleanup']['zombie_llama_processes']} | "
        f"all_passed={report['soak_gates']['all_passed']}"
    )
    return 0 if report["soak_gates"]["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
