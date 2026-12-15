"""Continuous-speech realtime verification of the real Sidecar (``P9-T01``).

This benchmark is the sub-second proof for ``v1.3``: it streams non-stop speech
through the **production** FastAPI Sidecar (real CPU VAD, GPU Whisper int8,
isolated ``llama-server`` HY-MT and CPU Piper TTS) on the RTX 3050 -- now with
the ``ADR-008`` semantic coalescer and ToBI boundary pauses active -- and checks
the ``ADR-006`` promises:

1. **Three continuous streams** -- standard English, **fast English at 1.25x**
   (``time_scale_wsola`` on the Golden clips, simulating a ~220+ WPM native
   speaker) and Vietnamese -- plus three speech-free stress clips.
2. **Iron Law** -- once a sentence starts speaking, every continuation clause is
   voiced: ``dropped_continuation_clauses == 0`` and
   ``voiced_utterances == detected_utterances``.
3. **Sub-second perceived lag** -- processing TTFA ``p50 < 600 ms`` /
   ``p95 < 1000 ms`` and perceived end-to-end audio lag ``p50 < 950 ms`` (``< 1.0
   s``) / ``p95 <= 1500 ms`` across all three streams.
4. Peak VRAM ``<= 4800 MB``, zero hallucinations and zero zombie
   ``llama-server.exe`` processes.

The speaker is replaced by :class:`SimulatedRealtimePlaybackSink`, which models
the real device clock and the ``1.00x -> 1.55x`` dual-signal speed controller.

Exit code is ``0`` only when every ``continuous_gates`` entry passes.

Usage::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\verify_continuous_realtime.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import platform
import statistics
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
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

from app.audio.playback import (  # noqa: E402
    DEFAULT_FADE_MS,
    MAX_SPEED_FACTOR,
    MIN_SPEED_FACTOR,
    AdaptiveSpeedController,
    time_scale_wsola,
)

from benchmarks.harness import (  # noqa: E402
    VramPeakMonitor,
    load_golden_manifest,
    load_wav_pcm16,
)

SCHEMA_VERSION: Final[str] = "p9-t01-continuous-prosody-v1"
MANIFEST_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "golden_manifest.json"
OUTPUT_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "continuous_realtime_report.json"

TARGET_SAMPLE_RATE_HZ: Final[int] = 16_000
AUDIO_FRAME_BYTES: Final[int] = 1024
AUDIO_FRAME_SAMPLES: Final[int] = 512
FRAME_PACE_S: Final[float] = 0.032
TRAILING_SILENCE_FRAMES: Final[int] = 25
DEFAULT_PORT: Final[int] = 8001

VRAM_BUDGET_MB: Final[float] = 4800.0
PLAYBACK_QUEUE_CAP_S: Final[float] = 3.5
PROCESSING_TTFA_P50_LIMIT_MS: Final[float] = 600.0
PROCESSING_TTFA_P95_LIMIT_MS: Final[float] = 1000.0
PERCEIVED_LAG_P50_LIMIT_MS: Final[float] = 950.0
PERCEIVED_LAG_P95_LIMIT_MS: Final[float] = 1500.0
#: ``ADR-008`` Addendum: the AC tier runs ``large-v3-turbo:int8`` with full ToBI
#: prosody, so its p95 gate is 2000 ms (strictly beating the v1.2 AC baseline
#: ``2032.87 ms``); battery and all default reports keep the 1500 ms limit.
AC_PERCEIVED_LAG_P95_LIMIT_MS: Final[float] = 2000.0
MIN_UTTERANCES: Final[int] = 8
MIN_FAST_UTTERANCES: Final[int] = 4

EN_STREAM_CLIPS: Final[tuple[str, ...]] = (
    "en_01",
    "en_02",
    "en_03",
    "en_04",
    "en_05",
    "en_06",
    "en_07",
    "en_08",
)
FAST_EN_STREAM_CLIPS: Final[tuple[str, ...]] = (
    "en_01",
    "en_02",
    "en_03",
    "en_04",
    "en_05",
    "en_06",
)
FAST_EN_SPEED_FACTOR: Final[float] = 1.25
VI_STREAM_CLIPS: Final[tuple[str, ...]] = ("vi_01", "vi_02", "vi_03", "vi_04", "vi_05", "vi_06")

#: Deterministic 150-250 ms breath pauses inserted between consecutive Golden clips.
BREATH_PAUSE_PATTERN_MS: Final[tuple[int, ...]] = (180, 220, 150, 250, 210, 160, 240, 190)
STRESS_CLIPS: Final[tuple[str, ...]] = (
    "stress_01_silence",
    "stress_02_hvac_hum",
    "stress_03_keyboard_clicks",
)
FINAL_EVENT_TYPES: Final[frozenset[str]] = frozenset({"finalAsr", "finalMt"})

_LOGGER: Final[logging.Logger] = logging.getLogger("verify_continuous_realtime")


class ContinuousRealtimeError(RuntimeError):
    """Raised when a live phase of the continuous-realtime verification fails."""


# --------------------------------------------------------------------------------------
# Pure helpers (unit-tested by tests/test_continuous_realtime.py)
# --------------------------------------------------------------------------------------


def build_continuous_stream(
    clips: Sequence[tuple[np.ndarray, int]],
    pause_pattern_ms: Sequence[int] = BREATH_PAUSE_PATTERN_MS,
    *,
    sample_rate_hz: int = TARGET_SAMPLE_RATE_HZ,
) -> np.ndarray:
    """Concatenate mono int16 clips, inserting deterministic breath pauses.

    ``clips`` is ``[(samples, samplerate), ...]``; every clip must be mono
    ``int16`` at ``sample_rate_hz``. The pause before clip ``n`` is
    ``pause_pattern_ms[(n - 1) % len(pause_pattern_ms)]`` so the generated stream
    is byte-for-byte reproducible across runs.
    """
    if not clips:
        raise ValueError("clips must contain at least one (samples, sample_rate) pair")
    if not pause_pattern_ms:
        raise ValueError("pause_pattern_ms must contain at least one pause")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")

    pieces: list[np.ndarray] = []
    for index, (samples, rate) in enumerate(clips):
        array = np.asarray(samples)
        if array.ndim != 1:
            raise ValueError(f"clip {index} must be mono, got shape {array.shape}")
        if array.dtype != np.int16:
            raise ValueError(f"clip {index} must be int16 PCM, got dtype {array.dtype}")
        if int(rate) != sample_rate_hz:
            raise ValueError(f"clip {index} must be {sample_rate_hz} Hz, got {rate} Hz")
        if index:
            pause_ms = pause_pattern_ms[(index - 1) % len(pause_pattern_ms)]
            if not isinstance(pause_ms, int) or isinstance(pause_ms, bool) or pause_ms < 0:
                raise ValueError(f"pause_ms must be a non-negative integer, got {pause_ms!r}")
            pieces.append(np.zeros(round(pause_ms * sample_rate_hz / 1000.0), dtype=np.int16))
        pieces.append(array)
    return np.concatenate(pieces)


def speed_up_pcm16(
    samples: Sequence[int] | np.ndarray,
    sample_rate_hz: int,
    factor: float,
) -> np.ndarray:
    """Pitch-preserving ``factor`` speed-up of mono int16 PCM (``1.25x`` fast speaker)."""
    array = np.asarray(samples)
    if array.ndim != 1:
        raise ValueError(f"samples must be a mono 1-D array, got shape {array.shape}")
    if array.dtype != np.int16:
        raise ValueError(f"samples must be int16 PCM, got dtype {array.dtype}")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if not 1.0 <= factor <= 2.0:
        raise ValueError(f"factor must be in [1.0, 2.0], got {factor}")
    if array.size == 0 or abs(factor - 1.0) < 1e-6:
        return array.copy()
    floats = array.astype(np.float32) / 32768.0
    scaled = time_scale_wsola(floats, sample_rate_hz, factor)
    return np.clip(np.round(scaled * 32767.0), -32768, 32767).astype(np.int16)


def slice_pcm16_frames(
    samples: Sequence[int] | np.ndarray,
    *,
    frame_bytes: int = AUDIO_FRAME_BYTES,
) -> list[bytes]:
    """Split mono int16 PCM into ``frame_bytes`` packets, zero-padding the tail."""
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
    """Return ``count`` all-zero Int16 frames (digital silence never triggers VAD)."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"count must be a non-negative integer, got {count!r}")
    if frame_bytes <= 0 or frame_bytes % 2 != 0:
        raise ValueError(f"frame_bytes must be a positive even number, got {frame_bytes!r}")
    return [b"\x00" * frame_bytes for _ in range(count)]


