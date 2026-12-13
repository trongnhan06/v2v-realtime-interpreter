"""Sharp tests for the P1-T05 joint co-residency benchmark and its real JSON result.

Covers the pure clause/VRAM/quality logic of ``benchmarks/bench_joint.py`` and then
asserts every structural and scientific invariant of the run that produced
``benchmarks/joint_benchmark.json`` (3 ASR precisions, 24 + 6 E2E turns, the VAD
gate, the VieNeu comparison and the 4.80 GB ceiling).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from benchmarks.bench_joint import (
    COMPUTE_TYPES,
    REQUIRED_GATED_IDS,
    SCHEMA_VERSION,
    STRESS_GATE_IDS,
    SYSTEM_VRAM_BUDGET_MB,
    VIENEU_TURN_IDS,
    IncrementalClauseDetector,
    aggregate_by_direction,
    aggregate_turns,
    analyze_speech_probabilities,
    build_balanced_turns,
    build_short_clause_turns,
    candidate_delta_vram_mb,
    evaluate_silero_vad,
    pad_to_frame_multiple,
    select_winning_compute_type,
    summarize_resources,
    validate_joint_payload,
)
from benchmarks.harness import ResourceSummary, load_golden_manifest

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_PATH = ROOT / "benchmarks" / "joint_benchmark.json"
MANIFEST_PATH = ROOT / "benchmarks" / "golden_manifest.json"
SHORT_CLAUSE_IDS = tuple(
    f"{language}_{index:02d}" for language in ("vi", "en", "zh") for index in range(1, 5)
)


@pytest.fixture(scope="module")
def benchmark() -> dict[str, Any]:
    return json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def clips() -> list[Any]:
    return load_golden_manifest(MANIFEST_PATH)


def _turn(direction: str, ttfa_ms: float) -> dict[str, Any]:
    return {
        "direction": direction,
        "vad_ms": 30.0,
        "asr_ms": 300.0,
        "mt_ttft_ms": 60.0,
        "mt_first_clause_ms": 150.0,
        "mt_total_ms": 900.0,
        "tts_first_chunk_ms": 50.0,
        "processing_ttfa_ms": ttfa_ms,
        "total_e2e_ms": ttfa_ms + 500.0,
        "overlap_saved_ms": 100.0,
        "chrf_score": 50.0,
        "audio_valid": True,
        "prompt_cache_hit": True,
        "clauses_emitted": 2,
    }


def _gate_row(clip_id: str, *, gated: bool = True) -> dict[str, Any]:
    return {
        "clip_id": clip_id,
        "gated_before_asr": gated,
        "phantom_text": "" if gated else "Thank you.",
    }


def _minimal_payload() -> dict[str, Any]:
    short = [_turn("vi->en", 400.0) for _ in range(4)]
    short += [_turn("en->vi", 420.0) for _ in range(4)]
    short += [_turn("vi->zh", 430.0) for _ in range(4)]
    short += [_turn("zh->vi", 440.0) for _ in range(4)]
    short += [_turn("en->zh", 450.0) for _ in range(4)]
    short += [_turn("zh->en", 460.0) for _ in range(4)]
    balanced = [
        _turn(direction, 700.0)
        for direction in ("vi->en", "vi->zh", "en->vi", "en->zh", "zh->vi", "zh->en")
    ]
    vieneu = [{**_turn("en->vi", 500.0), "target_lang": "vi"} for _ in VIENEU_TURN_IDS]
    return {
        "schema_version": SCHEMA_VERSION,
        "asr_sweep": {
            "candidates": [
                {"compute_type": name, "status": "ok", "mean_error_rate": 0.1}
                for name in COMPUTE_TYPES
            ],
            "winner": "int8_float16",
        },
        "joint": {
            "status": "ok",
            "vad_stress_gate": [_gate_row(clip_id) for clip_id in STRESS_GATE_IDS],
            "short_clause_e2e": {
                "turns": short,
                "overall": aggregate_turns(short),
                "by_direction": {},
            },
            "balanced_e2e": {
                "turns": balanced,
                "overall": aggregate_turns(balanced),
                "by_direction": {},
            },
            "vieneu_vi_comparison": {
                "turns": vieneu,
                "overall": aggregate_turns(vieneu),
            },
            "resources": {
                "peak_vram_mb": 3200.0,
                "vram_budget_mb": SYSTEM_VRAM_BUDGET_MB,
            },
            "vram_returned_to_baseline": True,
            "teardown": {"stop_method": "terminate", "residual_llama_server_pids": []},
        },
    }


# ---------------------------------------------------------------- clause detector


def test_detector_ultra_fast_splits_on_punctuation_and_balanced_holds_back() -> None:
    ultra = IncrementalClauseDetector("en", mode="ultra_fast")
    balanced = IncrementalClauseDetector("en", mode="balanced")
    text = "Good morning, everyone."

    assert ultra.feed(text) == ["Good morning, everyone."]
    assert ultra.flush() is None
    assert balanced.feed(text) == []
    assert balanced.flush() == "Good morning, everyone."


def test_detector_ultra_fast_soft_split_never_cuts_a_vietnamese_word() -> None:
    detector = IncrementalClauseDetector("vi", mode="ultra_fast")
    # Seven words buffered, but the seventh is still unterminated: no split mid-word.
    assert detector.feed("Chúng ta cần cập nhật API gate") == []
    clauses = detector.feed("way trước khi triển khai ")

    assert clauses == ["Chúng ta cần cập nhật API gateway trước khi triển"]
    # The split lands on a whitespace boundary, so the final word stays intact in the tail.
    assert detector.buffer.strip() == "khai"


def test_detector_counts_cjk_characters_not_words() -> None:
    detector = IncrementalClauseDetector("zh", mode="ultra_fast")
    # Four Han characters then punctuation is below the 5-character punctuation floor.
    assert detector.feed("各位好，") == []
    clauses = detector.feed("请先看一下今天的议程。")

    assert clauses == ["各位好，请先看一下今天的议程。"]
    assert detector.flush() is None


def test_detector_flush_guards_and_tail_preservation() -> None:
    detector = IncrementalClauseDetector("en")
    assert detector.flush() is None
    detector.feed("   ")
    assert detector.flush() is None
    assert detector.feed("hello there ") == []

    with pytest.raises(TypeError):
        detector.feed(42)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        IncrementalClauseDetector("fr")
    with pytest.raises(ValueError):
        IncrementalClauseDetector("en", mode="turbo")  # type: ignore[arg-type]

    streamed = IncrementalClauseDetector("en", mode="ultra_fast")
    pieces = [
        "Thanks for joining today. ",
        "We are on track to hit the SLA, ",
        "with latency under one second. ",
    ]
    clauses: list[str] = []
    for piece in pieces:
        clauses.extend(streamed.feed(piece))
    tail = streamed.flush()
    if tail is not None:
        clauses.append(tail)

    assert len(clauses) >= 2
    assert all(clause.strip() for clause in clauses)
    assert "".join(clauses).replace(" ", "") == "".join(pieces).replace(" ", "")


# ------------------------------------------------------------------- VAD gate logic


def test_pad_to_frame_multiple_pads_and_returns_float32() -> None:
    padded = pad_to_frame_multiple(np.arange(1000, dtype=np.float32))
    assert padded.dtype == np.float32
    assert padded.size == 1024
    assert np.all(padded[1000:] == 0.0)
    assert pad_to_frame_multiple(np.zeros(512, dtype=np.float32)).size == 512

    with pytest.raises(ValueError):
        pad_to_frame_multiple(np.zeros((2, 4), dtype=np.float32))
    with pytest.raises(ValueError):
        pad_to_frame_multiple(np.zeros(8, dtype=np.float32), frame_samples=0)


def test_analyze_speech_probabilities_needs_eight_consecutive_frames_and_guards() -> None:
    noise = np.full(20, 0.05)
    assert analyze_speech_probabilities(noise)["speech_detected"] is False

    short_burst = np.zeros(20)
    short_burst[4:11] = 0.9  # 7 frames = 224 ms: below the 256 ms floor
    assert analyze_speech_probabilities(short_burst)["speech_detected"] is False

    speech = np.zeros(20)
    speech[4:12] = 0.9  # 8 frames = 256 ms: commits
    decision = analyze_speech_probabilities(speech)
    assert decision["speech_detected"] is True
    assert decision["longest_speech_frames"] == 8

    empty = analyze_speech_probabilities(np.array([], dtype=np.float32))
    assert empty["frames"] == 0
    assert empty["speech_detected"] is False
    with pytest.raises(ValueError):
        analyze_speech_probabilities(np.array([np.nan, 0.1]))
    with pytest.raises(ValueError):
        analyze_speech_probabilities(np.array([0.1]), threshold=1.5)
    with pytest.raises(ValueError):
        analyze_speech_probabilities(np.array([0.1]), min_speech_frames=0)


def test_evaluate_silero_vad_feeds_padded_frames_to_the_model() -> None:
    seen: dict[str, int] = {}

    def stub_model(audio: np.ndarray, num_samples: int = 512) -> np.ndarray:
        seen["samples"] = int(audio.size)
        seen["frame"] = num_samples
        assert audio.size % num_samples == 0
        return np.full(audio.size // num_samples, 0.01)

    decision = evaluate_silero_vad(np.zeros(1000, dtype=np.float32), stub_model)

    assert seen == {"samples": 1024, "frame": 512}
    assert decision["padded_samples"] == 1024
    assert decision["speech_detected"] is False


# ------------------------------------------------------------ winner selection logic


def _sweep_row(
    compute_type: str,
    *,
    p50: float,
    p95: float,
    delta_vram: float,
    error: float,
    status: str = "ok",
) -> dict[str, Any]:
    return {
        "compute_type": compute_type,
        "status": status,
        "p50_ms": p50,
        "p95_ms": p95,
        "delta_vram_mb": delta_vram,
        "mean_error_rate": error,
    }


def test_select_winning_compute_type_prefers_fastest_qualifying_precision() -> None:
    candidates = [
        _sweep_row("int8", p50=380.0, p95=420.0, delta_vram=1340.0, error=0.08),
        _sweep_row("int8_float16", p50=250.0, p95=300.0, delta_vram=1500.0, error=0.08),
        _sweep_row("float16", p50=240.0, p95=290.0, delta_vram=2400.0, error=0.08),
    ]

    # float16 is fastest but exceeds the 2200 MB sweep ceiling.
    assert select_winning_compute_type(candidates) == "int8_float16"


def test_select_winning_compute_type_rejects_quality_regression_and_falls_back() -> None:
    candidates = [
        _sweep_row("int8", p50=380.0, p95=420.0, delta_vram=1340.0, error=0.08),
        _sweep_row("int8_float16", p50=250.0, p95=300.0, delta_vram=1500.0, error=0.11),
        _sweep_row("float16", p50=240.0, p95=290.0, delta_vram=2100.0, error=0.30),
    ]

    assert select_winning_compute_type(candidates) == "int8"


def test_select_winning_compute_type_ignores_failed_precisions_and_needs_int8() -> None:
    candidates = [
        _sweep_row("int8", p50=380.0, p95=420.0, delta_vram=1340.0, error=0.08),
        _sweep_row("float16", p50=200.0, p95=210.0, delta_vram=1500.0, error=0.08, status="error"),
    ]
    assert select_winning_compute_type(candidates) == "int8"

    with pytest.raises(ValueError):
        select_winning_compute_type(candidates[1:])


def test_candidate_delta_vram_reads_top_level_and_resources_blocks() -> None:
    nested = {
        "compute_type": "int8_float16",
        "status": "ok",
        "p50_ms": 514.0,
        "p95_ms": 608.0,
        "mean_error_rate": 0.09,
        "resources": {"delta_vram_mb": 1306.53},
    }
    baseline = {
        "compute_type": "int8",
        "status": "ok",
        "p50_ms": 520.0,
        "p95_ms": 710.0,
        "mean_error_rate": 0.09,
        "delta_vram_mb": 1306.53,
    }
    over_budget = {
        "compute_type": "float16",
        "status": "ok",
        "p50_ms": 479.0,
        "p95_ms": 554.0,
        "mean_error_rate": 0.09,
        "resources": {"delta_vram_mb": 2330.53},
    }

    assert candidate_delta_vram_mb(nested) == 1306.53
    assert candidate_delta_vram_mb(baseline) == 1306.53
    assert candidate_delta_vram_mb({"compute_type": "float16", "status": "error"}) is None
    assert select_winning_compute_type([baseline, nested, over_budget]) == "int8_float16"


# ----------------------------------------------------------------- turn construction


def test_turn_builders_cover_the_work_order_matrix(clips: list[Any]) -> None:
    short_turns = build_short_clause_turns(clips)
    by_id = {clip.clip_id: clip for clip in clips}
    counts: dict[str, int] = {}
    for turn in short_turns:
        source = by_id[turn.clip_id].source_lang
        assert turn.clip_id in SHORT_CLAUSE_IDS
        assert turn.target_lang != source
        key = f"{source}->{turn.target_lang}"
        counts[key] = counts.get(key, 0) + 1

    assert len(short_turns) == 24
    assert len(counts) == 6
    assert set(counts.values()) == {4}
    assert [(turn.clip_id, turn.target_lang) for turn in build_balanced_turns()] == [
        ("vi_05", "en"),
        ("vi_06", "zh"),
        ("en_05", "vi"),
        ("en_06", "zh"),
        ("zh_05", "vi"),
        ("zh_06", "en"),
    ]


# --------------------------------------------------------------------- aggregation


def test_aggregation_reports_percentiles_sla_flags_and_directions() -> None:
    rows = [_turn("vi->en", 400.0), _turn("vi->en", 500.0), _turn("vi->en", 1500.0)]
    summary = aggregate_turns(rows)

    assert summary["turns"] == 3
    assert summary["processing_ttfa_ms"]["p50_ms"] == 500.0
    assert summary["processing_ttfa_ms"]["max_ms"] == 1500.0
    assert summary["ttfa_p50_met"] is True
    assert summary["ttfa_p95_met"] is False  # p95 interpolates to 1400 ms
    assert summary["audio_valid_rate"] == 1.0
    assert summary["prompt_cache_hit_rate"] == 1.0
    with pytest.raises(ValueError):
        aggregate_turns([])

    directions = [
        _turn(direction, 400.0 + index * 10.0)
        for index, direction in enumerate(
            ("vi->en", "vi->zh", "en->vi", "en->zh", "zh->vi", "zh->en")
        )
    ]
    grouped = aggregate_by_direction(directions)
    assert set(grouped) == {"vi->en", "vi->zh", "en->vi", "en->zh", "zh->vi", "zh->en"}
    assert all(block["turns"] == 1 for block in grouped.values())


def test_summarize_resources_flags_the_budget_and_rounds() -> None:
    summary = ResourceSummary(
        samples=10,
        baseline_vram_mb=143.456,
        peak_vram_mb=3210.987,
        delta_vram_mb=3067.53,
        vram_budget_mb=SYSTEM_VRAM_BUDGET_MB,
        within_budget=True,
        avg_cpu_percent=45.678,
        peak_cpu_percent=88.0,
    )
    block = summarize_resources(summary)

    assert block["peak_vram_mb"] == 3210.99
    assert block["delta_vram_mb"] == 3067.53
    assert block["within_budget"] is True
    assert block["avg_cpu_percent"] == 45.68


# ----------------------------------------------------------------- schema validation


def test_validate_joint_payload_accepts_a_complete_payload() -> None:
    validate_joint_payload(_minimal_payload())


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda payload: payload["joint"]["resources"].update(peak_vram_mb=5000.0), "ceiling"),
        (
            lambda payload: payload["joint"]["teardown"].update(
                residual_llama_server_pids=[1234]
            ),
            "leaked",
        ),
        (
            lambda payload: payload["joint"]["vad_stress_gate"][0].update(
                gated_before_asr=False, phantom_text="Thank you."
            ),
            "gated",
        ),
        (
            lambda payload: payload["joint"].update(vram_returned_to_baseline=False),
            "baseline",
        ),
        (lambda payload: payload["asr_sweep"].update(winner="float32"), "winner"),
    ],
)
def test_validate_joint_payload_rejects_broken_invariants(
    mutate: Any, message: str
) -> None:
    payload = _minimal_payload()
    mutate(payload)

    with pytest.raises(ValueError, match=message):
        validate_joint_payload(payload)


# -------------------------------------------------------- real benchmark result file


def test_joint_benchmark_asr_sweep_covers_three_precisions(benchmark: dict[str, Any]) -> None:
    sweep = benchmark["asr_sweep"]

    assert benchmark["schema_version"] == SCHEMA_VERSION
    assert {candidate["compute_type"] for candidate in sweep["candidates"]} == set(COMPUTE_TYPES)
    assert sweep["winner"] in COMPUTE_TYPES
    winner = next(c for c in sweep["candidates"] if c["compute_type"] == sweep["winner"])
    assert winner["delta_vram_mb"] <= sweep["vram_budget_mb"]
    for candidate in sweep["candidates"]:
        assert candidate["status"] == "ok", candidate.get("reason")
        assert candidate["vram_returned_to_baseline"] is True
        assert candidate["delta_vram_mb"] > 0.0
        assert candidate["p50_ms"] > candidate["p95_ms"] / 2.0
        assert 0.0 <= candidate["mean_error_rate"] <= 1.0


def test_joint_benchmark_co_residency_stays_inside_the_ceiling(
    benchmark: dict[str, Any],
) -> None:
    joint = benchmark["joint"]
    resources = joint["resources"]
    stages = joint["vram_after_stage_mb"]

    assert joint["status"] == "ok"
    assert list(stages) == ["baseline", "vad", "asr", "mt", "tts_router", "vieneu"]
    assert stages["baseline"] <= stages["asr"] <= stages["mt"] <= stages["vieneu"]
    assert resources["peak_vram_mb"] <= SYSTEM_VRAM_BUDGET_MB
    assert resources["within_budget"] is True
    assert joint["compute_type"] == benchmark["asr_sweep"]["winner"]
    # CPU-only VAD and TTS must not add VRAM.
    assert stages["vad"] - stages["baseline"] <= 25.0
    assert stages["tts_router"] - stages["mt"] <= 25.0
    assert joint["teardown"]["residual_llama_server_pids"] == []


def test_joint_benchmark_turn_counts_and_vad_gate(benchmark: dict[str, Any]) -> None:
    joint = benchmark["joint"]
    short = joint["short_clause_e2e"]
    balanced = joint["balanced_e2e"]
    vieneu = joint["vieneu_vi_comparison"]

    assert len(short["turns"]) == 24
    assert len(balanced["turns"]) == 6
    assert len(vieneu["turns"]) == len(VIENEU_TURN_IDS)
    assert {turn["target_lang"] for turn in vieneu["turns"]} == {"vi"}
    for block in (short, balanced, vieneu):
        assert block["overall"]["audio_valid_rate"] == 1.0
        assert block["overall"]["turns"] == len(block["turns"])

    gate = {row["clip_id"]: row for row in joint["vad_stress_gate"]}
    assert set(gate) == set(STRESS_GATE_IDS)
    for clip_id in REQUIRED_GATED_IDS:
        assert gate[clip_id]["gated_before_asr"] is True
        assert gate[clip_id]["asr_called"] is False
        assert gate[clip_id]["phantom_text"] == ""
    assert joint["vram_returned_to_baseline"] is True


def test_joint_benchmark_reports_unclipped_sla_evidence(benchmark: dict[str, Any]) -> None:
    overall = benchmark["joint"]["short_clause_e2e"]["overall"]
    ttfa = overall["processing_ttfa_ms"]

    assert ttfa["count"] == 24
    assert ttfa["p50_ms"] < ttfa["p95_ms"] <= ttfa["max_ms"]
    assert overall["ttfa_p50_target_ms"] == 850.0
    assert overall["ttfa_p95_target_ms"] == 1000.0
    assert 0.0 <= overall["mean_chrf"] <= 100.0
    for turn in benchmark["joint"]["short_clause_e2e"]["turns"]:
        assert turn["processing_ttfa_ms"] > 0.0
        assert turn["clipped_fraction"] < 0.01
        assert turn["rms_dbfs"] > -35.0
        assert turn["overlap_saved_ms"] >= 0.0
        assert turn["vad_speech_detected"] is True
