"""End-to-end SLA verification of the real Python Sidecar (``P6-T01``).

This benchmark starts the **production** FastAPI Sidecar
(:func:`app.main.build_production_runtime` + :func:`app.main.create_app`) on
``127.0.0.1:8001`` with every real engine resident -- CPU Silero VAD v5, GPU
``faster-whisper`` ``int8`` ASR, the isolated GPU ``llama-server.exe`` MT engine
and the CPU Piper TTS router -- then drives it exclusively through the frozen
wire contract the Blazor cockpit uses:

* ``POST/PATCH /api/session/*`` and ``GET /api/health`` over REST,
* binary ``16 kHz`` mono PCM16LE frames over ``WS /ws/audio-in``,
* every ``SidecarEventDto`` (including NVML telemetry) over ``WS /ws/events``.

Only one object is swapped out: the speaker output. ``playback_factory`` returns
a :class:`RecordingPlaybackSink` that accepts exactly the same calls
``PipelineOrchestrator`` makes on :class:`app.audio.playback.HeadphoneOutputEngine`
(``start`` / ``stop`` / ``set_adaptive_speed`` / ``set_playback_state_callback`` /
``recommended_tts_speed`` / ``queued_seconds`` / ``enqueue`` / ``flush``) while
recording the real TTS PCM chunks, so no sound is played yet every synthesised
sample is measured for NaN / silence defects.

The script proves the ``ADR-004`` SLA on the RTX 3050 6 GB workstation and writes
``benchmarks/e2e_sla_report.json`` (exit ``0`` only when every gate passes).

Usage::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\verify_e2e_sla.py \
        --run-csharp-roundtrip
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
import statistics
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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

from benchmarks.harness import (  # noqa: E402
    VramPeakMonitor,
    load_golden_manifest,
    load_wav_pcm16,
)

SCHEMA_VERSION: Final[str] = "p6-t01-e2e-sla-v1"
MANIFEST_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "golden_manifest.json"
OUTPUT_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "e2e_sla_report.json"
WEB_DIR: Final[Path] = _REPO_ROOT / "web"
WEB_SOLUTION: Final[Path] = WEB_DIR / "V2VInterpreter.sln"

TARGET_SAMPLE_RATE_HZ: Final[int] = 16_000
AUDIO_FRAME_BYTES: Final[int] = 1024
AUDIO_FRAME_SAMPLES: Final[int] = 512
TRAILING_SILENCE_FRAMES: Final[int] = 25
#: The Blazor ``AudioWorklet`` delivers one 1024-byte frame every 32 ms. Replaying a WAV
#: faster than real time saturates the ASR partial queue (a backlog no live browser can
#: create), so the benchmark feeds frames at the same 32 ms cadence the product receives.
STREAM_PACE_S: Final[float] = 0.032
DEFAULT_PORT: Final[int] = 8001
VRAM_BUDGET_MB: Final[float] = 4800.0
TTFA_P50_LIMIT_MS: Final[float] = 850.0
TTFA_P95_LIMIT_MS: Final[float] = 1000.0
C_SHARP_FILTER: Final[str] = "FullyQualifiedName~SidecarLiveRoundTripTests"
C_SHARP_TEST_ENV: Final[str] = "V2V_LIVE_SIDECAR_URL"

ULTRA_FAST_PLAN: Final[tuple[tuple[str, str, tuple[str, str]], ...]] = (
    ("vi", "en", ("vi_01", "vi_02")),
    ("vi", "zh", ("vi_01", "vi_02")),
    ("en", "vi", ("en_01", "en_02")),
    ("en", "zh", ("en_01", "en_02")),
    ("zh", "vi", ("zh_01", "zh_02")),
    ("zh", "en", ("zh_01", "zh_02")),
)
BALANCED_PLAN: Final[tuple[tuple[str, str, str], ...]] = (
    ("en", "vi", "en_05"),
    ("vi", "en", "vi_05"),
    ("zh", "en", "zh_05"),
)
STRESS_CLIPS: Final[tuple[str, ...]] = (
    "stress_01_silence",
    "stress_02_hvac_hum",
    "stress_03_keyboard_clicks",
)
EXPECTED_DIRECTIONS: Final[frozenset[str]] = frozenset(
    {"vi->en", "vi->zh", "en->vi", "en->zh", "zh->vi", "zh->en"}
)
EXPECTED_BALANCED_DIRECTIONS: Final[frozenset[str]] = frozenset({"en->vi", "vi->en", "zh->en"})
GLOSSARY_TERMS: Final[tuple[tuple[str, str], ...]] = (
    ("Kubernetes", "Kubernetes"),
    ("latency", "độ trễ"),
)
FINAL_EVENT_TYPES: Final[frozenset[str]] = frozenset({"finalAsr", "finalMt"})

_LOGGER: Final[logging.Logger] = logging.getLogger("verify_e2e_sla")


class E2eSlaError(RuntimeError):
    """Raised when a live stage of the E2E verification cannot be completed."""


# --------------------------------------------------------------------------------------
# Pure helpers (unit-tested by tests/test_e2e_sla.py)
# --------------------------------------------------------------------------------------


def slice_wav_to_pcm16_frames(
    samples: Sequence[int] | np.ndarray,
    *,
    frame_bytes: int = AUDIO_FRAME_BYTES,
) -> list[bytes]:
    """Split mono int16 PCM into fixed ``frame_bytes`` packets, zero-padding the tail.

    ``frame_bytes`` must be an even number of bytes (one Int16 sample is two bytes)
    and ``frame_bytes // 2`` must fill exactly one ``16 kHz`` frame the Sidecar
    accepts. The final packet is padded with ``0x00`` so every WebSocket message is
    the frozen ``1024``-byte frame.
    """
    if frame_bytes <= 0 or frame_bytes % 2 != 0:
        raise ValueError(f"frame_bytes must be a positive even number, got {frame_bytes!r}")

    array = np.asarray(samples)
    if array.ndim != 1:
        raise ValueError(f"samples must be a mono 1-D array, got shape {array.shape}")
    if array.size == 0:
        return []
    if array.dtype != np.int16:
        raise ValueError(f"samples must be int16 PCM, got dtype {array.dtype}")

    payload = array.astype(np.int16, copy=False).tobytes()
    frames = [
        payload[offset : offset + frame_bytes] for offset in range(0, len(payload), frame_bytes)
    ]
    if len(frames[-1]) < frame_bytes:
        frames[-1] = frames[-1] + b"\x00" * (frame_bytes - len(frames[-1]))
    return frames


def silent_pcm16_frames(
    count: int = TRAILING_SILENCE_FRAMES,
    *,
    frame_bytes: int = AUDIO_FRAME_BYTES,
) -> list[bytes]:
    """Return ``count`` all-zero Int16 frames (digital silence gets no VAD trigger)."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"count must be a non-negative integer, got {count!r}")
    if frame_bytes <= 0 or frame_bytes % 2 != 0:
        raise ValueError(f"frame_bytes must be a positive even number, got {frame_bytes!r}")
    frame = b"\x00" * frame_bytes
    return [frame for _ in range(count)]