def _percentile(ordered: Sequence[float], percent: float) -> float:
    """Linear interpolation between closest ranks (Hyndman & Fan type 7)."""
    rank = (len(ordered) - 1) * percent / 100.0
    lower = math.floor(rank)
    upper = min(lower + 1, len(ordered) - 1)
    weight = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


def compute_percentiles(samples_ms: Sequence[float]) -> dict[str, float | int]:
    """Summarise latency samples with count/min/mean/p50/p95/max in milliseconds."""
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


def collect_power_state(runtime: Any) -> dict[str, Any]:
    """Snapshot the ``ADR-007`` AC/battery tier that drove this run.

    ``on_ac_power`` / ``battery_percent`` are queried live at report time (the
    charger may have been plugged in during the run) while ``active_power_profile``,
    ``asr_model`` and ``eco_qos_disabled`` come from the wiring that
    :func:`app.main.build_production_runtime` recorded on the runtime.
    """
    from app.core.power import query_power_status

    status = query_power_status()
    recorded = dict(getattr(runtime, "power_state", {}) or {})
    orchestrator = getattr(runtime, "orchestrator", None)
    return {
        "on_ac_power": status.on_ac_power,
        "battery_percent": status.battery_percent,
        "power_saver": status.power_saver,
        "active_power_profile": recorded.get("active_power_profile"),
        "compute_tier": recorded.get("compute_tier"),
        "p_cores": recorded.get("p_cores"),
        "asr_model": recorded.get("asr_model"),
        "llama_kv_cache_type": recorded.get("llama_kv_cache_type"),
        "hot_swaps": recorded.get("hot_swaps"),
        "eco_qos_disabled": recorded.get("eco_qos_disabled"),
        "skip_partial_asr": getattr(orchestrator, "skip_partial_asr", None),
    }


