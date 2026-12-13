"""Tests for the ``P7-T01`` continuous-speech realtime benchmark and report.

The live benchmark itself needs the RTX 3050, the real ASR/MT/TTS engines and a
FastAPI Sidecar, so these tests pin the deterministic pieces that decide whether
its evidence is trustworthy:

* the concatenated non-stop streams (breath pauses, frame packing),
* the wall-clock playback simulator (real drain, ``1.35x`` catch-up, ``3.5 s``
  cap, per-utterance perceived lag),
* the percentile math and the ``ADR-005`` gate evaluator,
* the committed ``benchmarks/continuous_realtime_report.json`` proof.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_continuous_realtime.py -v
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.verify_continuous_realtime import (  # noqa: E402
    AUDIO_FRAME_BYTES,
    AUDIO_FRAME_SAMPLES,
    BREATH_PAUSE_PATTERN_MS,
    EN_STREAM_CLIPS,
    MIN_UTTERANCES,
    PERCEIVED_LAG_P50_LIMIT_MS,
    PERCEIVED_LAG_P95_LIMIT_MS,
    PLAYBACK_QUEUE_CAP_S,
    PROCESSING_TTFA_P50_LIMIT_MS,
    PROCESSING_TTFA_P95_LIMIT_MS,
    VI_STREAM_CLIPS,
    VRAM_BUDGET_MB,
    ClauseMeta,
    SimulatedRealtimePlaybackSink,
    build_continuous_stream,
    compute_percentiles,
    evaluate_continuous_gates,
    silent_pcm16_frames,
    slice_pcm16_frames,
    summarize_utterances,
)

REPORT_PATH = REPO_ROOT / "benchmarks" / "continuous_realtime_report.json"
RATE = 16_000


class FakeClock:
    """Deterministic perf_counter stand-in for the simulated speaker clock."""

    def __init__(self, now: float = 1_000.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def _clip(seconds: float, value: int = 1200) -> np.ndarray:
    return np.full(round(seconds * RATE), value, dtype=np.int16)


# --------------------------------------------------------------- stream building


def test_build_continuous_stream_inserts_deterministic_breath_pauses() -> None:
    a, b, c = _clip(1.0), _clip(0.5, 900), _clip(0.25, 300)
    stream = build_continuous_stream([(a, RATE), (b, RATE), (c, RATE)], (150, 250))

    pause_a = round(150 * RATE / 1000)
    pause_b = round(250 * RATE / 1000)
    expected = a.size + b.size + c.size + pause_a + pause_b
    assert stream.dtype == np.int16
    assert stream.size == expected

    offset = a.size
    assert np.all(stream[offset : offset + pause_a] == 0)
    offset += pause_a
    assert np.array_equal(stream[offset : offset + b.size], b)
    offset += b.size
    assert np.all(stream[offset : offset + pause_b] == 0)

    # Same input -> byte-identical stream (deterministic benchmark evidence).
    again = build_continuous_stream([(a, RATE), (b, RATE), (c, RATE)], (150, 250))
    assert np.array_equal(stream, again)


def test_build_continuous_stream_validates_its_inputs() -> None:
    good = (_clip(0.2), RATE)
    with pytest.raises(ValueError, match="at least one"):
        build_continuous_stream([])
    with pytest.raises(ValueError, match="at least one pause"):
        build_continuous_stream([good], ())
    with pytest.raises(ValueError, match="int16"):
        build_continuous_stream([(np.zeros(100, dtype=np.float32), RATE)])
    with pytest.raises(ValueError, match="Hz"):
        build_continuous_stream([good], sample_rate_hz=8_000)
    with pytest.raises(ValueError, match="mono"):
        build_continuous_stream([(np.zeros((10, 2), dtype=np.int16), RATE)])
    with pytest.raises(ValueError, match="non-negative"):
        build_continuous_stream([good, good], (-1,))


def test_slice_pcm16_frames_matches_the_browser_frame_contract() -> None:
    samples = np.arange(1_000, dtype=np.int16)
    frames = slice_pcm16_frames(samples)

    assert len(frames) == math.ceil(samples.size / AUDIO_FRAME_SAMPLES)
    assert all(len(frame) == AUDIO_FRAME_BYTES for frame in frames)
    rebuilt = np.frombuffer(b"".join(frames), dtype=np.int16)
    assert np.array_equal(rebuilt[: samples.size], samples)
    assert np.all(rebuilt[samples.size :] == 0)

    assert slice_pcm16_frames(np.zeros(0, dtype=np.int16)) == []
    with pytest.raises(ValueError, match="frame_bytes"):
        slice_pcm16_frames(samples, frame_bytes=1023)
    with pytest.raises(ValueError, match="int16"):
        slice_pcm16_frames(np.zeros(10, dtype=np.float32))


def test_silent_frames_are_digital_zero() -> None:
    frames = silent_pcm16_frames(4)
    assert len(frames) == 4
    assert all(frame == b"\x00" * AUDIO_FRAME_BYTES for frame in frames)
    assert silent_pcm16_frames(0) == []
    with pytest.raises(ValueError, match="count"):
        silent_pcm16_frames(-1)


# ------------------------------------------------------------- latency math


def test_compute_percentiles_uses_type7_interpolation() -> None:
    stats = compute_percentiles([10.0, 20.0, 30.0, 40.0])
    assert stats["count"] == 4
    assert stats["min_ms"] == 10.0
    assert stats["p50_ms"] == 25.0
    assert stats["p95_ms"] == 38.5
    assert stats["max_ms"] == 40.0
    assert compute_percentiles([5.0])["p95_ms"] == 5.0
    with pytest.raises(ValueError, match="at least one"):
        compute_percentiles([])
    with pytest.raises(ValueError, match="finite"):
        compute_percentiles([float("nan")])


def test_summarize_utterances_counts_only_first_clauses() -> None:
    rows = [
        {
            "is_first": True,
            "source_lang": "en",
            "processing_ttfa_ms": 600.0,
            "playback_wait_ms": 200.0,
            "perceived_audio_lag_ms": 800.0,
        },
        {
            "is_first": True,
            "source_lang": "vi",
            "processing_ttfa_ms": 700.0,
            "playback_wait_ms": 300.0,
            "perceived_audio_lag_ms": 1000.0,
        },
        {
            "is_first": False,
            "source_lang": "vi",
            "processing_ttfa_ms": 5000.0,
            "playback_wait_ms": 0.0,
            "perceived_audio_lag_ms": 5000.0,
        },
    ]
    summary = summarize_utterances(rows)
    assert summary["utterances_completed"] == 2
    assert summary["source_languages"] == ["en", "vi"]
    assert summary["processing_ttfa"]["p50_ms"] == 650.0
    assert summary["perceived_audio_lag"]["p95_ms"] == 990.0


# ---------------------------------------------------------- playback simulator


def test_simulated_sink_drains_on_the_wall_clock_and_enforces_the_cap() -> None:
    clock = FakeClock()
    sink = SimulatedRealtimePlaybackSink(clock=clock, max_queue_seconds=PLAYBACK_QUEUE_CAP_S)
    sink.start()

    for _ in range(4):
        sink.enqueue(np.zeros(RATE, dtype=np.float32), sample_rate_hz=RATE)

    assert sink.queued_seconds() == pytest.approx(PLAYBACK_QUEUE_CAP_S)
    assert sink.peak_queue_seconds <= PLAYBACK_QUEUE_CAP_S
    assert sink.shed_events >= 1
    assert sink.chunk_count == 4

    clock.advance(1.0)
    drained = sink.queued_seconds()
    assert drained == pytest.approx(2.5, abs=0.01)  # 1.0 s of audio leaves the speaker

    clock.advance(10.0)
    assert sink.queued_seconds() == 0.0


def test_simulated_sink_recommends_135x_catch_up_then_relaxes() -> None:
    clock = FakeClock()
    sink = SimulatedRealtimePlaybackSink(clock=clock)
    sink.start()

    sink.enqueue(np.zeros(3 * RATE, dtype=np.float32), sample_rate_hz=RATE)
    for _ in range(8):
        speed = sink.recommended_tts_speed()
    assert 1.30 <= speed <= 1.35
    assert sink.queued_seconds() == pytest.approx(3.0)

    clock.advance(5.0)
    relaxed = 0.0
    for _ in range(10):
        relaxed = sink.recommended_tts_speed()
    assert 1.0 <= relaxed < 1.05
    with pytest.raises(ValueError, match="max_queue_seconds"):
        sink.set_max_queue_seconds(0.4)


def test_simulated_sink_records_processing_playback_and_perceived_lag() -> None:
    clock = FakeClock()
    sink = SimulatedRealtimePlaybackSink(clock=clock)
    sink.start()

    # One second of stale audio from a previous utterance is still queued.
    sink.enqueue(np.zeros(RATE, dtype=np.float32), sample_rate_hz=RATE)

    commit = clock.now - 0.5
    sink.register_clause(ClauseMeta("utt-1", "en", True, commit), clock.now)
    sink.enqueue(np.zeros(RATE // 2, dtype=np.float32), sample_rate_hz=RATE)

    row = sink.lags[-1]
    assert row["utterance_id"] == "utt-1"
    assert row["source_lang"] == "en"
    assert row["processing_ttfa_ms"] == pytest.approx(500.0, abs=1.0)
    assert row["playback_wait_ms"] == pytest.approx(1000.0, abs=1.0)
    assert row["perceived_audio_lag_ms"] == pytest.approx(1500.0, abs=2.0)

    sink.reset_measurements()
    assert sink.lags == []
    assert sink.chunk_count == 0


# ------------------------------------------------------------- gate evaluation


def _passing_report() -> dict[str, Any]:
    return {
        "utterances": [
            {
                "is_first": True,
                "processing_ttfa_ms": 620.0,
                "playback_wait_ms": 250.0,
                "perceived_audio_lag_ms": 870.0,
            }
            for _ in range(MIN_UTTERANCES)
        ],
        "aggregates": {
            "utterances_completed": MIN_UTTERANCES,
            "processing_ttfa": {"p50_ms": 620.0, "p95_ms": 900.0},
            "perceived_audio_lag": {"p50_ms": 870.0, "p95_ms": 1450.0},
        },
        "playback": {"max_queue_seconds": 3.2},
        "hardware": {"peak_vram_mb": 2800.0},
        "stress": {"hallucinations": 0},
        "cleanup": {"zombie_llama_processes": 0},
    }


def test_evaluate_continuous_gates_passes_a_clean_report() -> None:
    result = evaluate_continuous_gates(_passing_report())
    assert result["all_passed"] is True
    assert result["failures"] == []
    thresholds = {
        "processing_ttfa_p50_ms": PROCESSING_TTFA_P50_LIMIT_MS,
        "processing_ttfa_p95_ms": PROCESSING_TTFA_P95_LIMIT_MS,
        "perceived_audio_lag_p50_ms": PERCEIVED_LAG_P50_LIMIT_MS,
        "perceived_audio_lag_p95_ms": PERCEIVED_LAG_P95_LIMIT_MS,
        "max_playback_queue_s": PLAYBACK_QUEUE_CAP_S,
        "peak_vram_mb": VRAM_BUDGET_MB,
    }
    assert (thresholds["processing_ttfa_p50_ms"], thresholds["processing_ttfa_p95_ms"]) == (
        850.0,
        1200.0,
    )
    assert (thresholds["perceived_audio_lag_p50_ms"], thresholds["perceived_audio_lag_p95_ms"]) == (
        1500.0,
        2000.0,
    )
    assert thresholds["max_playback_queue_s"] == 3.5
    assert thresholds["peak_vram_mb"] == 4800.0


def test_evaluate_continuous_gates_names_every_violation() -> None:
    report = _passing_report()
    report["hardware"]["peak_vram_mb"] = 5_100.0
    report["aggregates"]["perceived_audio_lag"]["p95_ms"] = 2_400.0
    report["cleanup"]["zombie_llama_processes"] = 1
    report["aggregates"]["utterances_completed"] = 4
    report["utterances"] = report["utterances"][:4]

    result = evaluate_continuous_gates(report)
    assert result["all_passed"] is False
    assert set(result["failures"]) == {
        "continuous_utterances",
        "perceived_audio_lag_p95_ms",
        "peak_vram_mb",
        "zombie_llama_processes",
    }


# -------------------------------------------------------- committed proof file


def test_committed_report_proves_the_continuous_sla() -> None:
    assert REPORT_PATH.exists(), (
        "benchmarks/continuous_realtime_report.json is missing; run "
        "D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\verify_continuous_realtime.py"
    )
    report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    gates = report["continuous_gates"]
    assert gates["all_passed"] is True, gates["failures"]
    assert report["status"] == "ok"

    aggregates = report["aggregates"]
    assert aggregates["utterances_completed"] >= MIN_UTTERANCES
    assert aggregates["voiced_utterances"] == aggregates["utterances_completed"]
    assert aggregates["detected_utterances"] >= aggregates["voiced_utterances"]
    assert aggregates["processing_ttfa"]["p50_ms"] < PROCESSING_TTFA_P50_LIMIT_MS
    assert aggregates["processing_ttfa"]["p95_ms"] < PROCESSING_TTFA_P95_LIMIT_MS
    assert aggregates["perceived_audio_lag"]["p50_ms"] <= PERCEIVED_LAG_P50_LIMIT_MS
    assert aggregates["perceived_audio_lag"]["p95_ms"] <= PERCEIVED_LAG_P95_LIMIT_MS
    assert report["playback"]["max_queue_seconds"] <= PLAYBACK_QUEUE_CAP_S
    assert report["hardware"]["peak_vram_mb"] <= VRAM_BUDGET_MB
    assert report["stress"]["hallucinations"] == 0
    assert report["cleanup"]["zombie_llama_processes"] == 0


def test_committed_report_covers_both_nonstop_languages() -> None:
    report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    streams = report["streams"]
    assert streams["en"]["clips"] == list(EN_STREAM_CLIPS)
    assert streams["vi"]["clips"] == list(VI_STREAM_CLIPS)
    assert streams["en"]["seconds"] >= 24.0
    assert streams["vi"]["seconds"] >= 18.0
    assert streams["breath_pause_pattern_ms"] == list(BREATH_PAUSE_PATTERN_MS)

    first_clauses = [row for row in report["utterances"] if row.get("is_first") is True]
    assert {row["source_lang"] for row in first_clauses} == {"en", "vi"}
    assert len({row["utterance_id"] for row in first_clauses}) == len(first_clauses)