def _percentile(ordered: Sequence[float], percent: float) -> float:
    """Linear interpolation between closest ranks (Hyndman & Fan type 7)."""
    rank = (len(ordered) - 1) * percent / 100.0
    lower = math.floor(rank)
    upper = min(lower + 1, len(ordered) - 1)
    weight = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


def compute_percentiles(samples_ms: Sequence[float]) -> dict[str, float | int]:
    """Summarise latency samples in milliseconds with count/min/mean/p50/p95/max."""
    values = [float(sample) for sample in samples_ms]
    if not values:
        raise ValueError("samples_ms must contain at least one latency sample")
    if any(not math.isfinite(value) or value < 0.0 for value in values):
        raise ValueError("every latency sample must be finite and greater than or equal to 0")

    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 2),
        "mean_ms": round(statistics.fmean(ordered), 2),
        "p50_ms": round(_percentile(ordered, 50.0), 2),
        "p95_ms": round(_percentile(ordered, 95.0), 2),
        "max_ms": round(ordered[-1], 2),
    }


def _gate(passed: bool, detail: str) -> dict[str, Any]:
    return {"passed": bool(passed), "detail": detail}


def evaluate_sla_gates(report: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate every ``ADR-004`` SLA gate from a finished report payload.

    The function is deliberately defensive: any missing or malformed section makes
    the matching gate fail instead of raising, so a degraded run still writes a
    complete report that explains exactly what was not proven.
    """
    ultra = report.get("ultra_fast") or {}
    ultra_turns = [turn for turn in (ultra.get("turns") or []) if isinstance(turn, Mapping)]
    ttfa_samples = [
        float(turn["total_ttfa_ms"])
        for turn in ultra_turns
        if isinstance(turn.get("total_ttfa_ms"), int | float)
    ]
    p50 = ultra.get("ttfa_p50_ms")
    p95 = ultra.get("ttfa_p95_ms")
    if not isinstance(p50, int | float) and ttfa_samples:
        p50 = compute_percentiles(ttfa_samples)["p50_ms"]
    if not isinstance(p95, int | float) and ttfa_samples:
        p95 = compute_percentiles(ttfa_samples)["p95_ms"]

    directions = {
        str(turn.get("direction")) for turn in ultra_turns if turn.get("direction") is not None
    }
    valid_turns = sum(1 for turn in ultra_turns if turn.get("audio_valid") is True)
    audio_valid_rate = ultra.get("audio_valid_rate")
    if not isinstance(audio_valid_rate, int | float) and ultra_turns:
        audio_valid_rate = valid_turns / len(ultra_turns)

    balanced = report.get("balanced") or {}
    balanced_turns = [turn for turn in (balanced.get("turns") or []) if isinstance(turn, Mapping)]
    balanced_directions = {
        str(turn.get("direction"))
        for turn in balanced_turns
        if turn.get("direction") is not None
    }
    balanced_valid = bool(balanced_turns) and all(
        turn.get("audio_valid") is True for turn in balanced_turns
    )

    stress = report.get("stress_gate") or {}
    stress_clips = [clip for clip in (stress.get("clips") or []) if isinstance(clip, Mapping)]
    hallucinations = stress.get("hallucinations")
    if not isinstance(hallucinations, int):
        hallucinations = sum(int(clip.get("final_events") or 0) for clip in stress_clips)

    hardware = report.get("hardware") or {}
    peak_vram = hardware.get("peak_vram_mb")

    exports = report.get("exports") or {}
    export_gate = all(
        isinstance(exports.get(fmt), Mapping) and exports[fmt].get("valid") is True
        for fmt in ("txt", "md", "srt")
    )

    csharp = report.get("csharp_roundtrip") or {}
    cleanup = report.get("cleanup") or {}
    zombies = cleanup.get("zombie_llama_processes")

    gates = {
        "ultra_fast_ttfa_p50": _gate(
            isinstance(p50, int | float) and float(p50) < TTFA_P50_LIMIT_MS,
            f"p50={p50!r} ms (limit < {TTFA_P50_LIMIT_MS})",
        ),
        "ultra_fast_ttfa_p95": _gate(
            isinstance(p95, int | float) and float(p95) < TTFA_P95_LIMIT_MS,
            f"p95={p95!r} ms (limit < {TTFA_P95_LIMIT_MS})",
        ),
        "ultra_fast_six_directions": _gate(
            directions == EXPECTED_DIRECTIONS,
            f"directions={sorted(directions)} expected={sorted(EXPECTED_DIRECTIONS)}",
        ),
        "ultra_fast_audio_valid_rate": _gate(
            isinstance(audio_valid_rate, int | float) and float(audio_valid_rate) == 1.0,
            f"audio_valid_rate={audio_valid_rate!r}",
        ),
        "balanced_three_directions": _gate(
            balanced_directions == EXPECTED_BALANCED_DIRECTIONS and balanced_valid,
            f"directions={sorted(balanced_directions)} valid={balanced_valid}",
        ),
        "stress_zero_hallucinations": _gate(
            hallucinations == 0 and len(stress_clips) >= 3,
            f"hallucinations={hallucinations!r} clips={len(stress_clips)}",
        ),
        "system_peak_vram": _gate(
            isinstance(peak_vram, int | float) and float(peak_vram) <= VRAM_BUDGET_MB,
            f"peak_vram_mb={peak_vram!r} (limit <= {VRAM_BUDGET_MB})",
        ),
        "transcript_exports": _gate(
            export_gate,
            "txt/md/srt must all be HTTP 200, non-empty, UTF-8; srt needs '-->'",
        ),
        "csharp_live_roundtrip": _gate(
            csharp.get("passed") is True,
            f"passed={csharp.get('passed')!r} exit_code={csharp.get('exit_code')!r}",
        ),
        "zero_zombie_llama_processes": _gate(
            zombies == 0,
            f"zombie_llama_processes={zombies!r}",
        ),
    }
    failures = [name for name, gate in gates.items() if not gate["passed"]]
    return {"all_passed": not failures, "gates": gates, "failures": failures}


# --------------------------------------------------------------------------------------
# Recording playback sink (same surface PipelineOrchestrator calls on the speaker)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlaybackChunk:
    """One recorded TTS chunk: real sample count, peak and invalid-sample count."""

    samples: int
    peak_abs: float
    invalid_samples: int


class RecordingPlaybackSink:
    """Headless ``HeadphoneOutputEngine`` stand-in that records real TTS PCM.

    It implements the exact methods :class:`app.orchestrator.PipelineOrchestrator`
    invokes, simulates a single-speed real-time drain for ``queued_seconds()`` and
    keeps every chunk summary so a silent or NaN chunk is caught per turn.
    """

    def __init__(self) -> None:
        self.chunks: list[PlaybackChunk] = []
        self._running = False
        self._adaptive_speed = True
        self._callback: Any | None = None
        self._queued_seconds = 0.0
        self._last_drain = time.monotonic()

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True
        self._queued_seconds = 0.0
        self._last_drain = time.monotonic()

    def stop(self) -> None:
        self._running = False
        self._queued_seconds = 0.0

    def set_adaptive_speed(self, enabled: bool) -> None:
        self._adaptive_speed = bool(enabled)

    def set_playback_state_callback(self, callback: Any | None) -> None:
        self._callback = callback

    def recommended_tts_speed(self) -> float:
        return 1.0

    def queued_seconds(self) -> float:
        self._drain()
        return round(max(self._queued_seconds, 0.0), 6)

    def enqueue(
        self,
        samples: np.ndarray,
        *,
        sample_rate_hz: int,
        already_speed_adjusted: bool = False,
    ) -> float:
        if sample_rate_hz <= 0:
            raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz!r}")
        array = np.asarray(samples)
        if array.ndim != 1:
            raise ValueError(f"samples must be a mono 1-D array, got shape {array.shape}")
        if array.size == 0:
            return 1.0

        floating = (
            array.astype(np.float64) / 32768.0
            if np.issubdtype(array.dtype, np.integer)
            else array.astype(np.float64)
        )
        finite = np.nan_to_num(floating, nan=0.0, posinf=0.0, neginf=0.0)
        self.chunks.append(
            PlaybackChunk(
                samples=int(array.size),
                peak_abs=round(float(np.max(np.abs(finite))), 6),
                invalid_samples=int(np.count_nonzero(~np.isfinite(floating))),
            )
        )
        self._drain()
        self._queued_seconds += float(array.size) / float(sample_rate_hz)
        if self._callback is not None:
            with contextlib.suppress(Exception):
                self._callback(True)
        return 1.0

    def flush(self) -> int:
        dropped = int(round(max(self._queued_seconds, 0.0) * TARGET_SAMPLE_RATE_HZ))
        self._queued_seconds = 0.0
        return dropped

    def _drain(self) -> None:
        now = time.monotonic()
        elapsed = max(now - self._last_drain, 0.0)
        self._last_drain = now
        self._queued_seconds = max(self._queued_seconds - elapsed, 0.0)


def summarize_playback_chunks(chunks: Sequence[PlaybackChunk]) -> dict[str, Any]:
    """Aggregate recorded chunks into the per-turn audio validity evidence."""
    samples = sum(chunk.samples for chunk in chunks)
    invalid_samples = sum(chunk.invalid_samples for chunk in chunks)
    peak_abs = max((chunk.peak_abs for chunk in chunks), default=0.0)
    valid = len(chunks) > 0 and samples > 0 and invalid_samples == 0 and peak_abs > 1e-3
    return {
        "chunk_count": len(chunks),
        "samples": samples,
        "invalid_samples": invalid_samples,
        "peak_abs": round(peak_abs, 6),
        "valid": valid,
    }


# --------------------------------------------------------------------------------------
# Live event collector and WebSocket helpers
# --------------------------------------------------------------------------------------

Event = dict[str, Any]


class EventCollector:
    """In-memory ``/ws/events`` recorder with awaitable predicate queries."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self._wake = asyncio.Event()

    def feed(self, event: Event) -> None:
        self.events.append(event)
        self._wake.set()

    def count_final_events(self) -> int:
        """Count emitted ``finalAsr`` / ``finalMt`` events carrying real text."""
        return sum(
            1
            for event in self.events
            if event.get("eventType") in FINAL_EVENT_TYPES
            and (event.get("sourceText") or event.get("translatedText"))
        )

    async def wait_for_turn(
        self, start_index: int, timeout_s: float
    ) -> tuple[Event, Event]:
        """Wait for the ``finalMt`` event and the first ``ttsStatus`` latency sample."""
        deadline = time.monotonic() + timeout_s
        index = start_index
        final_event: Event | None = None
        latency_event: Event | None = None
        while True:
            for event in self.events[index:]:
                if final_event is None and event.get("eventType") == "finalMt":
                    final_event = event
                if (
                    latency_event is None
                    and event.get("eventType") == "ttsStatus"
                    and isinstance(event.get("latency"), Mapping)
                ):
                    latency_event = event
            index = len(self.events)
            if final_event is not None and latency_event is not None:
                return final_event, latency_event

            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                raise E2eSlaError(
                    "Timed out waiting for finalMt + ttsStatus latency "
                    f"(finalMt={final_event is not None}, latency={latency_event is not None})"
                )
            self._wake.clear()
            for event in self.events[index:]:
                if final_event is None and event.get("eventType") == "finalMt":
                    final_event = event
                if (
                    latency_event is None
                    and event.get("eventType") == "ttsStatus"
                    and isinstance(event.get("latency"), Mapping)
                ):
                    latency_event = event
            index = len(self.events)
            with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), remaining)

    async def wait_until_finals_quiet(
        self, quiet_s: float = 0.6, timeout_s: float = 5.0
    ) -> None:
        """Let late events of the previous phase drain before the stress gate."""
        deadline = time.monotonic() + timeout_s
        last_count = self.count_final_events()
        quiet_since = time.monotonic()
        while time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            current = self.count_final_events()
            if current != last_count:
                last_count = current
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since >= quiet_s:
                return