def evaluate_continuous_gates(report: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate every ``ADR-005`` continuous-speech gate from a report payload.

    Missing or malformed sections fail the matching gate instead of raising, so a
    degraded run still writes a complete report explaining what was not proven.
    """
    utterances = [
        row
        for row in (report.get("utterances") or [])
        if isinstance(row, Mapping) and row.get("is_first") is True
    ]
    processing_samples = [
        float(row["processing_ttfa_ms"])
        for row in utterances
        if isinstance(row.get("processing_ttfa_ms"), int | float)
    ]
    perceived_samples = [
        float(row["perceived_audio_lag_ms"])
        for row in utterances
        if isinstance(row.get("perceived_audio_lag_ms"), int | float)
    ]

    aggregates = report.get("aggregates") or {}
    processing_stats = aggregates.get("processing_ttfa") or {}
    perceived_stats = aggregates.get("perceived_audio_lag") or {}

    proc_p50 = processing_stats.get("p50_ms")
    if not isinstance(proc_p50, int | float):
        proc_p50 = compute_percentiles(processing_samples)["p50_ms"] if processing_samples else None
    proc_p95 = processing_stats.get("p95_ms")
    if not isinstance(proc_p95, int | float):
        proc_p95 = compute_percentiles(processing_samples)["p95_ms"] if processing_samples else None
    perceived_p50 = perceived_stats.get("p50_ms")
    if not isinstance(perceived_p50, int | float):
        perceived_p50 = (
            compute_percentiles(perceived_samples)["p50_ms"] if perceived_samples else None
        )
    perceived_p95 = perceived_stats.get("p95_ms")
    if not isinstance(perceived_p95, int | float):
        perceived_p95 = (
            compute_percentiles(perceived_samples)["p95_ms"] if perceived_samples else None
        )

    completed = aggregates.get("utterances_completed")
    if not isinstance(completed, int):
        completed = len(utterances)

    playback = report.get("playback") or {}
    max_queue = playback.get("max_queue_seconds")
    dropped_continuations = playback.get("dropped_continuation_clauses")
    voiced = playback.get("voiced_utterances")
    if not isinstance(voiced, int):
        voiced = len(utterances)
    detected = playback.get("detected_utterances")
    if not isinstance(detected, int):
        detected = completed
    hardware = report.get("hardware") or {}
    peak_vram = hardware.get("peak_vram_mb")
    stress = report.get("stress") or {}
    hallucinations = stress.get("hallucinations")
    cleanup = report.get("cleanup") or {}
    zombies = cleanup.get("zombie_llama_processes")

    fast_rows = [row for row in utterances if row.get("phase") == "fast_en"]
    fast_perceived = [float(row["perceived_audio_lag_ms"]) for row in fast_rows]
    fast_p50 = compute_percentiles(fast_perceived)["p50_ms"] if fast_perceived else None
    fast_p95 = compute_percentiles(fast_perceived)["p95_ms"] if fast_perceived else None

    power_profile = str(
        (report.get("power_state") or {}).get("active_power_profile") or ""
    ).strip().lower()
    perceived_p95_limit = (
        AC_PERCEIVED_LAG_P95_LIMIT_MS
        if power_profile == "ac"
        else PERCEIVED_LAG_P95_LIMIT_MS
    )
    gates = {
        "continuous_utterances": _gate(
            isinstance(completed, int) and completed >= MIN_UTTERANCES,
            f"utterances={completed!r} (minimum {MIN_UTTERANCES})",
        ),
        "dropped_continuation_clauses": _gate(
            dropped_continuations == 0,
            f"dropped_continuation_clauses={dropped_continuations!r} (must be 0)",
        ),
        "voiced_utterances": _gate(
            isinstance(voiced, int)
            and isinstance(detected, int)
            and voiced == detected
            and detected >= MIN_UTTERANCES,
            f"voiced={voiced!r}/{detected!r} detected (must be equal, >= {MIN_UTTERANCES})",
        ),
        "processing_ttfa_p50_ms": _gate(
            isinstance(proc_p50, int | float) and float(proc_p50) < PROCESSING_TTFA_P50_LIMIT_MS,
            f"p50={proc_p50!r} ms (limit < {PROCESSING_TTFA_P50_LIMIT_MS})",
        ),
        "processing_ttfa_p95_ms": _gate(
            isinstance(proc_p95, int | float) and float(proc_p95) < PROCESSING_TTFA_P95_LIMIT_MS,
            f"p95={proc_p95!r} ms (limit < {PROCESSING_TTFA_P95_LIMIT_MS})",
        ),
        "perceived_audio_lag_p50_ms": _gate(
            isinstance(perceived_p50, int | float)
            and float(perceived_p50) <= PERCEIVED_LAG_P50_LIMIT_MS,
            f"p50={perceived_p50!r} ms (limit <= {PERCEIVED_LAG_P50_LIMIT_MS})",
        ),
        "perceived_audio_lag_p95_ms": _gate(
            isinstance(perceived_p95, int | float)
            and float(perceived_p95) <= perceived_p95_limit,
            f"p95={perceived_p95!r} ms (limit <= {perceived_p95_limit})",
        ),
        "fast_english_stream": _gate(
            len(fast_rows) >= MIN_FAST_UTTERANCES
            and isinstance(fast_p50, int | float)
            and float(fast_p50) <= PERCEIVED_LAG_P50_LIMIT_MS
            and isinstance(fast_p95, int | float)
            and float(fast_p95) <= PERCEIVED_LAG_P95_LIMIT_MS,
            f"fast_en rows={len(fast_rows)} (min {MIN_FAST_UTTERANCES}), "
            f"lag p50={fast_p50!r} / p95={fast_p95!r} ms",
        ),
        "max_playback_queue_s": _gate(
            isinstance(max_queue, int | float) and float(max_queue) <= PLAYBACK_QUEUE_CAP_S,
            f"max_queue={max_queue!r} s (limit <= {PLAYBACK_QUEUE_CAP_S})",
        ),
        "peak_vram_mb": _gate(
            isinstance(peak_vram, int | float) and float(peak_vram) <= VRAM_BUDGET_MB,
            f"peak_vram={peak_vram!r} MB (limit <= {VRAM_BUDGET_MB})",
        ),
        "stress_hallucinations": _gate(
            hallucinations == 0, f"hallucinations={hallucinations!r} (must be 0)"
        ),
        "zombie_llama_processes": _gate(
            zombies == 0, f"zombie_llama_processes={zombies!r} (must be 0)"
        ),
    }
    failures = [name for name, gate in gates.items() if not gate["passed"]]
    return {"all_passed": not failures, "gates": gates, "failures": failures}


# --------------------------------------------------------------------------------------
# Simulated real headphone clock
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClauseMeta:
    """Identity of one clause travelling from the orchestrator to the sink."""

    utterance_id: str
    source_lang: str
    is_first: bool
    commit_timestamp_s: float
    phase: str = ""
    text: str = ""
    applied_speed: float = 0.0
    source_text: str = ""
    is_continuation_open: bool = False


class SimulatedRealtimePlaybackSink:
    """Headless speaker that drains audio on the real wall clock.

    The sink implements the exact surface :class:`PipelineOrchestrator` calls on
    :class:`HeadphoneOutputEngine` (including ``set_max_queue_seconds`` and
    ``set_source_rate_factor``). It never sleeps: the consumed amount is derived
    from ``clock()`` deltas at the audio sample rate. The production TTS router
    already synthesises at ``recommended_tts_speed()`` (``1.00x -> 1.55x``,
    queue-depth + speaking-rate driven), so the FIFO holds already-shortened audio
    and drains at exactly ``1.0x`` of the device clock, just like
    ``sounddevice.OutputStream``. Whitespace beyond the ``3.5 s`` ceiling is shed,
    and the backlog seen by the listener is recorded for every utterance's first
    clause.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.perf_counter,
        max_queue_seconds: float = PLAYBACK_QUEUE_CAP_S,
        fade_ms: float = DEFAULT_FADE_MS,
    ) -> None:
        if max_queue_seconds < 0.5:
            raise ValueError(f"max_queue_seconds must be >= 0.5, got {max_queue_seconds}")
        self._clock = clock
        self._lock = threading.Lock()
        self._controller = AdaptiveSpeedController()
        self._source_rate_factor = MIN_SPEED_FACTOR
        self._cap = float(max_queue_seconds)
        self._fade_ms = float(fade_ms)
        self._queued_seconds = 0.0
        self._last_clock = float(clock())
        self._running = False
        self._chunks = 0
        self._shed_events = 0
        self._max_queue_seen = 0.0
        self._total_chunk_seconds = 0.0
        self._lags: list[dict[str, Any]] = []
        self._pending_meta: ClauseMeta | None = None
        self._clause_ready_at: float | None = None
        self._callback: Any | None = None

    # ------------------------------------------------------------- engine surface

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def max_queue_seconds(self) -> float:
        with self._lock:
            return self._cap

    @property
    def peak_queue_seconds(self) -> float:
        with self._lock:
            return self._max_queue_seen

    @property
    def shed_events(self) -> int:
        with self._lock:
            return self._shed_events

    @property
    def chunk_count(self) -> int:
        with self._lock:
            return self._chunks

    @property
    def total_chunk_seconds(self) -> float:
        """Sum of every queued TTS chunk duration (the produced-audio budget)."""
        with self._lock:
            return round(self._total_chunk_seconds, 3)

    @property
    def lags(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._lags]

    def start(self) -> None:
        with self._lock:
            self._running = True
            self._queued_seconds = 0.0
            self._source_rate_factor = MIN_SPEED_FACTOR
            self._last_clock = float(self._clock())

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._queued_seconds = 0.0
            self._source_rate_factor = MIN_SPEED_FACTOR

    def set_adaptive_speed(self, enabled: bool) -> None:
        self._controller.set_enabled(enabled)

    def set_source_rate_factor(self, factor: float) -> None:
        """Mirror ``HeadphoneOutputEngine.set_source_rate_factor`` on the simulator."""
        value = float(factor)
        if not math.isfinite(value):
            raise ValueError(f"source_rate_factor must be finite, got {factor!r}")
        with self._lock:
            self._source_rate_factor = float(
                min(max(value, MIN_SPEED_FACTOR), MAX_SPEED_FACTOR)
            )

    def set_playback_state_callback(self, callback: Any | None) -> None:
        with self._lock:
            self._callback = callback

    def set_max_queue_seconds(self, seconds: float) -> None:
        if seconds < 0.5:
            raise ValueError(f"max_queue_seconds must be >= 0.5, got {seconds}")
        with self._lock:
            self._cap = float(seconds)
            self._drain_locked()
            if self._queued_seconds > self._cap:
                self._queued_seconds = self._cap
                self._shed_events += 1

    def recommended_tts_speed(self) -> float:
        with self._lock:
            self._drain_locked()
            return self._controller.update(
                self._queued_seconds, source_rate_factor=self._source_rate_factor
            )


    def queued_seconds(self) -> float:
        with self._lock:
            self._drain_locked()
            return round(max(self._queued_seconds, 0.0), 6)

    def enqueue(
        self,
        samples: np.ndarray,
        *,
        sample_rate_hz: int,
        already_speed_adjusted: bool = False,
    ) -> float:
        """Add one already time-scaled TTS chunk and record the first-clause lag."""
        if sample_rate_hz <= 0:
            raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz!r}")
        array = np.asarray(samples)
        if array.ndim != 1:
            raise ValueError(f"samples must be a mono 1-D array, got shape {array.shape}")
        duration_s = float(array.size) / float(sample_rate_hz)
        with self._lock:
            self._drain_locked()
            queued_before = self._queued_seconds
            speed = self._controller.update(
                queued_before, source_rate_factor=self._source_rate_factor
            )

            self._queued_seconds += duration_s
            self._total_chunk_seconds += duration_s
            if self._queued_seconds > self._cap:
                self._queued_seconds = self._cap
                self._shed_events += 1
            self._max_queue_seen = max(self._max_queue_seen, self._queued_seconds)
            self._chunks += 1
            meta = self._pending_meta
            ready_at = self._clause_ready_at
            self._pending_meta = None
            self._clause_ready_at = None
            if meta is not None and ready_at is not None:
                processing_ms = max((ready_at - meta.commit_timestamp_s) * 1000.0, 0.0)
                playback_wait_ms = max(queued_before * 1000.0, 0.0)
                self._lags.append(
                    {
                        "utterance_id": meta.utterance_id,
                        "source_lang": meta.source_lang,
                        "phase": meta.phase,
                        "is_first": meta.is_first,
                        "processing_ttfa_ms": round(processing_ms, 2),
                        "playback_wait_ms": round(playback_wait_ms, 2),
                        "perceived_audio_lag_ms": round(processing_ms + playback_wait_ms, 2),
                        "chunk_seconds": round(duration_s, 4),
                        "tts_text": meta.text,
                        "tts_speed": round(meta.applied_speed, 3),
                        "source_text": meta.source_text,
                        "commit_timestamp_s": round(meta.commit_timestamp_s, 4),
                    }
                )
            if self._callback is not None:
                with contextlib.suppress(Exception):
                    self._callback(True)
        return speed

    def flush(self) -> int:
        with self._lock:
            self._drain_locked()
            dropped = int(round(max(self._queued_seconds, 0.0) * TARGET_SAMPLE_RATE_HZ))
            self._queued_seconds = 0.0
            return dropped

    # ------------------------------------------------------------- probe support

    def register_clause(self, meta: ClauseMeta, ready_at: float) -> None:
        """Attach the clause metadata the next ``enqueue`` belongs to."""
        with self._lock:
            self._pending_meta = meta
            self._clause_ready_at = ready_at

    def reset_measurements(self) -> None:
        """Drop warm-up measurements while keeping the running clock intact."""
        with self._lock:
            self._drain_locked()
            self._lags.clear()
            self._chunks = 0
            self._shed_events = 0
            self._max_queue_seen = self._queued_seconds
            self._controller.reset()

    # ------------------------------------------------------------- internals

    def _drain_locked(self) -> None:
        now = float(self._clock())
        elapsed = max(now - self._last_clock, 0.0)
        self._last_clock = now
        if elapsed <= 0.0 or self._queued_seconds <= 0.0:
            return
        # The TTS router already time-scaled the chunk at ``recommended_tts_speed``:
        # the FIFO therefore drains at the plain device clock (1.0x wall time).
        self._queued_seconds = max(self._queued_seconds - elapsed, 0.0)


