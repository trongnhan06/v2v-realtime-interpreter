"""Sharp tests for the P1-T04 CPU TTS benchmark and its real JSON result."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from benchmarks.bench_tts import analyze_float_audio, compute_rtf, summarize_clips

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_PATH = ROOT / "benchmarks" / "tts_benchmark.json"
SCRIPT_PATH = ROOT / "benchmarks" / "bench_tts.py"
OK_STATUS = "ok"


@pytest.fixture(scope="module")
def benchmark() -> dict[str, Any]:
    return json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))


def _ok_candidates(benchmark: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        candidate
        for candidate in benchmark["candidates"].values()
        if candidate["status"] == OK_STATUS
    ]


def test_analyze_float_audio_accepts_audible_sine() -> None:
    sample_rate = 24_000
    timeline = np.arange(sample_rate // 2, dtype=np.float64) / sample_rate
    samples = (0.2 * np.sin(2.0 * math.pi * 440.0 * timeline)).astype(np.float32)

    metrics = analyze_float_audio(samples, sample_rate)

    assert metrics["duration_sec"] == pytest.approx(0.5)
    assert -30.0 < float(metrics["rms_dbfs"]) < -10.0
    assert metrics["peak_amplitude"] == pytest.approx(0.2)
    assert metrics["clipped_fraction"] == 0.0
    assert metrics["is_valid"] is True


def test_analyze_float_audio_rejects_digital_silence() -> None:
    metrics = analyze_float_audio(np.zeros(24_000, dtype=np.float32), 24_000)

    assert metrics["duration_sec"] == pytest.approx(1.0)
    assert metrics["rms_dbfs"] == pytest.approx(-120.0)
    assert metrics["is_valid"] is False


def test_analyze_float_audio_rejects_clipping() -> None:
    metrics = analyze_float_audio(np.ones(24_000, dtype=np.float32), 24_000)

    assert metrics["peak_amplitude"] == pytest.approx(1.0)
    assert metrics["clipped_fraction"] == pytest.approx(1.0)
    assert metrics["is_valid"] is False


def test_analyze_float_audio_rejects_empty_and_bad_input() -> None:
    empty = analyze_float_audio(np.array([], dtype=np.float32), 24_000)
    assert empty["duration_sec"] == 0.0
    assert empty["is_valid"] is False

    with pytest.raises(ValueError):
        analyze_float_audio(np.array([np.nan], dtype=np.float32), 24_000)
    with pytest.raises(ValueError):
        analyze_float_audio(np.zeros((2, 2), dtype=np.float32), 24_000)
    with pytest.raises(ValueError):
        analyze_float_audio(np.zeros(10, dtype=np.float32), 0)


def test_compute_rtf_formula_and_guards() -> None:
    assert compute_rtf(500.0, 2.0) == pytest.approx(0.25)
    assert compute_rtf(1_000.0, 1.0) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        compute_rtf(100.0, 0.0)
    with pytest.raises(ValueError):
        compute_rtf(-1.0, 1.0)


def test_summarize_clips_aggregates_short_and_balanced() -> None:
    rows = [
        {
            "style": "short_clause",
            "ttfa_ms": 100.0,
            "total_synth_ms": 50.0,
            "rtf": 0.1,
            "is_valid": True,
            "callback_chunks": 1,
            "audio_duration_sec": 0.5,
        },
        {
            "style": "short_clause",
            "ttfa_ms": 200.0,
            "total_synth_ms": 70.0,
            "rtf": 0.2,
            "is_valid": True,
            "callback_chunks": 2,
            "audio_duration_sec": 0.5,
        },
        {
            "style": "balanced_sentence",
            "ttfa_ms": 300.0,
            "total_synth_ms": 90.0,
            "rtf": 0.3,
            "is_valid": True,
            "callback_chunks": 1,
            "audio_duration_sec": 0.5,
        },
        {
            "style": "balanced_sentence",
            "ttfa_ms": 400.0,
            "total_synth_ms": 110.0,
            "rtf": 0.4,
            "is_valid": True,
            "callback_chunks": 1,
            "audio_duration_sec": 0.5,
        },
    ]

    summary = summarize_clips(rows)

    assert summary["overall"]["clips"] == 4
    assert summary["short_clause"]["clips"] == 2
    assert summary["balanced_sentence"]["clips"] == 2
    assert summary["short_clause"]["ttfa_ms"]["p50_ms"] == pytest.approx(150.0)
    assert summary["short_clause"]["ttfa_ms"]["p95_ms"] == pytest.approx(195.0)
    assert summary["balanced_sentence"]["ttfa_ms"]["p50_ms"] == pytest.approx(350.0)
    assert summary["overall"]["mean_rtf"] == pytest.approx(0.25)
    assert summary["overall"]["audio_valid_rate"] == 1.0
    assert summary["overall"]["callback_chunks_mean"] == pytest.approx(1.25)


def test_benchmark_metadata_is_cpu_only_and_script_pinned(benchmark: dict[str, Any]) -> None:
    expected_hash = hashlib.sha256(SCRIPT_PATH.read_bytes()).hexdigest()
    assert benchmark["benchmark_script_sha256"] == expected_hash
    assert benchmark["threads"] == 4
    assert benchmark["warmup_clips"] == 2
    assert benchmark["speed_check_repeats"] >= 2
    assert benchmark["process_priority"] in {"high", "normal"}
    providers = benchmark["onnxruntime"]["providers"]
    assert "CPUExecutionProvider" in providers
    assert "CUDAExecutionProvider" not in providers
    for candidate in _ok_candidates(benchmark):
        assert candidate["config"]["provider"] == "cpu"
        assert candidate["config"]["num_threads"] == 4


def test_all_three_languages_have_an_ok_cpu_candidate(benchmark: dict[str, Any]) -> None:
    for language in ("vi", "en", "zh"):
        valid = [
            candidate
            for candidate in _ok_candidates(benchmark)
            if candidate["language"] == language
            and candidate["zero_vram_verified"] is True
            and candidate["audio_valid_rate"] == 1.0
        ]
        assert valid, f"{language} has no valid CPU candidate"


def test_vieneu_is_ok_or_cleanly_skipped(benchmark: dict[str, Any]) -> None:
    candidate = benchmark["candidates"]["vieneu_tts_vi"]
    assert candidate["status"] in {"ok", "skipped_incompatible"}
    if candidate["status"] == "skipped_incompatible":
        assert candidate.get("reason")
        assert candidate.get("probe_evidence")
    else:
        assert candidate["language"] == "vi"
        assert len(candidate["per_clip"]) == 8
        assert candidate["mean_rtf"] < 1.0
        assert candidate["probe_evidence"]


def test_ok_candidates_are_zero_vram_and_audible(benchmark: dict[str, Any]) -> None:
    for candidate in _ok_candidates(benchmark):
        resources = candidate["resources"]
        assert resources["delta_vram_mb"] <= 25.0
        assert candidate["zero_vram_verified"] is True
        assert candidate["audio_valid_rate"] == 1.0
        for row in candidate["per_clip"]:
            assert row["is_valid"] is True
            assert row["rms_dbfs"] > -35.0
            assert row["clipped_fraction"] < 0.01


def test_ok_candidates_have_mean_rtf_below_one(benchmark: dict[str, Any]) -> None:
    for candidate in _ok_candidates(benchmark):
        assert candidate["mean_rtf"] < 1.0
        assert candidate["summary"]["overall"]["mean_rtf"] < 1.0


def test_ok_candidates_have_eight_traceable_clips(benchmark: dict[str, Any]) -> None:
    for candidate in _ok_candidates(benchmark):
        rows = candidate["per_clip"]
        assert len(rows) == 8
        assert sum(row["style"] == "short_clause" for row in rows) == 4
        assert sum(row["style"] == "balanced_sentence" for row in rows) == 4
        assert all(row["language"] == candidate["language"] for row in rows)
        for row in rows:
            assert row["clip_id"].startswith(candidate["language"] + "_")
            assert row["audio_duration_sec"] > 0.3
            assert math.isfinite(row["ttfa_ms"])
            assert math.isfinite(row["total_synth_ms"])
            assert math.isfinite(row["rtf"])
            assert 0.0 < row["ttfa_ms"] <= row["total_synth_ms"] + 1e-6
            recomputed = compute_rtf(row["total_synth_ms"], row["audio_duration_sec"])
            assert row["rtf"] == pytest.approx(recomputed)


def test_candidate_summary_matches_recomputed_clip_traces(benchmark: dict[str, Any]) -> None:
    for candidate in _ok_candidates(benchmark):
        recomputed = summarize_clips(candidate["per_clip"])
        for view in ("overall", "short_clause", "balanced_sentence"):
            assert candidate["summary"][view]["clips"] == recomputed[view]["clips"]
            for percentile in ("p50_ms", "p95_ms"):
                assert candidate["summary"][view]["ttfa_ms"][percentile] == pytest.approx(
                    recomputed[view]["ttfa_ms"][percentile]
                )
            assert candidate["summary"][view]["mean_rtf"] == pytest.approx(
                recomputed[view]["mean_rtf"]
            )
        assert candidate["mean_rtf"] == pytest.approx(recomputed["overall"]["mean_rtf"])
        assert candidate["ttfa_short_clause_ms"] == candidate["summary"]["short_clause"]["ttfa_ms"]


def test_speed_check_shortens_audio_at_1_20x(benchmark: dict[str, Any]) -> None:
    repeats = benchmark["speed_check_repeats"]
    for candidate in _ok_candidates(benchmark):
        check = candidate["speed_check"]
        assert check is not None
        for speed in ("speed_1_0", "speed_1_2"):
            block = check[speed]
            assert block["repeats"] == repeats
            assert len(block["runs"]) == repeats
            assert block["mean_duration_sec"] > 0.3
            assert all(run["duration_sec"] > 0.3 for run in block["runs"])
            assert all(run["rtf"] > 0.0 for run in block["runs"])
        assert check["shorter_at_1_2x"] is True
        assert check["duration_ratio"] < 1.0
        assert (
            check["speed_1_2"]["mean_duration_sec"]
            < check["speed_1_0"]["mean_duration_sec"]
        )


def test_callback_chunk_counts_are_real(benchmark: dict[str, Any]) -> None:
    for candidate in _ok_candidates(benchmark):
        rows = candidate["per_clip"]
        expected = statistics.fmean(row["callback_chunks"] for row in rows)
        assert expected >= 1.0
        assert candidate["callback_chunks_mean"] == pytest.approx(expected)
        assert all(row["callback_chunks"] >= 1 for row in rows)


def test_streaming_shape_matches_engine(benchmark: dict[str, Any]) -> None:
    """VieNeu emits one chunk at completion; sherpa can stream chunked audio."""
    ok = _ok_candidates(benchmark)
    for candidate in ok:
        rows = candidate["per_clip"]
        if candidate["engine"] == "vieneu_onnx":
            assert all(row["callback_chunks"] == 1 for row in rows)
            assert all(row["ttfa_ms"] == pytest.approx(row["total_synth_ms"]) for row in rows)
        else:
            assert all(row["callback_chunks"] >= 1 for row in rows)
    chunked = [
        candidate
        for candidate in ok
        if candidate["engine"] != "vieneu_onnx"
        and any(row["callback_chunks"] > 1 for row in candidate["per_clip"])
    ]
    assert chunked, "expected at least one sherpa candidate to stream chunked audio"


def test_sample_wavs_exist_and_are_readable(benchmark: dict[str, Any]) -> None:
    for candidate in _ok_candidates(benchmark):
        path = Path(candidate["sample_wav"])
        assert path.is_file()
        assert path.parent == ROOT / "models" / "tts" / "samples"
        info = sf.info(str(path))
        assert info.frames > 0
        assert info.samplerate > 0
        assert info.duration > 0.3


def test_comparison_summary_names_a_winner_per_language(benchmark: dict[str, Any]) -> None:
    comparison = benchmark["comparison_summary"]
    selected = comparison["selected_by_language"]
    assert set(selected) == {"vi", "en", "zh"}
    assert comparison["all_languages_have_ok_candidate"] is True
    for language, key in selected.items():
        candidate = benchmark["candidates"][key]
        assert candidate["status"] == OK_STATUS
        assert candidate["language"] == language
        assert candidate["zero_vram_verified"] is True