async def _pump_events(socket: Any, collector: EventCollector) -> None:
    """Forward every text frame of ``/ws/events`` into the collector until closed."""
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


def _config_payload(source: str, target: str, speed: str) -> Event:
    """Browser-tab configuration body shared by start and hot PATCH calls."""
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
    raise last_error if last_error is not None else E2eSlaError("REST request failed silently")


async def _apply_config(client: httpx.AsyncClient, source: str, target: str, speed: str) -> None:
    payload = _config_payload(source, target, speed)
    response = await _request(client, "PATCH", "/api/session/config", json=payload)
    if response.status_code != 200:
        raise E2eSlaError(
            f"PATCH /api/session/config {source}->{target} {speed} failed: "
            f"{response.status_code} {response.text}"
        )


async def _send_clip(socket: Any, samples: np.ndarray, pace_s: float = STREAM_PACE_S) -> None:
    """Stream a WAV through ``/ws/audio-in`` then append digital silence for VAD commit."""
    for frame in slice_wav_to_pcm16_frames(samples):
        await socket.send(frame)
        await asyncio.sleep(pace_s)
    for frame in silent_pcm16_frames():
        await socket.send(frame)
        await asyncio.sleep(pace_s)


async def _run_turn(
    client: httpx.AsyncClient,
    audio_socket: Any,
    collector: EventCollector,
    sink: RecordingPlaybackSink,
    clip: Any,
    source: str,
    target: str,
    speed: str,
    *,
    timeout_s: float,
) -> dict[str, Any]:
    """Execute one real turn and return its measured latency/audio row."""
    await _apply_config(client, source, target, speed)
    await asyncio.sleep(0.12)
    event_start = len(collector.events)
    chunk_start = len(sink.chunks)

    samples, _samplerate = load_wav_pcm16(clip.wav_path)
    await _send_clip(audio_socket, samples)

    final_event, latency_event = await collector.wait_for_turn(event_start, timeout_s)
    await asyncio.sleep(0.2)

    latency = latency_event["latency"]
    audio = summarize_playback_chunks(sink.chunks[chunk_start:])
    return {
        "direction": f"{source}->{target}",
        "clip": clip.clip_id,
        "source_text": str(final_event.get("sourceText") or clip.text),
        "translated_text": str(final_event.get("translatedText") or ""),
        "capture_ms": round(float(latency.get("captureMs") or 0.0), 2),
        "asr_ms": round(float(latency.get("asrMs") or 0.0), 2),
        "mt_ttft_ms": round(float(latency.get("mtTtftMs") or 0.0), 2),
        "tts_ttfa_ms": round(float(latency.get("ttsTtfaMs") or 0.0), 2),
        "total_ttfa_ms": round(float(latency.get("totalTtfaMs") or 0.0), 2),
        "tts_samples": int(audio["samples"]),
        "tts_chunks": int(audio["chunk_count"]),
        "audio_peak_abs": float(audio["peak_abs"]),
        "audio_valid": bool(audio["valid"]),
        "speed_mode": speed,
    }