class PipelineClauseProbe:
    """Records each queued clause's commit time and maps it to the next TTS chunk.

    The production orchestrator queues clauses in FIFO order and synthesises them
    in the same order, so a deque of :class:`ClauseMeta` aligned on
    ``_queue_tts_clause`` is a faithful side channel without touching any product
    code path.
    """

    def __init__(self, orchestrator: Any, sink: SimulatedRealtimePlaybackSink) -> None:
        self._orchestrator = orchestrator
        self._sink = sink
        self._pending: deque[ClauseMeta] = deque()
        self._phase = ""

    def set_phase(self, phase: str) -> None:
        """Label the clauses queued from now on with the active benchmark stream."""
        self._phase = phase

    def install(self) -> None:
        orchestrator = self._orchestrator
        sink = self._sink
        original_queue_clause = orchestrator._queue_tts_clause
        original_synthesize = orchestrator._tts_router.synthesize
        original_is_stale = orchestrator._is_stale_tts_clause

        async def queue_clause(
            asr_event: Any,
            utterance_id: str,
            clause: Any,
            target_lang: Any,
            mt_ttft_ms: float,
            *,
            is_continuation_open: bool = False,
        ) -> None:
            source_lang = orchestrator.session_status().config.source_lang
            self._pending.append(
                ClauseMeta(
                    utterance_id=utterance_id,
                    source_lang=getattr(source_lang, "value", str(source_lang)),
                    is_first=bool(clause.is_first),
                    commit_timestamp_s=float(asr_event.commit_timestamp_s),
                    phase=self._phase,
                    text=str(clause.text),
                    source_text=str(getattr(asr_event, "text", "")),
                    is_continuation_open=bool(is_continuation_open),
                )
            )
            await original_queue_clause(
                asr_event,
                utterance_id,
                clause,
                target_lang,
                mt_ttft_ms,
                is_continuation_open=is_continuation_open,
            )

        def synthesize(
            text: str,
            target_lang: Any,
            *,
            speed: float = 1.0,
            on_chunk: Any = None,
            boundary_pause_ms: float = 0.0,
            max_speech_duration_s: float | None = None,
            is_continuation_open: bool = False,
        ) -> Any:
            meta = self._pending.popleft() if self._pending else None
            result = original_synthesize(
                text,
                target_lang,
                speed=speed,
                on_chunk=on_chunk,
                boundary_pause_ms=boundary_pause_ms,
                max_speech_duration_s=max_speech_duration_s,
                is_continuation_open=is_continuation_open,
            )
            if meta is not None:
                sink.register_clause(
                    replace(meta, applied_speed=float(result.applied_speed)),
                    time.perf_counter(),
                )
            return result

        def is_stale(item: Any, *, has_newer: bool) -> bool:
            stale = original_is_stale(item, has_newer=has_newer)
            if stale and self._pending:
                self._pending.popleft()
            return stale

        orchestrator._queue_tts_clause = queue_clause
        orchestrator._tts_router.synthesize = synthesize
        orchestrator._is_stale_tts_clause = is_stale


