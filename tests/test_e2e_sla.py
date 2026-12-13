"""Deterministic tests for the P6-T01 E2E SLA verification and its live report.

Part one exercises the pure helpers of ``benchmarks/verify_e2e_sla.py`` (PCM
framing, percentile math, gate evaluation and the recording playback sink) with
no GPU and no Sidecar process. Part two asserts the structural and scientific
invariants of ``benchmarks/e2e_sla_report.json`` produced by the real RTX 3050
run; it skips cleanly when the report has not been generated yet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from benchmarks.verify_e2e_sla import (
    AUDIO_FRAME_BYTES,
    EXPECTED_BALANCED_DIRECTIONS,
    EXPECTED_DIRECTIONS,
    RecordingPlaybackSink,
    compute_percentiles,
    evaluate_sla_gates,
    silent_pcm16_frames,
    slice_wav_to_pcm16_frames,
    summarize_playback_chunks,
)

ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "benchmarks" / "e2e_sla_report.json"


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    if not REPORT_PATH.exists():
        pytest.skip("run benchmarks/verify_e2e_sla.py first to produce the live report")
    return json.loads(REPORT_PATH.read_text(encoding="utf-8"))


def _turn(direction: str, ttfa_ms: float = 500.0, *, audio_valid: bool = True) -> dict[str, Any]:
    return {
        "direction": direction,
        "clip": "fake_01",
        "total_ttfa_ms": ttfa_ms,
        "audio_valid": audio_valid,
    }


def _perfect_report() -> dict[str, Any]:
    directions = sorted(EXPECTED_DIRECTIONS)
    ultra_turns = [
        _turn(direction, 450.0 + index * 10.0) for index, direction in enumerate(directions)
    ]
    balanced_turns = [_turn(direction, 700.0) for direction in sorted(EXPECTED_BALANCED_DIRECTIONS)]
    return {
        "ultra_fast": {
            "turns": ultra_turns,
            "ttfa_p50_ms": 480.0,
            "ttfa_p95_ms": 590.0,
            "audio_valid_rate": 1.0,
        },
        "balanced": {"turns": balanced_turns, "valid": True},
        "stress_gate": {
            "clips": [
                {"clip": "stress_01_silence", "final_events": 0},
                {"clip": "stress_02_hvac_hum", "final_events": 0},
                {"clip": "stress_03_keyboard_clicks", "final_events": 0},
            ],
            "hallucinations": 0,
        },
        "hardware": {"peak_vram_mb": 2738.05},
        "exports": {fmt: {"valid": True} for fmt in ("txt", "md", "srt")},
        "csharp_roundtrip": {"passed": True, "exit_code": 0},
        "cleanup": {"zombie_llama_processes": 0},
    }


# --------------------------------------------------------------------------------------
# PCM framing helpers
# --------------------------------------------------------------------------------------


def test_slice_wav_pads_final_partial_frame_and_keeps_16_bit_samples() -> None:
    samples = np.arange(600, dtype=np.int16)

    frames = slice_wav_to_pcm16_frames(samples)

    assert len(frames) == 2
    assert all(len(frame) == AUDIO_FRAME_BYTES for frame in frames)
    assert frames[0] == samples[:512].tobytes()
    assert frames[1][352:] == b"\x00" * (AUDIO_FRAME_BYTES - 352)


def test_slice_wav_handles_exact_frames_empty_and_invalid_input() -> None:
    exact = np.arange(512, dtype=np.int16)
    assert slice_wav_to_pcm16_frames(exact) == [exact.tobytes()]
    assert slice_wav_to_pcm16_frames(np.array([], dtype=np.int16)) == []

    with pytest.raises(ValueError, match="int16"):
        slice_wav_to_pcm16_frames(np.zeros(512, dtype=np.float32))
    with pytest.raises(ValueError, match="mono 1-D"):
        slice_wav_to_pcm16_frames(np.zeros((2, 512), dtype=np.int16))
    with pytest.raises(ValueError, match="even"):
        slice_wav_to_pcm16_frames(exact, frame_bytes=1023)


def test_silent_frames_are_digital_zero_and_reject_negative_count() -> None:
    frames = silent_pcm16_frames(25)

    assert len(frames) == 25
    assert all(frame == b"\x00" * AUDIO_FRAME_BYTES for frame in frames)
    assert silent_pcm16_frames(0) == []
    with pytest.raises(ValueError, match="non-negative"):
        silent_pcm16_frames(-1)


# --------------------------------------------------------------------------------------
# Percentiles and SLA gates
# --------------------------------------------------------------------------------------


def test_compute_percentiles_uses_linear_interpolation() -> None:
    stats = compute_percentiles([100.0, 200.0, 300.0, 400.0])

    assert stats["count"] == 4
    assert stats["min_ms"] == 100.0
    assert stats["max_ms"] == 400.0
    assert stats["p50_ms"] == 250.0
    assert stats["p95_ms"] == 385.0


def test_compute_percentiles_rejects_empty_and_invalid_samples() -> None:
    with pytest.raises(ValueError, match="at least one"):
        compute_percentiles([])
    with pytest.raises(ValueError, match="finite"):
        compute_percentiles([100.0, float("nan")])
    with pytest.raises(ValueError, match="greater than or equal to 0"):
        compute_percentiles([-1.0])


def test_evaluate_sla_gates_passes_a_complete_report() -> None:
    result = evaluate_sla_gates(_perfect_report())

    assert result["all_passed"] is True
    assert result["failures"] == []
    assert set(result["gates"]) == {
        "ultra_fast_ttfa_p50",
        "ultra_fast_ttfa_p95",
        "ultra_fast_six_directions",
        "ultra_fast_audio_valid_rate",
        "balanced_three_directions",
        "stress_zero_hallucinations",
        "system_peak_vram",
        "transcript_exports",
        "csharp_live_roundtrip",
        "zero_zombie_llama_processes",
    }


def test_evaluate_sla_gates_fails_when_p50_exceeds_850_ms() -> None:
    payload = _perfect_report()
    payload["ultra_fast"]["ttfa_p50_ms"] = 900.0

    result = evaluate_sla_gates(payload)

    assert result["all_passed"] is False
    assert result["gates"]["ultra_fast_ttfa_p50"]["passed"] is False
    assert "ultra_fast_ttfa_p50" in result["failures"]


def test_evaluate_sla_gates_fails_when_p95_exceeds_1000_ms() -> None:
    payload = _perfect_report()
    payload["ultra_fast"]["ttfa_p95_ms"] = 1000.0

    result = evaluate_sla_gates(payload)

    assert result["gates"]["ultra_fast_ttfa_p95"]["passed"] is False
    assert result["gates"]["ultra_fast_ttfa_p50"]["passed"] is True


def test_evaluate_sla_gates_fails_when_a_direction_is_missing() -> None:
    payload = _perfect_report()
    payload["ultra_fast"]["turns"] = payload["ultra_fast"]["turns"][:-1]

    result = evaluate_sla_gates(payload)

    gate = result["gates"]["ultra_fast_six_directions"]
    assert gate["passed"] is False
    assert "directions=" in gate["detail"]


def test_evaluate_sla_gates_fails_when_audio_valid_rate_drops() -> None:
    payload = _perfect_report()
    payload["ultra_fast"]["turns"][0]["audio_valid"] = False
    payload["ultra_fast"]["audio_valid_rate"] = 0.9167

    result = evaluate_sla_gates(payload)

    assert result["gates"]["ultra_fast_audio_valid_rate"]["passed"] is False


def test_evaluate_sla_gates_fails_when_balanced_is_incomplete_or_invalid() -> None:
    missing = _perfect_report()
    missing["balanced"]["turns"] = missing["balanced"]["turns"][:-1]
    assert evaluate_sla_gates(missing)["gates"]["balanced_three_directions"]["passed"] is False

    silent = _perfect_report()
    silent["balanced"]["turns"][0]["audio_valid"] = False
    assert evaluate_sla_gates(silent)["gates"]["balanced_three_directions"]["passed"] is False


def test_evaluate_sla_gates_fails_on_hallucinations_or_vram_overflow() -> None:
    payload = _perfect_report()
    payload["stress_gate"]["hallucinations"] = 1
    payload["hardware"]["peak_vram_mb"] = 4801.0

    result = evaluate_sla_gates(payload)

    assert result["gates"]["stress_zero_hallucinations"]["passed"] is False
    assert result["gates"]["system_peak_vram"]["passed"] is False


def test_evaluate_sla_gates_fails_on_bad_export_csharp_or_zombie() -> None:
    payload = _perfect_report()
    payload["exports"]["srt"]["valid"] = False
    payload["csharp_roundtrip"]["passed"] = False
    payload["cleanup"]["zombie_llama_processes"] = 1

    result = evaluate_sla_gates(payload)

    assert result["gates"]["transcript_exports"]["passed"] is False
    assert result["gates"]["csharp_live_roundtrip"]["passed"] is False
    assert result["gates"]["zero_zombie_llama_processes"]["passed"] is False


# --------------------------------------------------------------------------------------
# Recording playback sink
# --------------------------------------------------------------------------------------


def test_recording_playback_sink_records_chunks_and_flags_silence_and_nan() -> None:
    sink = RecordingPlaybackSink()
    assert sink.is_running is False

    sink.start()
    assert sink.set_adaptive_speed(True) is None
    assert sink.recommended_tts_speed() == 1.0

    tone = (0.25 * np.sin(2.0 * np.pi * 440.0 * np.arange(1600) / 16000.0)).astype(np.float32)
    sink.enqueue(tone, sample_rate_hz=16000, already_speed_adjusted=True)
    sink.enqueue(np.zeros(1600, dtype=np.float32), sample_rate_hz=16000)
    sink.enqueue(np.array([np.nan, 0.5], dtype=np.float32), sample_rate_hz=16000)

    good = summarize_playback_chunks(sink.chunks[:1])
    silent = summarize_playback_chunks(sink.chunks[1:2])
    broken = summarize_playback_chunks(sink.chunks[2:])

    assert good["valid"] is True
    assert good["samples"] == 1600
    assert silent["valid"] is False
    assert broken["valid"] is False
    assert broken["invalid_samples"] == 1
    assert sink.queued_seconds() >= 0.0
    assert sink.flush() >= 0

    sink.stop()
    assert sink.is_running is False


# --------------------------------------------------------------------------------------
# Live report produced on the RTX 3050 workstation
# --------------------------------------------------------------------------------------


def test_live_report_proves_every_sla_gate(report: dict[str, Any]) -> None:
    gates = report["sla_gates"]
    assert gates["all_passed"] is True, gates["failures"]
    assert report["status"] == "ok"
    assert report["ultra_fast"]["ttfa_p50_ms"] < 850.0
    assert report["ultra_fast"]["ttfa_p95_ms"] < 1000.0
    assert report["ultra_fast"]["audio_valid_rate"] == 1.0
    assert report["hardware"]["peak_vram_mb"] <= 4800.0
    assert report["csharp_roundtrip"]["passed"] is True
    assert report["cleanup"]["zombie_llama_processes"] == 0
    assert report["stress_gate"]["hallucinations"] == 0
    assert all(report["exports"][fmt]["valid"] for fmt in ("txt", "md", "srt"))


def test_live_report_has_full_direction_matrix_and_evidence(report: dict[str, Any]) -> None:
    assert report["schema_version"] == "p6-t01-e2e-sla-v1"
    assert "RTX 3050" in report["hardware"]["gpu_name"]

    ultra_turns = report["ultra_fast"]["turns"]
    assert len(ultra_turns) == 12
    assert {turn["direction"] for turn in ultra_turns} == set(EXPECTED_DIRECTIONS)
    assert all(turn["audio_valid"] for turn in ultra_turns)

    balanced_turns = report["balanced"]["turns"]
    assert len(balanced_turns) == 3
    assert {turn["direction"] for turn in balanced_turns} == set(EXPECTED_BALANCED_DIRECTIONS)

    stress_clips = report["stress_gate"]["clips"]
    assert len(stress_clips) == 3
    assert all(clip["final_events"] == 0 for clip in stress_clips)
    assert report["glossary"]["roundtrip_ok"] is True
    assert report["csharp_roundtrip"]["attempted"] is True
    assert report["csharp_roundtrip"]["exit_code"] == 0
