"""Deterministic tests for the P6-T02 soak/fault benchmark and its live report.

Part one covers the pure drift/gate helpers with no GPU and no Sidecar process.
Part two asserts the structural and scientific invariants of
``benchmarks/soak_report.json`` produced by the real RTX 3050 soak; it skips
cleanly when the report has not been generated yet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from benchmarks.soak_and_fault_test import (
    FAULT_NAMES,
    MIN_STRESS_CLIPS,
    compute_drift,
    evaluate_soak_gates,
)

ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "benchmarks" / "soak_report.json"


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    if not REPORT_PATH.exists():
        pytest.skip("run benchmarks/soak_and_fault_test.py first to produce the live report")
    return json.loads(REPORT_PATH.read_text(encoding="utf-8"))


def _perfect_report() -> dict[str, Any]:
    return {
        "config": {"duration_minutes": 4.0, "min_utterances": 36},
        "utterances_completed": 36,
        "audio_valid_rate": 1.0,
        "ultra_fast": {
            "ttfa_p50_ms": 610.0,
            "ttfa_p95_ms": 720.0,
            "turns": [{"total_ttfa_ms": 700.0, "audio_valid": True}],
        },
        "hardware": {"peak_vram_mb": 2740.05},
        "drift": {
            "vram": {"drift": 24.5},
            "rss": {"drift": 55.0},
            "threads": {"drift": 1.0},
        },
        "stress": {
            "clips": [{"final_events": 0} for _ in range(MIN_STRESS_CLIPS)],
            "hallucinations": 0,
        },
        "faults": {name: {"passed": True} for name in FAULT_NAMES},
        "cleanup": {"zombie_llama_processes": 0},
    }


# --------------------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------------------


def test_compute_drift_reports_start_end_and_delta() -> None:
    result = compute_drift([2680.0, 2700.5, 2710.0, 2694.5])

    assert result["count"] == 4
    assert result["start"] == 2680.0
    assert result["end"] == 2694.5
    assert result["drift"] == 14.5
    assert result["min"] == 2680.0
    assert result["max"] == 2710.0


def test_compute_drift_rejects_empty_and_non_finite_series() -> None:
    with pytest.raises(ValueError, match="at least one"):
        compute_drift([])
    with pytest.raises(ValueError, match="finite"):
        compute_drift([1.0, float("inf")])


def test_evaluate_soak_gates_passes_a_clean_report() -> None:
    result = evaluate_soak_gates(_perfect_report())

    assert result["all_passed"] is True
    assert result["failures"] == []
    assert set(result["gates"]) == {
        "utterances_completed",
        "audio_valid_rate",
        "ttfa_p50",
        "ttfa_p95",
        "peak_vram",
        "vram_drift",
        "rss_drift",
        "thread_drift",
        "stress_hallucinations",
        "fault_injection",
        "zero_zombie_llama_processes",
    }


def test_evaluate_soak_gates_fails_on_utterances_or_audio_validity() -> None:
    payload = _perfect_report()
    payload["utterances_completed"] = 35
    payload["audio_valid_rate"] = 0.97

    result = evaluate_soak_gates(payload)

    assert result["gates"]["utterances_completed"]["passed"] is False
    assert result["gates"]["audio_valid_rate"]["passed"] is False


def test_evaluate_soak_gates_fails_on_ttfa_regression() -> None:
    payload = _perfect_report()
    payload["ultra_fast"]["ttfa_p50_ms"] = 901.0
    payload["ultra_fast"]["ttfa_p95_ms"] = 1001.0

    result = evaluate_soak_gates(payload)

    assert result["gates"]["ttfa_p50"]["passed"] is False
    assert result["gates"]["ttfa_p95"]["passed"] is False


def test_evaluate_soak_gates_fails_when_peak_vram_exceeds_budget() -> None:
    payload = _perfect_report()
    payload["hardware"]["peak_vram_mb"] = 4801.0

    result = evaluate_soak_gates(payload)

    assert result["gates"]["peak_vram"]["passed"] is False


def test_evaluate_soak_gates_fails_on_vram_drift() -> None:
    payload = _perfect_report()
    payload["drift"]["vram"]["drift"] = 151.0

    result = evaluate_soak_gates(payload)

    assert result["gates"]["vram_drift"]["passed"] is False
    assert result["gates"]["rss_drift"]["passed"] is True


def test_evaluate_soak_gates_fails_on_rss_drift() -> None:
    payload = _perfect_report()
    payload["drift"]["rss"]["drift"] = 251.0

    result = evaluate_soak_gates(payload)

    assert result["gates"]["rss_drift"]["passed"] is False


def test_evaluate_soak_gates_fails_on_thread_drift() -> None:
    payload = _perfect_report()
    payload["drift"]["threads"]["drift"] = 5.0

    result = evaluate_soak_gates(payload)

    assert result["gates"]["thread_drift"]["passed"] is False


def test_evaluate_soak_gates_fails_on_stress_hallucinations_or_missing_clips() -> None:
    hallucinated = _perfect_report()
    hallucinated["stress"]["hallucinations"] = 1
    assert evaluate_soak_gates(hallucinated)["gates"]["stress_hallucinations"]["passed"] is False

    missing = _perfect_report()
    missing["stress"]["clips"] = missing["stress"]["clips"][:-1]
    assert evaluate_soak_gates(missing)["gates"]["stress_hallucinations"]["passed"] is False


def test_evaluate_soak_gates_fails_when_any_fault_injection_failed() -> None:
    payload = _perfect_report()
    payload["faults"]["llama_crash_recovery"]["passed"] = False
    payload["faults"]["volume_restore_verified"]["passed"] = False

    result = evaluate_soak_gates(payload)

    assert result["gates"]["fault_injection"]["passed"] is False
    assert "llama_crash_recovery" in result["gates"]["fault_injection"]["detail"]
    assert "volume_restore_verified" in result["gates"]["fault_injection"]["detail"]


def test_evaluate_soak_gates_fails_on_zombie_processes() -> None:
    payload = _perfect_report()
    payload["cleanup"]["zombie_llama_processes"] = 1

    result = evaluate_soak_gates(payload)

    assert result["gates"]["zero_zombie_llama_processes"]["passed"] is False


# --------------------------------------------------------------------------------------
# Live report produced on the RTX 3050 workstation
# --------------------------------------------------------------------------------------


def test_live_report_proves_every_soak_gate(report: dict[str, Any]) -> None:
    gates = report["soak_gates"]
    assert report["schema_version"] == "p6-t02-soak-v1"
    assert report["status"] == "ok"
    assert gates["all_passed"] is True, gates["failures"]
    assert report["utterances_completed"] >= report["config"]["min_utterances"]
    assert report["config"]["duration_minutes"] >= 4.0
    assert report["audio_valid_rate"] == 1.0
    assert report["ultra_fast"]["ttfa_p50_ms"] < 850.0
    assert report["ultra_fast"]["ttfa_p95_ms"] < 1000.0
    assert report["hardware"]["peak_vram_mb"] <= 4800.0
    assert report["cleanup"]["zombie_llama_processes"] == 0


def test_live_report_has_dense_soak_coverage(report: dict[str, Any]) -> None:
    samples = report["samples"]
    assert len(samples) >= 36
    assert all(
        {"elapsed_s", "vram_mb", "rss_mb", "threads", "ttfa_ms", "kind"} <= set(sample)
        for sample in samples
    )
    assert [sample["elapsed_s"] for sample in samples] == sorted(
        sample["elapsed_s"] for sample in samples
    )
    assert len(report["directions"]) == 6
    assert report["hot_switch_count"] >= 6
    assert report["barge_in"]["attempts"] >= 3
    assert report["barge_in"]["recovered"] >= 3
    assert report["stress"]["clip_count"] >= 9
    assert report["stress"]["hallucinations"] == 0
    assert report["balanced_turn_count"] >= 1


def test_live_report_proves_all_five_fault_injections(report: dict[str, Any]) -> None:
    faults = report["faults"]
    assert set(faults) == set(FAULT_NAMES)
    assert all(faults[name]["passed"] is True for name in FAULT_NAMES)

    crash = faults["llama_crash_recovery"]
    assert crash["old_process_gone"] is True
    assert isinstance(crash["new_pid"], int)
    assert crash["new_pid"] != crash["killed_pid"]
    assert crash["turn"]["audio_valid"] is True
    assert crash["turn"]["translated_text"].strip()

    churn = faults["ws_churn_resilience"]
    assert churn["abrupt_connections"] == 20
    assert churn["bad_frames"] == 10
    assert churn["events_after"] > churn["events_before"]

    volume = faults["volume_restore_verified"]
    assert abs(volume["ducked_stop"] - volume["target_level"]) <= 0.02
    assert abs(volume["restored_stop"] - volume["baseline"]) <= 0.01
    assert abs(volume["restored_exit"] - volume["baseline"]) <= 0.01

    assert faults["csharp_circuit_cleanup"]["exit_code"] == 0


def test_live_report_has_zero_leaks_and_clean_teardown(report: dict[str, Any]) -> None:
    drift = report["drift"]
    assert drift["vram"]["drift"] <= 150.0
    assert drift["rss"]["drift"] <= 250.0
    assert drift["threads"]["drift"] <= 4
    assert report["warm_start"]["vram_mb"] > 0.0
    assert report["end"]["vram_mb"] > 0.0
    assert report["cleanup"]["session_stopped"] is True
    assert report["cleanup"]["vram_after_mb"] < report["hardware"]["peak_vram_mb"]
    assert "RTX 3050" in report["hardware"]["gpu_name"]