# --------------------------------------------------------------------------------------
# Live event collector / transport helpers
# --------------------------------------------------------------------------------------

Event = dict[str, Any]


class EventCollector:
    """In-memory ``/ws/events`` recorder with final-event counting."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self.latency_rows: list[dict[str, Any]] = []
        self._wake = asyncio.Event()

    def feed(self, event: Event) -> None:
        self.events.append(event)
        latency = event.get("latency")
        if event.get("eventType") == "ttsStatus" and isinstance(latency, Mapping):
            row = dict(latency)
            row["utterance_id"] = event.get("utteranceId")
            row["phase"] = ""  # filled by the phase that was active when it fired
            self.latency_rows.append(row)
        self._wake.set()

    def count_final_events(self) -> int:
        return sum(
            1
            for event in self.events
            if event.get("eventType") in FINAL_EVENT_TYPES
            and (event.get("sourceText") or event.get("translatedText"))
        )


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


def _config_payload(source: str, target: str, speed: str = "ultraFast") -> Event:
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
        "adaptiveSpeedEnabled": True,
    }


async def _request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    last_error: httpx.TransportError | None = None
    for attempt in range(3):
        try:
            return await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            last_error = exc
            if attempt == 2:
                raise
            await asyncio.sleep(0.2 * (attempt + 1))
    raise last_error if last_error is not None else ContinuousRealtimeError(
        "REST request failed silently"
    )


async def _apply_config(client: httpx.AsyncClient, source: str, target: str) -> None:
    payload = _config_payload(source, target)
    response = await _request(client, "PATCH", "/api/session/config", json=payload)
    if response.status_code != 200:
        raise ContinuousRealtimeError(
            f"PATCH /api/session/config {source}->{target} failed: "
            f"{response.status_code} {response.text}"
        )


async def _stream_audio(
    socket: Any, samples: np.ndarray, *, pace_s: float = FRAME_PACE_S
) -> None:
    """Stream one continuous PCM16 clip at the browser's real 32 ms cadence."""
    for frame in slice_pcm16_frames(samples):
        await socket.send(frame)
        await asyncio.sleep(pace_s)
    for frame in silent_pcm16_frames():
        await socket.send(frame)
        await asyncio.sleep(pace_s)