# --------------------------------------------------------------------------------------
# Health / hardware helpers
# --------------------------------------------------------------------------------------


async def _wait_for_health(client: httpx.AsyncClient, timeout_s: float) -> dict[str, Any]:
    """Poll ``GET /api/health`` until all four real engines report ready."""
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
    raise E2eSlaError(f"Sidecar health never became ready within {timeout_s:.0f}s: {last_state}")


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


def _package_version(name: str) -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    with contextlib.suppress(PackageNotFoundError):
        return version(name)
    return None


def _engine_versions() -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "faster_whisper": _package_version("faster-whisper"),
        "ctranslate2": _package_version("ctranslate2"),
        "sherpa_onnx": _package_version("sherpa-onnx"),
        "onnxruntime": _package_version("onnxruntime"),
        "fastapi": _package_version("fastapi"),
        "uvicorn": _package_version("uvicorn"),
    }


# --------------------------------------------------------------------------------------
# C# <-> Python live contract round-trip
# --------------------------------------------------------------------------------------


async def _run_csharp_roundtrip(base_url: str, timeout_s: float) -> dict[str, Any]:
    """Run ``SidecarLiveRoundTripTests`` against the live Sidecar via ``dotnet test``."""
    environment = os.environ.copy()
    environment[C_SHARP_TEST_ENV] = base_url
    command = [
        "dotnet",
        "test",
        str(WEB_SOLUTION),
        "--configuration",
        "Release",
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
            "attempted": True,
            "passed": False,
            "exit_code": None,
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "output_tail": f"dotnet test timed out after {timeout_s:.0f}s: {exc}",
        }

    output = (completed.stdout or "") + (completed.stderr or "")
    lines = [line for line in output.strip().splitlines() if line.strip()]
    return {
        "attempted": True,
        "passed": completed.returncode == 0,
        "exit_code": completed.returncode,
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
        "output_tail": "\n".join(lines[-25:]),
    }


