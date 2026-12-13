"""Unit and real-result tests for the P1-T03 GPU machine-translation benchmark.

The GPU benchmark is not simulated. The pure helpers (clause detector, chrF, cleanliness
guards, glossary matcher, prompt builders) run here on small inputs written in this file,
while the ``real_*`` tests validate ``benchmarks/mt_benchmark.json`` exactly as
``bench_mt.py --candidate all`` wrote it on this workstation. Regenerate the artifact with:

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\bench_mt.py --candidate all
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks import bench_mt as bench  # noqa: E402
from benchmarks.harness import (  # noqa: E402
    GoldenClip,
    compute_percentiles,
    load_golden_manifest,
)

MANIFEST_PATH = REPO_ROOT / "benchmarks" / "golden_manifest.json"
RESULT_PATH = bench.OUTPUT_PATH
HY_KEY = bench.HY_MT_SPEC.key
TG_KEY = bench.TRANSLATEGEMMA_SPEC.key
CANDIDATE_KEYS = (HY_KEY, TG_KEY)
SPEC_BY_KEY = {spec.key: spec for spec in (bench.HY_MT_SPEC, bench.TRANSLATEGEMMA_SPEC)}


@pytest.fixture(scope="session")
def clips() -> list[GoldenClip]:
    return load_golden_manifest(MANIFEST_PATH)


@pytest.fixture(scope="session")
def pairs(clips: list[GoldenClip]) -> list[bench.PairRequest]:
    return bench.build_pairs(clips)


@pytest.fixture(scope="session")
def result_payload() -> dict[str, Any]:
    if not RESULT_PATH.is_file():
        pytest.fail(f"{RESULT_PATH} is missing: run bench_mt.py --candidate all first")
    return cast(dict[str, Any], json.loads(RESULT_PATH.read_text(encoding="utf-8")))


def _pair(pairs: list[bench.PairRequest], pair_id: str) -> bench.PairRequest:
    return next(pair for pair in pairs if pair.pair_id == pair_id)


def _check_aggregate(rows: list[dict[str, Any]], aggregate: dict[str, Any]) -> None:
    assert aggregate["turns"] == len(rows)
    for field in ("ttft_ms", "first_phrase_ms", "total_ms"):
        expected = compute_percentiles([float(row[field]) for row in rows])
        stored = aggregate[field]
        assert stored["count"] == expected.count
        assert stored["mean_ms"] == pytest.approx(expected.mean_ms, abs=0.01)
        assert stored["p50_ms"] == pytest.approx(expected.p50_ms, abs=0.01)
        assert stored["p95_ms"] == pytest.approx(expected.p95_ms, abs=0.01)
    mean_chrf = statistics.fmean(float(row["chrf"]) for row in rows)
    assert aggregate["mean_chrf"] == pytest.approx(mean_chrf, abs=1e-4)
    cache_hit = sum(1 for row in rows if int(row["cache_n"]) > 0) / len(rows)
    assert aggregate["kv_cache_hit_rate"] == pytest.approx(cache_hit, abs=1e-4)
    clean_rate = sum(1 for row in rows if bench.is_clean(row["cleanliness"])) / len(rows)
    assert aggregate["clean_rate"] == pytest.approx(clean_rate, abs=1e-4)


def test_detector_punctuation_needs_four_words() -> None:
    detector = bench.IncrementalClauseDetector("en")
    assert detector.feed("Good morning, everyone") is False
    assert detector.triggered is False
    assert detector.feed(" let us begin now.") is True
    assert detector.feed(" Extra text.") is False


def test_detector_zh_thresholds_and_language_guard() -> None:
    detector = bench.IncrementalClauseDetector("zh")
    assert detector.feed("各位好") is False
    assert detector.feed("，请先看一下今天的议程。") is True
    with pytest.raises(ValueError):
        bench.IncrementalClauseDetector("ja")


@pytest.mark.parametrize(
    ("lang", "prefix", "text"),
    [
        pytest.param(
            "en",
            "one two three four five six seven eight nine",
            "one two three four five six seven eight nine ten",
            id="en",
        ),
        pytest.param(
            "zh",
            "今天下午我们会更新测试",
            "今天下午我们会更新测试环境到最新版本",
            id="zh",
        ),
    ],
)
def test_detector_soft_boundary_without_punctuation(lang: str, prefix: str, text: str) -> None:
    detector = bench.IncrementalClauseDetector(lang)
    assert detector.feed(prefix) is False
    assert detector.feed(text[len(prefix) :]) is True


def test_detector_flushes_short_utterance() -> None:
    detector = bench.IncrementalClauseDetector("vi")
    assert detector.feed("Xin chào") is False
    assert detector.finish() is True
    assert detector.finish() is False
    assert detector.feed(" thêm") is False


def test_chrf_exact_and_disjoint_scores() -> None:
    assert bench.compute_chrf("Hello everyone.", "Hello everyone.") == 100.0
    assert bench.compute_chrf("Good morning", "数据库迁移") == 0.0
    assert bench.compute_chrf("", "") == 0.0
    assert bench.compute_chrf("abc", "") == 0.0
    assert bench.compute_chrf("", "abc") == 0.0


@pytest.mark.parametrize(
    ("reference", "hypothesis"),
    [
        pytest.param(
            "Please share the updated API documentation with the QA team.",
            "Share the updated API docs with the QA team.",
            id="en",
        ),
        pytest.param(
            "Chúng ta cần cập nhật API gateway trước khi triển khai.",
            "Chúng ta cần cập nhật cổng API trước khi triển khai.",
            id="vi",
        ),
        pytest.param(
            "我们需要在本周五之前完成 API 网关的升级。",
            "我们需要在本周五之前完成 API 网关的更新。",
            id="zh",
        ),
    ],
)
def test_chrf_partial_overlap_is_bounded(reference: str, hypothesis: str) -> None:
    score = bench.compute_chrf(reference, hypothesis)
    assert 0.0 < score < 100.0


def test_chrf_rejects_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        bench.compute_chrf("a", "b", max_n=0)
    with pytest.raises(ValueError):
        bench.compute_chrf("a", "b", beta=0.0)


def test_cleanliness_flags_thinking_and_meta_commentary() -> None:
    think = bench.check_translation_cleanliness("<thinkcorrection 你好", "zh")
    assert think["has_think_tag"] is True
    leaks = (
        ("Here is the translation: hello", "en"),
        ("Dưới đây là bản dịch: xin chào", "vi"),
        ("翻译如下：你好", "zh"),
    )
    for text, lang in leaks:
        assert bench.check_translation_cleanliness(text, lang)["has_meta_leak"] is True


def test_cleanliness_script_and_empty_guards() -> None:
    assert bench.check_translation_cleanliness("Good morning everyone", "en")["target_script_ok"]
    assert not bench.check_translation_cleanliness("Hello everyone", "zh")["target_script_ok"]
    assert not bench.check_translation_cleanliness("大家早上好", "en")["target_script_ok"]
    assert bench.check_translation_cleanliness("大家早上好", "zh")["target_script_ok"]
    empty = bench.check_translation_cleanliness("   ", "vi")
    assert empty == {
        "non_empty": False,
        "has_think_tag": False,
        "has_meta_leak": False,
        "target_script_ok": False,
    }


def test_is_clean_requires_defect_free_output() -> None:
    clean = {
        "non_empty": True,
        "has_think_tag": False,
        "has_meta_leak": False,
        "target_script_ok": True,
    }
    assert bench.is_clean(clean) is True
    for defect in clean:
        broken = dict(clean)
        broken[defect] = not broken[defect]
        assert bench.is_clean(broken) is False


def test_pair_matrix_covers_48_pairs(
    pairs: list[bench.PairRequest], clips: list[GoldenClip]
) -> None:
    assert len(pairs) == 48
    assert [pair.direction for pair in pairs] == [
        direction for direction in bench.DIRECTION_ORDER for _ in range(8)
    ]
    assert len({pair.pair_id for pair in pairs}) == 48
    stress_ids = {clip.clip_id for clip in clips if clip.category == "stress"}
    assert {pair.clip_id for pair in pairs}.isdisjoint(stress_ids)
    assert all(pair.reference and pair.source_text for pair in pairs)


def test_preserved_terms_flags_missing_glossary_term() -> None:
    source = "We use Kubernetes and the SLA."
    assert bench.preserved_terms(source, "Chúng ta dùng Kubernetes và SLA.") == {
        "Kubernetes": True,
        "SLA": True,
    }
    missing = bench.preserved_terms(source, "Chúng ta dùng Kubernetes.")
    assert missing["SLA"] is False
    assert bench.preserved_terms("Không có thuật ngữ", "No terms here") == {}
    chinese = bench.preserved_terms("我们需要升级 API 网关。", "We must upgrade the API gateway.")
    assert chinese == {"API gateway": True}


def test_glossary_hint_language_follows_prompt_style() -> None:
    assert bench.build_glossary_hint("en", "vi", "hy_mt").startswith("Glossary:")
    assert bench.build_glossary_hint("zh", "vi", "hy_mt").startswith("参考下面的翻译")
    assert bench.build_glossary_hint("zh", "vi", "translategemma").startswith("Glossary:")


def test_prompt_builders_target_the_requested_language(pairs: list[bench.PairRequest]) -> None:
    en_zh = _pair(pairs, "en_01->zh")
    tg_prompt = bench.render_translategemma_prompt(en_zh)
    assert tg_prompt.startswith("<start_of_turn>user\n")
    assert "English (en) to Chinese (zh)" in tg_prompt
    assert tg_prompt.endswith("<start_of_turn>model\n")
    hint = bench.build_glossary_hint("zh", "en", "translategemma")
    with_hint = bench.render_translategemma_prompt(en_zh, hint)
    assert with_hint.index("Glossary:") < with_hint.index("Produce only the Chinese translation")
    assert bench.build_hy_prompt(en_zh).startswith("将以下文本翻译为中文")
    assert bench.build_hy_prompt(_pair(pairs, "vi_01->en")).startswith(
        "Translate the following segment into English"
    )
    messages = bench.build_messages(en_zh)
    assert messages[0]["content"] == bench.STATIC_SYSTEM_PROMPT
    body = bench.build_request_body(bench.TRANSLATEGEMMA_SPEC, en_zh)
    assert body["prompt"] == tg_prompt


def test_real_candidate_a_is_ok(result_payload: dict[str, Any]) -> None:
    block = result_payload["candidates"][HY_KEY]
    assert block["status"] == "ok"
    assert block["model_repo"] == bench.HY_MT_SPEC.repo_ids[0]
    assert block["gguf_filename"] == "HY-MT1.5-1.8B-Q4_K_M.gguf"
    assert block["sha256_verified"] is True
    assert len(block["sha256"]) == 64
    assert len(block["model_revision"]) == 40
    rows = block["per_pair"]
    assert len(rows) == 48
    assert set(block["per_direction"]) == set(bench.DIRECTION_ORDER)
    for row in rows:
        assert 0.0 <= row["chrf"] <= 100.0
        for field in ("ttft_ms", "first_phrase_ms", "total_ms", "tokens_per_sec"):
            assert math.isfinite(row[field])


@pytest.mark.parametrize("key", CANDIDATE_KEYS)
def test_real_aggregates_recompute(key: str, result_payload: dict[str, Any]) -> None:
    block = result_payload["candidates"][key]
    if block["status"] != "ok":
        pytest.skip(f"{key} was not measured")
    rows = block["per_pair"]
    _check_aggregate(rows, block["overall"])
    assert sum(entry["turns"] for entry in block["per_direction"].values()) == 48
    for direction, aggregate in block["per_direction"].items():
        subset = [row for row in rows if row["direction"] == direction]
        assert len(subset) == 8
        _check_aggregate(subset, aggregate)


def test_real_vram_budget_and_process_cleanup(result_payload: dict[str, Any]) -> None:
    assert result_payload["system_vram_budget_mb"] == bench.SYSTEM_VRAM_BUDGET_MB
    assert result_payload["mt_vram_budget_mb"] == bench.MT_VRAM_BUDGET_MB
    assert result_payload["parent_baseline_vram_mb"] > 0.0
    assert result_payload["manifest"] == MANIFEST_PATH.as_posix()
    measured = [b for b in result_payload["candidates"].values() if b["status"] == "ok"]
    assert measured
    for block in measured:
        resources = block["resources"]
        assert resources["delta_vram_mb"] > 0.0
        assert resources["peak_vram_mb"] <= result_payload["system_vram_budget_mb"]
        assert resources["within_budget"] == (
            resources["peak_vram_mb"] <= resources["vram_budget_mb"]
        )
        isolation = block["process_isolation"]
        assert isolation["residual_llama_server_pids"] == []
        assert isolation["vram_release"]["released"] is True
        assert isolation["stop_method"] in {"terminate", "kill", "already_exited"}
    assert bench.find_llama_server_pids() == []


def test_real_candidate_b_measured_or_skipped(result_payload: dict[str, Any]) -> None:
    block = result_payload["candidates"][TG_KEY]
    assert block["status"] in {"ok", "skipped_unavailable"}
    if block["status"] == "ok":
        assert block["model_repo"] in bench.TRANSLATEGEMMA_SPEC.repo_ids
        assert len(block["per_pair"]) == 48
        assert block["resources"]["peak_vram_mb"] > 0.0
    else:
        assert block["probe_evidence"]


@pytest.mark.parametrize("key", CANDIDATE_KEYS)
def test_real_glossary_probe(key: str, result_payload: dict[str, Any]) -> None:
    block = result_payload["candidates"][key]
    if block["status"] != "ok":
        pytest.skip(f"{key} was not measured")
    probe = block["glossary_probe"]
    assert probe["clip_ids"] == list(bench.GLOSSARY_CLIP_IDS)
    assert len(probe["pairs"]) == 6
    assert probe["injected_hint"]
    for entry in probe["pairs"]:
        assert entry["terms_evaluated"]
        assert 0.0 <= entry["term_preservation_rate"] <= 1.0
        assert entry["total_ms_delta_vs_plain"] is not None
    assert 0.0 <= probe["term_preservation_rate"] <= 1.0
    assert probe["terms_all_preserved"] is True
    assert set(probe["latency_delta_total_ms"]) == {"mean", "p50"}


@pytest.mark.parametrize("key", CANDIDATE_KEYS)
def test_real_prompt_and_server_metadata(key: str, result_payload: dict[str, Any]) -> None:
    block = result_payload["candidates"][key]
    if block["status"] != "ok":
        pytest.skip(f"{key} was not measured")
    assert block["generation"]["cache_prompt"] is True
    assert block["generation"]["stream"] is True
    assert block["warmup_turns"] == 2
    props = block["server"]["props"]
    assert props["n_ctx"] == 1024
    assert props["chat_template_sha256"] == hashlib.sha256(
        props["chat_template"].encode("utf-8")
    ).hexdigest()
    templates = block["prompt_templates"]
    spec = SPEC_BY_KEY[key]
    if spec.prompt_style == "hy_mt":
        assert templates["system_prompt"] == bench.STATIC_SYSTEM_PROMPT
        assert "{source_text}" in templates["user_template_zh_pairs"]
    else:
        assert templates["system_prompt"] is None
        assert "{source_lang}" in templates["prompt_template"]
    assert result_payload["benchmark_script_sha256"] == bench.sha256_file(bench.SCRIPT_PATH)