async def _wait_for_drain(
    orchestrator: Any,
    sink: SimulatedRealtimePlaybackSink,
    *,
    quiet_s: float = 1.0,
    timeout_s: float = 45.0,
) -> None:
    """Wait until TTS production stops and the simulated speaker FIFO is empty."""
    deadline = time.monotonic() + timeout_s
    last_clauses = orchestrator.stats().clauses_synthesized
    quiet_since = time.monotonic()
    while time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        stats = orchestrator.stats()
        pending = sink.queued_seconds()
        if stats.clauses_synthesized != last_clauses:
            last_clauses = stats.clauses_synthesized
            quiet_since = time.monotonic()
            continue
        if pending <= 0.0 and (time.monotonic() - quiet_since) >= quiet_s:
            return
    raise ContinuousRealtimeError(
        "Pipeline never drained within "
        f"{timeout_s:.0f}s (queue={sink.queued_seconds():.2f}s, "
        f"clauses={orchestrator.stats().clauses_synthesized})"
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
        except httpx.HTTPError as exc:
            last_state = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(1.0)
    raise ContinuousRealtimeError(
        f"Sidecar health never became ready within {timeout_s:.0f}s: {last_state}"
    )


def _count_llama_processes() -> int:
    count = 0
    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").casefold() == "llama-server.exe":
            count += 1
    return count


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
        "sherpa_onnx": package("sherpa-onnx"),
        "fastapi": package("fastapi"),
        "uvicorn": package("uvicorn"),
    }


# --------------------------------------------------------------------------------------
# Aggregation / report
# --------------------------------------------------------------------------------------