# --------------------------------------------------------------------------------------
# Report helpers
# --------------------------------------------------------------------------------------


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return value.as_posix()
    item = getattr(value, "item", None)
    if callable(item):
        return item()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serialisable")


def write_e2e_report(output_path: Path, report: Mapping[str, Any]) -> None:
    """Write the report as readable UTF-8 JSON with two-space indentation and LF."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(
        report, ensure_ascii=False, indent=2, allow_nan=False, default=_json_default
    )
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


# --------------------------------------------------------------------------------------
# Main E2E flow
# --------------------------------------------------------------------------------------


async def _run_phases(
    args: argparse.Namespace,
    *,
    client: httpx.AsyncClient,
    audio_socket: Any,
    collector: EventCollector,
    sink: RecordingPlaybackSink,
    clips: Mapping[str, Any],
    report: dict[str, Any],
) -> None:
    """Drive phases A-D (and E when requested) over the live Sidecar."""
    base_url = f"http://127.0.0.1:{args.port}"

    start_response = await _request(
        client, "POST", "/api/session/start", json=_config_payload("vi", "en", "ultraFast")
    )
    if start_response.status_code != 200:
        raise E2eSlaError(
            f"POST /api/session/start failed: {start_response.status_code} {start_response.text}"
        )
    report["session"] = {"start": start_response.json()}
    await asyncio.sleep(0.5)

    # Warm-up: one discarded turn removes CUDA/ONNX cold JIT from the statistics.
    warmup = await _run_turn(
        client,
        audio_socket,
        collector,
        sink,
        clips["en_01"],
        "en",
        "vi",
        "ultraFast",
        timeout_s=args.turn_timeout,
    )
    report["warmup"] = {
        "direction": warmup["direction"],
        "total_ttfa_ms": warmup["total_ttfa_ms"],
        "audio_valid": warmup["audio_valid"],
    }

    # Phase A: 12 ultraFast turns covering all six VI<->EN<->ZH directions.
    ultra_turns: list[dict[str, Any]] = []
    for source, target, clip_ids in ULTRA_FAST_PLAN:
        for clip_id in clip_ids:
            row = await _run_turn(
                client,
                audio_socket,
                collector,
                sink,
                clips[clip_id],
                source,
                target,
                "ultraFast",
                timeout_s=args.turn_timeout,
            )
            ultra_turns.append(row)
            _LOGGER.info(
                "ultraFast %s %s: %.1f ms (audio valid=%s)",
                row["direction"],
                row["clip"],
                row["total_ttfa_ms"],
                row["audio_valid"],
            )
    ultra_stats = compute_percentiles([row["total_ttfa_ms"] for row in ultra_turns])
    valid_count = sum(1 for row in ultra_turns if row["audio_valid"])
    report["ultra_fast"] = {
        "turns": ultra_turns,
        "ttfa_p50_ms": ultra_stats["p50_ms"],
        "ttfa_p95_ms": ultra_stats["p95_ms"],
        "ttfa_stats": ultra_stats,
        "audio_valid_rate": round(valid_count / len(ultra_turns), 4) if ultra_turns else 0.0,
        "direction_count": len({row["direction"] for row in ultra_turns}),
    }

    # Phase B: hot PATCH to balanced on three directions.
    balanced_turns: list[dict[str, Any]] = []
    for source, target, clip_id in BALANCED_PLAN:
        row = await _run_turn(
            client,
            audio_socket,
            collector,
            sink,
            clips[clip_id],
            source,
            target,
            "balanced",
            timeout_s=args.turn_timeout,
        )
        balanced_turns.append(row)
        _LOGGER.info(
            "balanced %s %s: %.1f ms (audio valid=%s)",
            row["direction"],
            row["clip"],
            row["total_ttfa_ms"],
            row["audio_valid"],
        )
    report["balanced"] = {
        "turns": balanced_turns,
        "ttfa_stats": compute_percentiles([row["total_ttfa_ms"] for row in balanced_turns]),
        "valid": bool(balanced_turns) and all(row["audio_valid"] for row in balanced_turns),
    }

    # Phase C: three speech-free stress clips must emit zero subtitles.
    await _apply_config(client, "en", "vi", "ultraFast")
    await collector.wait_until_finals_quiet(quiet_s=0.6, timeout_s=6.0)
    stress_rows: list[dict[str, Any]] = []
    hallucinations = 0
    for clip_id in STRESS_CLIPS:
        before = collector.count_final_events()
        samples, _samplerate = load_wav_pcm16(clips[clip_id].wav_path)
        await _send_clip(audio_socket, samples)
        await asyncio.sleep(2.2)
        emitted = collector.count_final_events() - before
        hallucinations += max(emitted, 0)
        stress_rows.append(
            {
                "clip": clip_id,
                "final_events": max(emitted, 0),
                "hallucinated": emitted > 0,
            }
        )
        _LOGGER.info("stress %s: final events=%d", clip_id, emitted)
    report["stress_gate"] = {
        "clips": stress_rows,
        "clip_count": len(stress_rows),
        "hallucinations": hallucinations,
    }

    # Phase D: live glossary round-trip and all three transcript exports.
    glossary_payload = {
        "entries": [
            {
                "sourceTerm": source_term,
                "targetTerm": target_term,
                "sourceLang": "en",
                "targetLang": "vi",
                "notes": None,
            }
            for source_term, target_term in GLOSSARY_TERMS
        ]
    }
    put_response = await _request(client, "PUT", "/api/glossary", json=glossary_payload)
    get_response = await _request(client, "GET", "/api/glossary")
    glossary_ok = False
    if put_response.status_code == 200 and get_response.status_code == 200:
        applied = {
            (entry.get("sourceTerm"), entry.get("targetTerm"))
            for entry in (get_response.json().get("entries") or [])
        }
        glossary_ok = all(term in applied for term in GLOSSARY_TERMS)
    report["glossary"] = {
        "put_status": put_response.status_code,
        "get_status": get_response.status_code,
        "roundtrip_ok": glossary_ok,
        "entries": (get_response.json().get("entries") if get_response.status_code == 200 else []),
    }

    exports: dict[str, Any] = {}
    for export_format in ("txt", "md", "srt"):
        response = await _request(
            client, "GET", "/api/transcript/export", params={"format": export_format}
        )
        body = response.content
        text = ""
        with contextlib.suppress(UnicodeDecodeError):
            text = body.decode("utf-8")
        valid = (
            response.status_code == 200
            and len(body) > 0
            and text != ""
            and (export_format != "srt" or "-->" in text)
        )
        exports[export_format] = {
            "status": response.status_code,
            "bytes": len(body),
            "valid": valid,
            "filename": response.headers.get("content-disposition", ""),
        }
    report["exports"] = exports

    # Phase E: the .NET 8 cockpit clients hit this same live Sidecar.
    if args.run_csharp_roundtrip:
        report["csharp_roundtrip"] = await _run_csharp_roundtrip(base_url, args.csharp_timeout)
        _LOGGER.info(
            "C# live round-trip passed=%s (exit=%s)",
            report["csharp_roundtrip"]["passed"],
            report["csharp_roundtrip"]["exit_code"],
        )
    else:
        report["csharp_roundtrip"] = {
            "attempted": False,
            "passed": False,
            "exit_code": None,
            "duration_ms": 0.0,
            "output_tail": "not requested (pass --run-csharp-roundtrip)",
        }

    stop_response = await _request(client, "POST", "/api/session/stop")
    report["session"]["stop"] = {
        "status": stop_response.status_code,
        "state": (stop_response.json().get("state") if stop_response.status_code == 200 else None),
    }


async def _run_e2e_async(args: argparse.Namespace) -> dict[str, Any]:
    """Start the production Sidecar in-process and run every E2E phase."""
    import app as backend_app

    backend_app.register_cuda_dll_dirs()

    import uvicorn
    from app.core.config import AppSettings
    from app.main import build_production_runtime, create_app

    clips = {clip.clip_id: clip for clip in load_golden_manifest(MANIFEST_PATH)}
    required_clip_ids = (*STRESS_CLIPS, "vi_01", "en_01", "zh_01")
    missing = [clip_id for clip_id in required_clip_ids if clip_id not in clips]
    if missing:
        raise E2eSlaError(f"Golden manifest is missing required clips: {missing}")

    base_url = f"http://127.0.0.1:{args.port}"
    ws_base = f"ws://127.0.0.1:{args.port}"
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "base_url": base_url,
        "engines": _engine_versions(),
        "session": {},
        "warmup": {},
        "ultra_fast": {},
        "balanced": {},
        "stress_gate": {},
        "glossary": {},
        "exports": {},
        "csharp_roundtrip": {},
        "hardware": {},
        "cleanup": {},
        "sla_gates": {},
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
    serve_task = asyncio.create_task(server.serve(), name="p6-uvicorn")
    try:
        try:
            async with httpx.AsyncClient(
                base_url=base_url, timeout=httpx.Timeout(120.0)
            ) as client:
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
                        await _run_phases(
                            args,
                            client=client,
                            audio_socket=audio_socket,
                            collector=collector,
                            sink=sink,
                            clips=clips,
                            report=report,
                        )
                    finally:
                        pump.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await pump
        except Exception as exc:  # noqa: BLE001 - report the live failure, then tear down
            failure = f"{type(exc).__name__}: {exc}"
            _LOGGER.exception("E2E verification failed; writing the partial report")
    finally:
        if not serve_task.done():
            server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(serve_task, timeout=90.0)
        await asyncio.sleep(1.0)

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

        report["cleanup"] = {
            "zombie_llama_processes": _count_llama_processes(),
            "vram_after_mb": vram_after,
            "session_stopped": bool(report.get("session", {}).get("stop")),
        }
        report["sla_gates"] = evaluate_sla_gates(report)
        report["status"] = (
            "ok"
            if failure is None and report["sla_gates"]["all_passed"]
            else "error"
        )
        if failure is not None:
            report["error"] = failure
        write_e2e_report(Path(args.output), report)

    if failure is not None:
        raise E2eSlaError(f"E2E verification failed: {failure}")
    return report


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the real P6-T01 end-to-end SLA verification on this workstation."
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Sidecar HTTP/WS port.")
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_PATH,
        help="JSON report path (default: benchmarks/e2e_sla_report.json).",
    )
    parser.add_argument(
        "--run-csharp-roundtrip",
        action="store_true",
        help="Run the live .NET 8 SidecarLiveRoundTripTests against the Sidecar.",
    )
    parser.add_argument("--health-timeout", type=float, default=300.0)
    parser.add_argument("--turn-timeout", type=float, default=30.0)
    parser.add_argument("--csharp-timeout", type=float, default=420.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    try:
        report = asyncio.run(_run_e2e_async(args))
    except Exception as exc:  # noqa: BLE001 - the CLI turns any failure into exit code 1
        print(f"E2E verification failed: {exc}", file=sys.stderr)
        return 1

    ultra = report["ultra_fast"]
    hardware = report["hardware"]
    cleanup = report["cleanup"]
    gates = report["sla_gates"]
    print(
        "E2E SLA: "
        f"ultraFast p50={ultra['ttfa_p50_ms']} ms / p95={ultra['ttfa_p95_ms']} ms | "
        f"directions={ultra['direction_count']}/6 | "
        f"audio_valid_rate={ultra['audio_valid_rate']} | "
        f"balanced_valid={report['balanced']['valid']} | "
        f"hallucinations={report['stress_gate']['hallucinations']} | "
        f"peak_vram={hardware['peak_vram_mb']} MB | "
        f"csharp={report['csharp_roundtrip'].get('passed')} | "
        f"zombies={cleanup['zombie_llama_processes']} | "
        f"all_passed={gates['all_passed']}"
    )
    return 0 if gates["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