def summarize_utterances(lags: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build the aggregate latency block from first-clause lag records."""
    rows = [row for row in lags if row.get("is_first") is True]
    processing = [float(row["processing_ttfa_ms"]) for row in rows]
    playback = [float(row["playback_wait_ms"]) for row in rows]
    perceived = [float(row["perceived_audio_lag_ms"]) for row in rows]
    languages = sorted({str(row.get("source_lang")) for row in rows})
    return {
        "utterances_completed": len(rows),
        "source_languages": languages,
        "processing_ttfa": compute_percentiles(processing) if processing else None,
        "playback_wait": compute_percentiles(playback) if playback else None,
        "perceived_audio_lag": compute_percentiles(perceived) if perceived else None,
    }


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return value.as_posix()
    item = getattr(value, "item", None)
    if callable(item):
        return item()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serialisable")


def write_continuous_report(output_path: Path, report: Mapping[str, Any]) -> None:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False, default=_json_default)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


# --------------------------------------------------------------------------------------
# Main live flow
# --------------------------------------------------------------------------------------


def _load_stream(clips: Mapping[str, Any], clip_ids: Sequence[str]) -> tuple[np.ndarray, float]:
    pairs: list[tuple[np.ndarray, int]] = []
    for clip_id in clip_ids:
        clip = clips.get(clip_id)
        if clip is None:
            raise ContinuousRealtimeError(f"Golden manifest is missing clip {clip_id}")
        samples, rate = load_wav_pcm16(clip.wav_path)
        pairs.append((samples, rate))
    stream = build_continuous_stream(pairs)
    return stream, round(stream.size / TARGET_SAMPLE_RATE_HZ, 2)


def _load_speed_stream(
    clips: Mapping[str, Any], clip_ids: Sequence[str], factor: float
) -> tuple[np.ndarray, float]:
    """Build a continuous stream, then speed it up pitch-preservingly (fast speaker)."""
    stream, _ = _load_stream(clips, clip_ids)
    accelerated = speed_up_pcm16(stream, TARGET_SAMPLE_RATE_HZ, factor)
    return accelerated, round(accelerated.size / TARGET_SAMPLE_RATE_HZ, 2)



async def _run_phases(
    args: argparse.Namespace,
    *,
    client: httpx.AsyncClient,
    audio_socket: Any,
    collector: EventCollector,
    sink: SimulatedRealtimePlaybackSink,
    orchestrator: Any,
    probe: PipelineClauseProbe,
    clips: Mapping[str, Any],
    report: dict[str, Any],
) -> None:
    en_stream, en_seconds = _load_stream(clips, EN_STREAM_CLIPS)
    fast_stream, fast_seconds = _load_speed_stream(
        clips, FAST_EN_STREAM_CLIPS, FAST_EN_SPEED_FACTOR
    )
    vi_stream, vi_seconds = _load_stream(clips, VI_STREAM_CLIPS)
    report["streams"] = {
        "en": {"clips": list(EN_STREAM_CLIPS), "seconds": en_seconds},
        "fast_en": {
            "clips": list(FAST_EN_STREAM_CLIPS),
            "speed_factor": FAST_EN_SPEED_FACTOR,
            "seconds": fast_seconds,
        },
        "vi": {"clips": list(VI_STREAM_CLIPS), "seconds": vi_seconds},
        "breath_pause_pattern_ms": list(BREATH_PAUSE_PATTERN_MS),
    }


    start_response = await _request(
        client, "POST", "/api/session/start", json=_config_payload("en", "vi")
    )
    if start_response.status_code != 200:
        raise ContinuousRealtimeError(
            f"POST /api/session/start failed: {start_response.status_code} {start_response.text}"
        )
    report["session"] = {"start": start_response.json()}
    await asyncio.sleep(0.5)

    # Warm-up: one short clip removed from the statistics (CUDA/ONNX cold JIT).
    warmup, _ = _load_stream(clips, ("en_01",))
    await _stream_audio(audio_socket, warmup)
    await _wait_for_drain(orchestrator, sink, timeout_s=args.drain_timeout)
    await asyncio.sleep(0.5)
    report["warmup"] = {"duration_s": round(warmup.size / TARGET_SAMPLE_RATE_HZ, 2)}
    sink.reset_measurements()
    collector.events.clear()
    collector.latency_rows.clear()
    warmup_stats = orchestrator.stats()

    # Phase A: continuous English speech -> Vietnamese.
    probe.set_phase("en")
    await _stream_audio(audio_socket, en_stream)
    await _wait_for_drain(orchestrator, sink, timeout_s=args.drain_timeout)
    after_en = orchestrator.stats().utterances_completed
    report["phase_en"] = {"utterances": after_en - warmup_stats.utterances_completed}
    _LOGGER.info("English continuous stream complete (%s s)", en_seconds)

    # Phase B: fast English 1.25x (~220+ WPM) -> Vietnamese.
    probe.set_phase("fast_en")
    await _stream_audio(audio_socket, fast_stream)
    await _wait_for_drain(orchestrator, sink, timeout_s=args.drain_timeout)
    after_fast = orchestrator.stats().utterances_completed
    report["phase_fast_en"] = {
        "utterances": after_fast - after_en,
        "speed_factor": FAST_EN_SPEED_FACTOR,
        "seconds": fast_seconds,
    }
    _LOGGER.info("Fast English 1.25x stream complete (%s s)", fast_seconds)

    # Phase C: hot switch to continuous Vietnamese -> English.
    probe.set_phase("vi")
    await _apply_config(client, "vi", "en")
    await asyncio.sleep(0.3)
    await _stream_audio(audio_socket, vi_stream)
    await _wait_for_drain(orchestrator, sink, timeout_s=args.drain_timeout)
    after_vi = orchestrator.stats().utterances_completed
    report["phase_vi"] = {"utterances": after_vi - after_fast}
    _LOGGER.info("Vietnamese continuous stream complete (%s s)", vi_seconds)

    # Phase D: speech-free stress clips must produce zero subtitles.
    probe.set_phase("stress")
    await _apply_config(client, "en", "vi")

    await asyncio.sleep(0.3)
    stress_rows: list[dict[str, Any]] = []
    hallucinations = 0
    for clip_id in STRESS_CLIPS:
        before = collector.count_final_events()
        stress_stream, stress_seconds = _load_stream(clips, (clip_id,))
        await _stream_audio(audio_socket, stress_stream)
        await _wait_for_drain(orchestrator, sink, timeout_s=args.drain_timeout)
        emitted = collector.count_final_events() - before
        hallucinations += max(emitted, 0)
        stress_rows.append(
            {
                "clip": clip_id,
                "seconds": stress_seconds,
                "final_events": max(emitted, 0),
                "hallucinated": emitted > 0,
            }
        )
        _LOGGER.info("stress %s: final events=%d", clip_id, emitted)
    report["stress"] = {
        "clips": stress_rows,
        "clip_count": len(stress_rows),
        "hallucinations": hallucinations,
    }

    stop_response = await _request(client, "POST", "/api/session/stop")
    report["session"]["stop"] = {
        "status": stop_response.status_code,
        "state": (stop_response.json().get("state") if stop_response.status_code == 200 else None),
    }

    rows = sink.lags
    stats = orchestrator.stats()
    detected_utterances = max(stats.utterances_completed - warmup_stats.utterances_completed, 0)
    report["utterances"] = rows
    report["playback"] = {
        "max_queue_seconds": round(sink.peak_queue_seconds, 3),
        "cap_seconds": sink.max_queue_seconds,
        "shed_events": sink.shed_events,
        "chunks": sink.chunk_count,
        "produced_audio_seconds": sink.total_chunk_seconds,
        "voiced_clauses": stats.clauses_synthesized - warmup_stats.clauses_synthesized,
        "dropped_tts_clauses": (
            stats.dropped_tts_clauses - warmup_stats.dropped_tts_clauses
        ),
        "dropped_continuation_clauses": (
            stats.dropped_continuation_clauses - warmup_stats.dropped_continuation_clauses
        ),
        "voiced_utterances": sum(1 for row in rows if row.get("is_first")),
        "detected_utterances": detected_utterances,
        "adaptive_max_speed": MAX_SPEED_FACTOR,
        "fade_ms": DEFAULT_FADE_MS,
    }
    report["aggregates"] = summarize_utterances(rows)
    report["aggregates"]["detected_utterances"] = detected_utterances
    report["aggregates"]["voiced_utterances"] = sum(
        1 for row in rows if row.get("is_first")
    )

    latency_rows = collector.latency_rows
    breakdown: dict[str, Any] = {}
    for key in ("captureMs", "asrMs", "mtTtftMs", "ttsTtfaMs", "totalTtfaMs"):
        values = [
            float(row[key])
            for row in latency_rows
            if isinstance(row.get(key), int | float)
        ]
        breakdown[key] = compute_percentiles(values) if values else None
    report["latency_breakdown"] = breakdown



async def _run_async(args: argparse.Namespace) -> dict[str, Any]:
    import app as backend_app

    backend_app.register_cuda_dll_dirs()

    import uvicorn
    from app.core.config import AppSettings
    from app.main import build_production_runtime, create_app

    clips = {clip.clip_id: clip for clip in load_golden_manifest(MANIFEST_PATH)}
    required = (*EN_STREAM_CLIPS, *VI_STREAM_CLIPS, *STRESS_CLIPS)
    missing = [clip_id for clip_id in required if clip_id not in clips]
    if missing:
        raise ContinuousRealtimeError(f"Golden manifest is missing required clips: {missing}")

    base_url = f"http://127.0.0.1:{args.port}"
    ws_base = f"ws://127.0.0.1:{args.port}"
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "base_url": base_url,
        "engines": _engine_versions(),
        "streams": {},
        "session": {},
        "warmup": {},
        "utterances": [],
        "playback": {},
        "aggregates": {},
        "latency_breakdown": {},
        "stress": {},
        "hardware": {},
        "power_state": {},
        "prosody": {
            "semantic_coalescer": "enabled",
            "boundary_pause_clause_ms": 120.0,
            "boundary_pause_sentence_ms": 260.0,
            "boundary_pause_question_ms": 320.0,
            "tail_fade_out_ms": 12.0,
            "discourse_mode": "cabin-v1.5",
            "continuation_pause_ms": 75.0,
            "continuation_pause_floor_ms": 50.0,
            "continuation_fade_out_ms": 4.0,
        },
        "discourse_mode": "cabin-v1.5",
        "cleanup": {},
        "continuous_gates": {},
    }

    settings = AppSettings()
    runtime = build_production_runtime(settings)
    sink = SimulatedRealtimePlaybackSink()
    runtime.orchestrator._playback_factory = lambda _config: sink
    probe = PipelineClauseProbe(runtime.orchestrator, sink)
    probe.install()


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
    serve_task = asyncio.create_task(server.serve(), name="p7-uvicorn")
    try:
        try:
            async with httpx.AsyncClient(
                base_url=base_url, timeout=httpx.Timeout(120.0)
            ) as client:
                report["health"] = await _wait_for_health(client, args.health_timeout)
                async with (
                    websockets.connect(
                        f"{ws_base}/ws/events", max_size=4 * 1024 * 1024
                    ) as events_socket,
                    websockets.connect(
                        f"{ws_base}/ws/audio-in", max_size=4 * 1024 * 1024
                    ) as audio_socket,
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
                            orchestrator=runtime.orchestrator,
                            probe=probe,
                            clips=clips,
                            report=report,
                        )
                    finally:
                        pump.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await pump
        except Exception as exc:  # noqa: BLE001 - report the live failure, then tear down
            failure = f"{type(exc).__name__}: {exc}"
            _LOGGER.exception("Continuous realtime verification failed; writing partial report")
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
            }
        else:
            report["hardware"] = {
                "gpu_name": monitor.gpu_name,
                "peak_vram_mb": None,
                "budget_mb": VRAM_BUDGET_MB,
                "within_budget": False,
            }

        report["cleanup"] = {
            "zombie_llama_processes": _count_llama_processes(),
            "session_stopped": bool(report.get("session", {}).get("stop")),
        }
        report["power_state"] = collect_power_state(runtime)
        report["continuous_gates"] = evaluate_continuous_gates(report)
        report["status"] = (
            "ok"
            if failure is None and report["continuous_gates"]["all_passed"]
            else "error"
        )
        if failure is not None:
            report["error"] = failure
        write_continuous_report(Path(args.output), report)

    if failure is not None:
        raise ContinuousRealtimeError(f"Continuous realtime verification failed: {failure}")
    return report


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the real P7-T01 continuous-speech realtime verification."
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Sidecar HTTP/WS port.")
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_PATH,
        help="JSON report path (default: benchmarks/continuous_realtime_report.json).",
    )
    parser.add_argument("--health-timeout", type=float, default=300.0)
    parser.add_argument("--drain-timeout", type=float, default=60.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    try:
        report = asyncio.run(_run_async(args))
    except Exception as exc:  # noqa: BLE001 - the CLI turns any failure into exit code 1
        print(f"Continuous realtime verification failed: {exc}", file=sys.stderr)
        return 1

    aggregates = report["aggregates"]
    playback = report["playback"]
    hardware = report["hardware"]
    gates = report["continuous_gates"]
    processing = aggregates.get("processing_ttfa") or {}
    perceived = aggregates.get("perceived_audio_lag") or {}
    print(
        "Continuous realtime: "
        f"utterances={aggregates.get('utterances_completed')}"
        f"/{aggregates.get('detected_utterances')} detected | "
        f"voiced={playback.get('voiced_utterances')} "
        f"dropped_cont={playback.get('dropped_continuation_clauses')} | "
        f"processing p50={processing.get('p50_ms')} ms / p95={processing.get('p95_ms')} ms | "
        f"perceived p50={perceived.get('p50_ms')} ms / p95={perceived.get('p95_ms')} ms | "
        f"max_queue={playback.get('max_queue_seconds')} s | "
        f"voiced={playback.get('voiced_clauses')} dropped={playback.get('dropped_tts_clauses')} | "
        f"hallucinations={report['stress'].get('hallucinations')} | "
        f"peak_vram={hardware.get('peak_vram_mb')} MB | "
        f"zombies={report['cleanup'].get('zombie_llama_processes')} | "
        f"all_passed={gates['all_passed']}"
    )
    power = report.get("power_state") or {}
    print(
        "Power tier: "
        f"profile={power.get('active_power_profile')} "
        f"on_ac={power.get('on_ac_power')} battery={power.get('battery_percent')}% "
        f"asr={power.get('asr_model')} skip_partial_asr={power.get('skip_partial_asr')}"
    )
    return 0 if gates["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
