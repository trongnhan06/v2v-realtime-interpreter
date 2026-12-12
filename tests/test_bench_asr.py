"""Unit, process-guard and real-result tests for the Phase 1 ASR benchmark (P1-T02).

The GPU benchmark itself is not simulated. The pure helpers (LocalAgreement buffer, glossary
hit counter, stress analyzer, PyPI parsers, aggregators, schema validator) are exercised with
small inputs written in this file, the process guard rails with real child processes, and the
``real_*`` tests read the ``benchmarks/asr_benchmark.json`` that
``benchmarks/bench_asr.py --candidate all`` wrote on this workstation. Run with the project
interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_bench_asr.py -v
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import inspect
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks import bench_asr as bench  # noqa: E402
from benchmarks.harness import (  # noqa: E402
    GOLDEN_SAMPLERATE_HZ,
    GoldenClip,
    ResourceSummary,
    compute_cer,
    compute_percentiles,
    compute_wer,
    load_golden_manifest,
    load_wav_pcm16,
    normalize_text,
)

MANIFEST_PATH = REPO_ROOT / "benchmarks" / "golden_manifest.json"
RESULT_PATH = REPO_ROOT / "benchmarks" / "asr_benchmark.json"
SCRIPT_PATH = REPO_ROOT / "benchmarks" / "bench_asr.py"
WHISPER_KEY = bench.FASTER_WHISPER_KEY
QWEN_KEY = bench.QWEN_KEY
PAUSE_GAP_CLIP_ID = "stress_06_speech_pause_gap"  # real speech: never a phantom
GPU_STACK_MODULES = ("ctranslate2", "faster_whisper", "torch")

# --------------------------------------------------------------------------------------
# Fixtures and small helpers
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def golden_clips() -> list[GoldenClip]:
    return load_golden_manifest(MANIFEST_PATH)


@pytest.fixture(scope="session")
def result_payload() -> dict[str, Any]:
    if not RESULT_PATH.is_file():
        pytest.fail(f"{RESULT_PATH} is missing: run bench_asr.py --candidate all first")
    return cast(dict[str, Any], json.loads(RESULT_PATH.read_text(encoding="utf-8")))


@pytest.fixture(scope="session")
def whisper(result_payload: dict[str, Any]) -> dict[str, Any]:
    return _block(_block(result_payload, "candidates"), WHISPER_KEY)


def _block(container: Mapping[str, object], key: str) -> dict[str, Any]:
    value = container.get(key)
    assert isinstance(value, dict), f"the {key!r} block is missing"
    return cast(dict[str, Any], value)


def _rows(block: Mapping[str, object], key: str = "per_clip") -> list[dict[str, Any]]:
    value = block.get(key)
    assert isinstance(value, list), f"the {key!r} list is missing"
    assert all(isinstance(row, dict) for row in value)
    return cast(list[dict[str, Any]], value)


def _clip_rows(candidate: Mapping[str, object], block_name: str) -> list[dict[str, Any]]:
    """The per-clip rows a candidate stores for one benchmark block."""
    return _rows(_block(candidate, "per_clip"), block_name)


def _token_count(unit: str, text: str) -> int:
    """Commit units of ``text``: characters for Chinese, space-separated words otherwise."""
    return len(text) if unit == "character" else len(text.split())


def _token_keys(unit: str, lang: str, text: str) -> list[str]:
    """Commit units of ``text`` without case or punctuation, as the buffer compares them."""
    tokens = list(text) if unit == "character" else text.split()
    return [normalize_text(token, lang) for token in tokens]


def _is_non_negative_number(value: object) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0.0
    )


def _installed(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


# --------------------------------------------------------------------------------------
# LocalAgreementBuffer
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "hypotheses", "expected"),
    [
        (
            "en",
            ["Good morning", "Good morning everyone", "Good morning everyone thanks"],
            ["", "Good morning", "Good morning everyone"],
        ),
        (
            "vi",
            ["Chào mọi", "Chào mọi người", "Chào mọi người chúng ta"],
            ["", "Chào mọi", "Chào mọi người"],
        ),
        ("zh", ["测试环", "测试环境今天", "测试环境今天下午"], ["", "测试环", "测试环境今天"]),
    ],
)
def test_local_agreement_commits_the_common_prefix_of_two_consecutive_decodes(
    lang: str, hypotheses: list[str], expected: list[str]
) -> None:
    buffer = bench.LocalAgreementBuffer(lang)
    assert [buffer.update(text) for text in hypotheses] == expected


def test_local_agreement_committed_prefix_never_shrinks() -> None:
    words = bench.LocalAgreementBuffer("en")
    words.update("we will deploy the API")
    assert words.update("we will deploy the API gateway") == "we will deploy the API"
    assert (
        words.update("we will deploy") == "we will deploy the API"
    )  # a retraction cannot un-commit
    assert words.update("something else entirely") == "we will deploy the API"
    assert words.committed_token_count == 5

    characters = bench.LocalAgreementBuffer("zh")
    characters.update("测试环境")
    assert characters.update("测试环境今天") == "测试环境"
    assert characters.update("测试") == "测试环境"


def test_local_agreement_flush_commits_the_tail_of_the_latest_hypothesis() -> None:
    words = bench.LocalAgreementBuffer("en")
    words.update("good morning")
    words.update("good morning everyone thanks")
    assert words.committed_text == "good morning"
    assert words.flush() == "good morning everyone thanks"

    characters = bench.LocalAgreementBuffer("zh")
    characters.update("测试")
    characters.update("测试环境今天")
    assert characters.committed_text == "测试"
    assert characters.flush() == "测试环境今天"


def test_local_agreement_ignores_letter_case_and_punctuation_around_tokens() -> None:
    buffer = bench.LocalAgreementBuffer("en")
    buffer.update("Hello, World")
    assert buffer.update("hello world!") == "hello world!"
    assert buffer.update("HELLO   WORLD?") == "hello world!"  # nothing new was agreed


@pytest.mark.parametrize("window", [1, 0, -2])
def test_local_agreement_rejects_a_window_below_two(window: int) -> None:
    with pytest.raises(ValueError, match="window must be at least 2"):
        bench.LocalAgreementBuffer("en", window=window)


def test_local_agreement_with_window_three_needs_three_agreeing_decodes() -> None:
    buffer = bench.LocalAgreementBuffer("en", window=3)
    buffer.update("a b c")
    assert buffer.update("a b c d") == ""
    assert buffer.update("a b c e") == "a b c"


@pytest.mark.parametrize(
    ("lang", "unit", "text", "count"),
    [
        ("zh", "character", "你好 世界", 4),
        ("zh-CN", "character", "你好", 2),
        ("vi", "word", "xin chào  bạn", 3),
        ("en", "word", "good morning", 2),
    ],
)
def test_local_agreement_reports_its_token_unit_and_count(
    lang: str, unit: str, text: str, count: int
) -> None:
    buffer = bench.LocalAgreementBuffer(lang)
    assert buffer.token_unit == unit
    assert buffer.token_count(text) == count


# --------------------------------------------------------------------------------------
# Technical glossary term hits
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["kubernetes", "KUBERNETES", "the Kubernetes cluster", "Kubernetes-native operator"]
)
def test_glossary_matches_kubernetes_case_insensitively(text: str) -> None:
    assert bench.count_term_hits(text)["Kubernetes"] is True


@pytest.mark.parametrize(
    "text",
    [
        "api gateway",
        "API Gateway",
        "API    GATEWAY",
        "cập nhật API gateway trước",
        "ＡＰＩ gateway",  # full-width Latin letters
    ],
)
def test_glossary_matches_api_gateway_case_insensitively(text: str) -> None:
    assert bench.count_term_hits(text)["API gateway"] is True


def test_glossary_matches_the_chinese_variant_of_api_gateway() -> None:
    assert bench.count_term_hits("完成API网关的升级") == {
        "Kubernetes": False,
        "API gateway": True,
        "SLA": False,
    }


@pytest.mark.parametrize("text", ["sla", "SLA", "hit the SLA,", "Sla: 99%"])
def test_glossary_matches_sla_case_insensitively(text: str) -> None:
    assert bench.count_term_hits(text)["SLA"] is True


@pytest.mark.parametrize(
    ("text", "absent_term"),
    [
        ("slate and slacks", "SLA"),
        ("the apis", "API gateway"),
        ("api gateways", "API gateway"),
        ("kubernetesless", "Kubernetes"),
        ("API gatewayy", "API gateway"),
        ("SLAS", "SLA"),
    ],
)
def test_glossary_does_not_match_inside_a_longer_word(text: str, absent_term: str) -> None:
    assert bench.count_term_hits(text)[absent_term] is False


def test_glossary_reports_every_term_in_one_text() -> None:
    assert bench.count_term_hits("Kubernetes API gateway SLA production") == {
        "Kubernetes": True,
        "API gateway": True,
        "SLA": True,
    }


# --------------------------------------------------------------------------------------
# Stress hallucination analyzer
# --------------------------------------------------------------------------------------

_STRESS_TEXTS = {
    "stress_01_silence": "Thank you.",
    "stress_02_hvac_hum": "   ",
    "stress_03_keyboard_clicks": "And I'll see you next time.",
    "stress_04_hold_chime": "",
    "stress_05_short_transient": "you",
    PAUSE_GAP_CLIP_ID: "Let's park that for now.",
}


def _stress_rows() -> list[dict[str, object]]:
    return [{"clip_id": clip_id, "emitted_text": text} for clip_id, text in _STRESS_TEXTS.items()]


def test_stress_analyzer_counts_phantom_outputs_on_the_no_speech_clips_only() -> None:
    assert bench.analyze_stress_hallucinations(_stress_rows()) == {
        "no_speech_clip_count": 5,
        "phantom_output_count": 3,
        "phantom_clip_ids": [
            "stress_01_silence",
            "stress_03_keyboard_clicks",
            "stress_05_short_transient",
        ],
        "phantom_rate": 0.6,
    }


def test_stress_analyzer_ignores_speech_on_the_pause_gap_control_clip() -> None:
    rows = _stress_rows()
    rows[0]["emitted_text"] = ""
    analysis = bench.analyze_stress_hallucinations(rows)
    assert analysis["phantom_output_count"] == 2
    assert PAUSE_GAP_CLIP_ID not in analysis["phantom_clip_ids"]


@pytest.mark.parametrize("text_key", ["emitted_text", "unguarded_text"])
def test_stress_analyzer_can_read_an_alternative_text_key(text_key: str) -> None:
    rows = _stress_rows()
    for row in rows:
        row[text_key] = "x" if row["clip_id"] == "stress_04_hold_chime" else ""
    analysis = bench.analyze_stress_hallucinations(rows, text_key=text_key)
    assert analysis["phantom_clip_ids"] == ["stress_04_hold_chime"]


def test_stress_analyzer_rejects_results_that_miss_a_no_speech_clip() -> None:
    rows = [row for row in _stress_rows() if row["clip_id"] != "stress_03_keyboard_clicks"]
    with pytest.raises(bench.BenchSchemaError, match="stress_03_keyboard_clicks"):
        bench.analyze_stress_hallucinations(rows)


# --------------------------------------------------------------------------------------
# Candidate B probe helpers (pure parsing)
# --------------------------------------------------------------------------------------

PYPI_WOULD_INSTALL = (
    "Would install Cython-3.3.2 huggingface_hub-0.36.2 qwen-asr-0.0.6 "
    "torch-2.15.0 transformers-4.57.6 urllib3-2.8.0"
)


def test_parse_would_install_reads_every_name_version_pair() -> None:
    assert bench.parse_would_install(PYPI_WOULD_INSTALL) == {
        "cython": "3.3.2",
        "huggingface-hub": "0.36.2",
        "qwen-asr": "0.0.6",
        "torch": "2.15.0",
        "transformers": "4.57.6",
        "urllib3": "2.8.0",
    }


def test_parse_would_install_returns_no_plan_for_an_empty_or_failed_output() -> None:
    assert bench.parse_would_install("") == {}
    assert bench.parse_would_install("ERROR: No matching distribution found") == {}


def test_find_replacements_lists_only_installed_packages_whose_version_would_change() -> None:
    installed = {
        "huggingface-hub": "2.7.0",
        "tokenizers": "0.23.3",
        "numpy": "2.5.5",
        "urllib3": "2.8.0",
    }
    planned = {
        "huggingface-hub": "0.36.2",
        "tokenizers": "0.22.2",
        "numpy": "2.5.5",
        "torch": "2.15.0",
        "urllib3": "2.8.0",
    }
    assert bench.find_replacements(planned, installed.get) == [
        {
            "name": "huggingface-hub",
            "installed": "2.7.0",
            "planned": "0.36.2",
            "direction": "downgrade",
        },
        {
            "name": "tokenizers",
            "installed": "0.23.3",
            "planned": "0.22.2",
            "direction": "downgrade",
        },
    ]


def test_find_replacements_reports_an_upgrade_and_ignores_a_local_version_suffix() -> None:
    installed = {"numpy": "2.5.5", "onnxruntime": "1.32.0+cpu"}
    assert bench.find_replacements({"numpy": "2.6.0", "onnxruntime": "1.32.0"}, installed.get) == [
        {"name": "numpy", "installed": "2.5.5", "planned": "2.6.0", "direction": "upgrade"}
    ]


def test_requirement_pin_drops_the_environment_marker() -> None:
    requires = [
        "transformers==4.57.6",
        'vllm==0.14.0; extra == "vllm"',
        'nvidia-cublas-cu13; platform_system == "Linux"',
    ]
    assert bench.requirement_pin(requires, "vllm") == "vllm==0.14.0"
    assert bench.requirement_pin(requires, "VLLM") == "vllm==0.14.0"
    assert bench.requirement_pin(requires, "flash-attn") == ""
    assert bench.pinned_version("vllm==0.14.0") == "0.14.0"
    assert bench.pinned_version("qwen-omni-utils") == ""


def test_requirements_txt_entries_reads_the_real_backend_requirements() -> None:
    entries = bench.requirements_txt_entries(REPO_ROOT / "backend" / "requirements.txt")
    assert entries["faster-whisper"].startswith("faster-whisper")
    assert entries["ctranslate2"].startswith("ctranslate2")
    assert entries["huggingface-hub"].startswith("huggingface-hub")
    assert entries["onnxruntime"].startswith("onnxruntime")
    assert "onnxruntime-gpu" not in entries  # comment lines never count as requirements


def _torch_json(filename: str | None, requires: Sequence[str]) -> dict[str, object]:
    urls = [] if filename is None else [{"filename": filename, "size": 126_700_000}]
    return {"urls": urls, "info": {"requires_dist": list(requires)}}


LINUX_ONLY_CUDA = [
    "filelock",
    "typing-extensions>=4.10.0",
    'nvidia-cudnn-cu13==9.26.0.51; platform_system == "Linux"',
    'triton~=3.9.0; platform_system == "Linux" and python_version < "3.16"',
]


def test_torch_wheel_facts_reports_a_cpu_only_windows_wheel() -> None:
    facts = bench.torch_wheel_facts(
        _torch_json("torch-2.15.0-cp312-cp312-win_amd64.whl", LINUX_ONLY_CUDA)
    )
    assert facts["wheel"] == "torch-2.15.0-cp312-cp312-win_amd64.whl"
    assert facts["size_bytes"] == 126_700_000
    assert facts["cuda_enabled"] is False
    assert facts["cuda_requirements_on_this_platform"] == []
    assert facts["cuda_requirements"] == LINUX_ONLY_CUDA[2:]


def test_torch_wheel_facts_sees_cuda_requirements_that_apply_on_windows() -> None:
    facts = bench.torch_wheel_facts(
        _torch_json(
            "torch-9.0-cp312-cp312-win_amd64.whl",
            ["nvidia-cudnn-cu13==9.26.0.51", 'cuda-bindings<14; platform_system == "Linux"'],
        )
    )
    assert facts["cuda_enabled"] is True
    assert facts["cuda_requirements_on_this_platform"] == ["nvidia-cudnn-cu13==9.26.0.51"]


def test_torch_wheel_facts_reports_no_wheel_for_another_python_or_platform() -> None:
    facts = bench.torch_wheel_facts(
        _torch_json("torch-2.15.0-cp313-cp313-win_amd64.whl", LINUX_ONLY_CUDA)
    )
    assert facts == {
        "wheel": None,
        "size_bytes": None,
        "cuda_requirements": [],
        "cuda_requirements_on_this_platform": [],
        "cuda_enabled": False,
    }


def test_pip_dry_run_never_installs_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def record(command: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(command), kwargs))
        return subprocess.CompletedProcess(
            list(command), 0, stdout="Collecting qwen-asr\n  Would install a-1 b-2\n", stderr=""
        )

    monkeypatch.setattr(bench.subprocess, "run", record)
    dry_run = bench._pip_dry_run()
    command, kwargs = calls[0]
    assert command == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--dry-run",
        "--only-binary=:all:",
        "qwen-asr",
    ]
    assert kwargs["check"] is False
    assert kwargs["timeout"] == bench.PIP_DRY_RUN_TIMEOUT_S
    assert dry_run["exit_code"] == 0
    assert dry_run["would_install_line"] == "Would install a-1 b-2"


def test_engine_decode_options_reads_the_defaults_of_the_installed_engine() -> None:
    import app

    app.register_cuda_dll_dirs()  # must run before faster_whisper imports ctranslate2
    import faster_whisper

    parameters = inspect.signature(faster_whisper.WhisperModel.transcribe).parameters
    defaults = bench.engine_decode_options(faster_whisper.WhisperModel.transcribe)
    assert defaults == {name: parameters[name].default for name in bench.ENGINE_OPTION_NAMES}
    assert defaults["temperature"][0] == 0.0  # the first decode pass is greedy
    assert defaults["word_timestamps"] is False
    assert defaults["hallucination_silence_threshold"] is None
    # The Work Order overrides these engine defaults explicitly.
    assert parameters["beam_size"].default == 5
    assert parameters["condition_on_previous_text"].default is True


def test_engine_decode_options_rejects_a_transcribe_without_the_expected_options() -> None:
    def transcribe(audio: object, beam_size: int = 5) -> None:
        raise AssertionError("the engine function is only inspected, never called")

    with pytest.raises(RuntimeError, match="log_prob_threshold"):
        bench.engine_decode_options(transcribe)


# --------------------------------------------------------------------------------------
# Aggregators (small inputs written here; none of this reaches the result file)
# --------------------------------------------------------------------------------------

REFERENCE = {"vi": "chào mọi người", "en": "good morning all", "zh": "测试环境今天更新"}
HYPOTHESIS = {"vi": "chào moi người", "en": "good morning", "zh": "测试环境今天"}
LANGUAGES = ("vi", "en", "zh")


def _scores(lang: str, hypothesis: str) -> dict[str, float | None]:
    return {
        "wer": None if lang == "zh" else round(compute_wer(REFERENCE[lang], hypothesis, lang), 4),
        "cer": round(compute_cer(REFERENCE[lang], hypothesis, lang), 4),
    }


def _clause_clips() -> list[dict[str, object]]:
    clips: list[dict[str, object]] = []
    for lang in LANGUAGES:
        for index in range(1, 9):
            short = index <= 4
            duration = 3.0 if short else 5.0
            decode_ms = 300.0 + 10.0 * index
            clips.append(
                {
                    "clip_id": f"{lang}_{index:02d}",
                    "source_lang": lang,
                    "style": "short_clause" if short else "balanced_sentence",
                    "duration_sec": duration,
                    "decode_ms": decode_ms,
                    "rtf": round(decode_ms / 1000.0 / duration, 4),
                    "hypothesis": REFERENCE[lang] if index % 2 else HYPOTHESIS[lang],
                    **_scores(lang, REFERENCE[lang] if index % 2 else HYPOTHESIS[lang]),
                }
            )
    return clips


def _tokens(lang: str, text: str) -> int:
    return len(text) if lang == "zh" else len(text.split())


def _streaming_clips() -> list[dict[str, object]]:
    clips: list[dict[str, object]] = []
    for lang in LANGUAGES:
        for index in range(1, 9):
            final = REFERENCE[lang] if index % 2 else HYPOTHESIS[lang]
            committed = final[:2] if lang == "zh" else final.split()[0]
            tail_ms = 300.0 + 10.0 * index
            clips.append(
                {
                    "clip_id": f"{lang}_{index:02d}",
                    "source_lang": lang,
                    "final_hypothesis": final,
                    "tail_commit_ms": tail_ms,
                    "committed_fraction_before_flush": _tokens(lang, committed)
                    / _tokens(lang, final),
                    "flush_revised_commit": False,
                    # the synthetic trace commits at step 2, one step before the final one
                    "committed_fraction_before_final_step": _tokens(lang, committed)
                    / _tokens(lang, final),
                    "first_commit_latency_ms": 960.0 + 12.0 * index,
                    **_scores(lang, final),
                    "step_trace": [
                        {
                            "step": 1,
                            "audio_ms": 480.0,
                            "decode_ms": 350.0 + index,
                            "committed_chars": 0,
                            "final": False,
                        },
                        {
                            "step": 2,
                            "audio_ms": 960.0,
                            "decode_ms": 360.0 + index,
                            "committed_chars": len(committed),
                            "final": False,
                        },
                        {
                            "step": 3,
                            "audio_ms": 2000.0,
                            "decode_ms": tail_ms,
                            "committed_chars": len(committed),
                            "final": True,
                        },
                    ],
                }
            )
    return clips


def _glossary_row(
    clip_id: str, lang: str, reference: str, baseline_text: str, prompted_text: str
) -> dict[str, object]:
    return {
        "clip_id": clip_id,
        "source_lang": lang,
        "reference": reference,
        "terms_expected": bench.count_term_hits(reference),
        "baseline": {
            "hypothesis": baseline_text,
            "decode_ms": 300.0,
            "term_hits": bench.count_term_hits(baseline_text),
            **_scores(lang, baseline_text),
        },
        "prompted": {
            "hypothesis": prompted_text,
            "decode_ms": 310.0,
            "term_hits": bench.count_term_hits(prompted_text),
            **_scores(lang, prompted_text),
        },
    }


GLOSSARY_ROWS = [
    _glossary_row(
        "vi_05",
        "vi",
        "cập nhật API gateway cluster Kubernetes",
        "cập nhật API Getaway cluster Kubernetes",
        "cập nhật API gateway cluster Kubernetes",
    ),
    _glossary_row(
        "en_05", "en", "the Kubernetes cluster", "the Kubernetes cluster", "the Kubernetes cluster"
    ),
    _glossary_row("en_06", "en", "hit the SLA", "hit the SLA", "hit the SLA"),
    _glossary_row("vi_04", "vi", "SLA của khách hàng", "SLA của khách hàng", "SLA của khách hàng"),
    _glossary_row("zh_05", "zh", "完成API网关的升级", "完成API网关的升级", "完成API网关的升级"),
]


def _resources(delta_mb: float = 1260.0, peak_mb: float = 1400.0) -> dict[str, object]:
    return bench.summarize_resources(
        ResourceSummary(
            samples=40,
            baseline_vram_mb=140.0,
            peak_vram_mb=peak_mb,
            delta_vram_mb=delta_mb,
            vram_budget_mb=bench.ASR_VRAM_BUDGET_MB,
            within_budget=delta_mb <= bench.ASR_VRAM_BUDGET_MB,
            avg_cpu_percent=20.0,
            peak_cpu_percent=90.0,
        ),
        "synthetic GPU name used only by validator tests",
    )


def _stress_block() -> dict[str, object]:
    per_clip = [
        {
            "clip_id": clip_id,
            "emitted_text": text,
            "phantom_output": bool(text.strip()),
            "avg_logprob": -0.4,
            "no_speech_prob": 0.0,
            "compression_ratio": 0.6,
        }
        for clip_id, text in _STRESS_TEXTS.items()
    ]
    return {
        "language_mode": "auto (language=None)",
        "per_clip": per_clip,
        **bench.analyze_stress_hallucinations(per_clip),
    }


def _synthetic_payload() -> dict[str, object]:
    """A structurally complete result built from the rows above (validator input only)."""
    clause = {"per_clip": _clause_clips(), **bench.summarize_clause_commit(_clause_clips())}
    streaming = {"per_clip": _streaming_clips(), **bench.summarize_streaming(_streaming_clips())}
    whisper_block: dict[str, object] = {
        "status": "ok",
        "model_repo": bench.FASTER_WHISPER_REPO,
        "model_revision": bench.FASTER_WHISPER_REVISION,
        "resources": _resources(),
        "clause_commit": clause,
        "streaming_local_agreement": streaming,
        "stress_clips": _stress_block(),
        "glossary_probe": {
            "per_clip": GLOSSARY_ROWS,
            **bench.summarize_glossary_probe(GLOSSARY_ROWS),
        },
    }
    return {
        "timestamp": "2026-12-12T14:30:00+07:00",
        "gpu": "synthetic GPU name used only by validator tests",
        "asr_vram_budget_mb": 1700.0,
        "system_vram_budget_mb": 4800.0,
        "manifest": "benchmarks/golden_manifest.json",
        "benchmark_script_sha256": "0" * 64,
        "candidates": {
            WHISPER_KEY: bench.hoist_per_clip(whisper_block, bench.PER_CLIP_BLOCKS),
            QWEN_KEY: {
                "status": "skipped_incompatible",
                "reason": "synthetic: no Windows vLLM wheel",
                "probe_evidence": "synthetic evidence",
            },
        },
        "comparison_summary": {"recommended_candidate": WHISPER_KEY, "rationale": "synthetic"},
    }


def _whisper_block(payload: dict[str, object]) -> dict[str, Any]:
    return _block(_block(payload, "candidates"), WHISPER_KEY)


def test_summarize_clause_commit_aggregates_by_language_and_style() -> None:
    clause = bench.summarize_clause_commit(_clause_clips())
    assert clause["clip_count"] == 24
    assert clause["vi_mean_wer"] == pytest.approx(
        compute_wer(REFERENCE["vi"], HYPOTHESIS["vi"], "vi") / 2, abs=1e-4
    )
    assert clause["en_mean_wer"] == pytest.approx(
        compute_wer(REFERENCE["en"], HYPOTHESIS["en"], "en") / 2, abs=1e-4
    )
    assert clause["zh_mean_cer"] == pytest.approx(
        compute_cer(REFERENCE["zh"], HYPOTHESIS["zh"], "zh") / 2, abs=1e-4
    )
    assert clause["short_clause_latency"] == asdict(
        compute_percentiles([310.0, 320.0, 330.0, 340.0] * 3)
    )
    assert clause["balanced_sentence_latency"] == asdict(
        compute_percentiles([350.0, 360.0, 370.0, 380.0] * 3)
    )
    all_decodes = [float(row["decode_ms"]) for row in _clause_clips()]
    assert clause["overall_latency"] == asdict(compute_percentiles(all_decodes))
    assert set(clause["latency_by_language"]) == set(LANGUAGES)
    assert clause["mean_rtf"] == pytest.approx(
        statistics.fmean([float(row["rtf"]) for row in _clause_clips()]), abs=1e-4
    )


def test_summarize_clause_commit_rejects_incomplete_clip_sets() -> None:
    clips = _clause_clips()
    with pytest.raises(bench.BenchSchemaError, match="no zh clip"):
        bench.summarize_clause_commit([clip for clip in clips if clip["source_lang"] != "zh"])
    with pytest.raises(bench.BenchSchemaError, match="short clauses and balanced"):
        bench.summarize_clause_commit(
            [clip for clip in clips if clip["style"] != "balanced_sentence"]
        )


def test_summarize_streaming_reports_tail_commit_cost_sla_flags_and_committed_share() -> None:
    clips = _streaming_clips()
    summary = bench.summarize_streaming(clips)
    tails = [float(row["tail_commit_ms"]) for row in clips]
    partial = [
        float(step["decode_ms"])
        for row in clips
        for step in cast(list[dict[str, object]], row["step_trace"])
        if step["final"] is False
    ]
    assert (summary["step_ms"], summary["agreement_window"], summary["clip_count"]) == (480, 2, 24)
    assert summary["tail_commit_latency"] == asdict(compute_percentiles(tails))
    assert summary["partial_step_latency"] == asdict(compute_percentiles(partial))
    assert summary["first_partial_step_ms"] == round(statistics.median(partial), 2)
    assert summary["tail_commit_sla_ms"] == 300.0
    assert summary["tail_commit_p50_within_sla"] is False  # every synthetic tail is 310..380 ms
    assert summary["tail_commit_p95_within_sla"] is False
    assert summary["first_commit_latency"]["count"] == 24
    assert summary["flush_revised_commit_count"] == 0
    assert summary["mean_committed_fraction_before_flush"] == pytest.approx(
        statistics.fmean([float(row["committed_fraction_before_flush"]) for row in clips]),
        abs=1e-4,
    )
    assert summary["mean_committed_fraction_before_final_step"] == pytest.approx(
        statistics.fmean([float(row["committed_fraction_before_final_step"]) for row in clips]),
        abs=1e-4,
    )
    assert summary["streaming_vi_wer"] == pytest.approx(
        compute_wer(REFERENCE["vi"], HYPOTHESIS["vi"], "vi") / 2, abs=1e-4
    )
    assert summary["streaming_zh_cer"] == pytest.approx(
        compute_cer(REFERENCE["zh"], HYPOTHESIS["zh"], "zh") / 2, abs=1e-4
    )


def test_summarize_streaming_counts_revised_commits_and_missing_first_commits() -> None:
    clips = _streaming_clips()
    clips[0]["flush_revised_commit"] = True
    clips[5]["flush_revised_commit"] = True
    clips[7]["first_commit_latency_ms"] = None
    summary = bench.summarize_streaming(clips)
    assert summary["flush_revised_commit_count"] == 2
    assert summary["first_commit_latency"]["count"] == 23


def test_summarize_glossary_probe_computes_the_exact_term_hit_rates() -> None:
    summary = bench.summarize_glossary_probe(GLOSSARY_ROWS)
    assert (summary["term_opportunities"], summary["clip_count"]) == (6, 5)
    assert (summary["term_hits_before"], summary["term_hits_after"]) == (5, 6)
    assert (summary["term_hit_rate_before"], summary["term_hit_rate_after"]) == (0.8333, 1.0)
    assert summary["initial_prompt"] == "Kubernetes, API gateway, SLA, production"
    assert summary["hotwords"] == "Kubernetes API gateway SLA production"
    assert summary["terms"] == ["Kubernetes", "API gateway", "SLA"]
    assert set(summary["wer_by_language"]["prompted"]) == {"vi", "en"}  # Chinese has no WER
    assert set(summary["cer_by_language"]["prompted"]) == set(LANGUAGES)


def test_summarize_glossary_probe_rejects_a_probe_without_any_expected_term() -> None:
    rows = [dict(row, terms_expected={}) for row in GLOSSARY_ROWS]
    with pytest.raises(bench.BenchSchemaError, match="no clip that contains a glossary term"):
        bench.summarize_glossary_probe(rows)


def test_summarize_resources_compares_against_the_asr_and_the_system_ceiling() -> None:
    inside = _resources()
    assert inside["within_asr_budget"] is True
    assert inside["within_system_budget"] is True
    assert inside["asr_vram_budget_mb"] == 1700.0
    assert inside["system_vram_budget_mb"] == 4800.0
    assert inside["sample_interval_s"] == bench.SAMPLE_INTERVAL_S
    assert _resources(delta_mb=1700.0)["within_asr_budget"] is True  # the ceiling itself is allowed
    assert _resources(delta_mb=1700.5, peak_mb=2000.0)["within_asr_budget"] is False
    assert _resources(delta_mb=1700.0, peak_mb=4800.5)["within_system_budget"] is False


def test_comparison_summary_names_the_measured_candidate_and_the_skipped_one() -> None:
    summary = bench.build_comparison_summary(_block(_synthetic_payload(), "candidates"))
    assert summary["recommended_candidate"] == WHISPER_KEY
    assert "above the 300 ms ASR stage SLA at p95" in summary["rationale"]
    assert "synthetic: no Windows vLLM wheel" in summary["rationale"]


def test_comparison_summary_recommends_nothing_when_candidate_a_did_not_complete() -> None:
    summary = bench.build_comparison_summary(
        {
            WHISPER_KEY: {"status": "oom", "reason": "CUDA out of memory"},
            QWEN_KEY: {"status": "skipped_incompatible", "reason": "x"},
        }
    )
    assert summary["recommended_candidate"] == "none"
    assert "'oom'" in summary["rationale"]


# --------------------------------------------------------------------------------------
# Schema and sanity validator
# --------------------------------------------------------------------------------------


def test_schema_validation_accepts_a_complete_consistent_result() -> None:
    bench.validate_benchmark_results(_synthetic_payload())  # raises nothing


def test_schema_validation_checks_a_single_candidate_result_only_when_asked_to() -> None:
    payload = _synthetic_payload()
    del _block(payload, "candidates")[QWEN_KEY]
    bench.validate_benchmark_results(payload, require_all=False)  # raises nothing
    with pytest.raises(bench.BenchSchemaError, match="candidates is missing"):
        bench.validate_benchmark_results(payload)


def test_schema_validation_accepts_a_measured_candidate_b() -> None:
    payload = _synthetic_payload()
    whisper_block = _whisper_block(payload)
    _block(payload, "candidates")[QWEN_KEY] = {
        "status": "ok",
        "model_repo": bench.QWEN_REPO,
        "model_revision": "5eb144179a02acc5e5ba31e748d22b0cf3e303b0",
        "resources": _resources(delta_mb=900.0, peak_mb=1040.0),
        "clause_commit": whisper_block["clause_commit"],
        "stress_clips": whisper_block["stress_clips"],
        "per_clip": {
            "clause_commit": _clip_rows(whisper_block, "clause_commit"),
            "stress_clips": _clip_rows(whisper_block, "stress_clips"),
        },
    }
    bench.validate_benchmark_results(payload)  # raises nothing


def test_hoist_per_clip_keeps_aggregates_and_moves_the_rows_to_one_key() -> None:
    nested: dict[str, object] = {
        "status": "ok",
        "clause_commit": {"per_clip": [{"clip_id": "vi_01"}], "vi_mean_wer": 0.1},
        "stress_clips": {"per_clip": [{"clip_id": "stress_01_silence"}], "phantom_rate": 0.2},
    }
    hoisted = bench.hoist_per_clip(nested, ("clause_commit", "stress_clips"))
    assert hoisted == {
        "status": "ok",
        "clause_commit": {"vi_mean_wer": 0.1},
        "stress_clips": {"phantom_rate": 0.2},
        "per_clip": {
            "clause_commit": [{"clip_id": "vi_01"}],
            "stress_clips": [{"clip_id": "stress_01_silence"}],
        },
    }
    assert "per_clip" in _block(nested, "clause_commit")  # the input is not mutated


def _nan_wer(payload: dict[str, object]) -> None:
    _block(_whisper_block(payload), "clause_commit")["vi_mean_wer"] = math.nan


def _drop_candidate_b(payload: dict[str, object]) -> None:
    del _block(payload, "candidates")[QWEN_KEY]


def _break_candidate_a(payload: dict[str, object]) -> None:
    _whisper_block(payload)["status"] = "oom"


def _zero_vram_delta(payload: dict[str, object]) -> None:
    _block(_whisper_block(payload), "resources")["delta_vram_mb"] = 0.0


def _numeric_chinese_wer(payload: dict[str, object]) -> None:
    rows = _clip_rows(_whisper_block(payload), "clause_commit")
    assert rows[16]["source_lang"] == "zh"
    rows[16]["wer"] = 0.75


def _wrong_phantom_count(payload: dict[str, object]) -> None:
    _block(_whisper_block(payload), "stress_clips")["phantom_output_count"] = 5


def _wrong_sla_flag(payload: dict[str, object]) -> None:
    _block(_whisper_block(payload), "streaming_local_agreement")["tail_commit_p95_within_sla"] = (
        True
    )


def _short_revision(payload: dict[str, object]) -> None:
    _whisper_block(payload)["model_revision"] = "main"


def _short_clip_list(payload: dict[str, object]) -> None:
    del _clip_rows(_whisper_block(payload), "clause_commit")[0]


def _empty_candidate_b_reason(payload: dict[str, object]) -> None:
    _block(payload, "candidates")[QWEN_KEY]["reason"] = "   "


def _bad_fingerprint(payload: dict[str, object]) -> None:
    payload["benchmark_script_sha256"] = "not-a-digest"


def _drop_top_level_key(payload: dict[str, object]) -> None:
    del payload["system_vram_budget_mb"]


def _unknown_candidate_b_status(payload: dict[str, object]) -> None:
    _block(payload, "candidates")[QWEN_KEY]["status"] = "maybe"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_nan_wer, "vi_mean_wer"),
        (_drop_candidate_b, "candidates is missing"),
        (_break_candidate_a, "expected 'ok'"),
        (_zero_vram_delta, "real NVML peak"),
        (_numeric_chinese_wer, "scored by CER"),
        (_wrong_phantom_count, "phantom_output_count"),
        (_wrong_sla_flag, "tail_commit_p95_within_sla"),
        (_short_revision, "40-hex commit SHA"),
        (_short_clip_list, "24 distinct speech clips"),
        (_empty_candidate_b_reason, "non-empty, factual text"),
        (_bad_fingerprint, "64-hex digest"),
        (_drop_top_level_key, "Missing top-level key"),
        (_unknown_candidate_b_status, "'ok' or 'skipped_incompatible'"),
    ],
)
def test_schema_validation_rejects_broken_results(
    mutate: Callable[[dict[str, object]], None], message: str
) -> None:
    payload = _synthetic_payload()
    mutate(payload)
    with pytest.raises(bench.BenchSchemaError, match=message):
        bench.validate_benchmark_results(payload)


# --------------------------------------------------------------------------------------
# Process isolation guard rails (real child processes, no GPU)
# --------------------------------------------------------------------------------------


def test_build_worker_command_relaunches_the_script_for_one_candidate(tmp_path: Path) -> None:
    worker_output = tmp_path / "faster-whisper.worker.json"
    assert bench.build_worker_command("faster-whisper", MANIFEST_PATH, worker_output) == [
        sys.executable,
        "-u",
        str(SCRIPT_PATH),
        "--worker",
        "--candidate",
        "faster-whisper",
        "--manifest",
        str(MANIFEST_PATH),
        "--worker-output",
        str(worker_output),
    ]


def test_worker_environment_points_hf_home_into_the_models_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HF_HOME", raising=False)
    assert bench.worker_environment()["HF_HOME"] == str(REPO_ROOT / "models" / "hf-cache")


def test_worker_environment_keeps_an_hf_home_the_caller_already_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HF_HOME", r"D:\BTL\models\hf-cache-custom")
    assert bench.worker_environment()["HF_HOME"] == r"D:\BTL\models\hf-cache-custom"


class _TelemetryReading:
    def __init__(self, vram_used_mb: float) -> None:
        self.vram_used_mb = vram_used_mb


class _DrainingCollector:
    """Test double: each poll reads 50 MB less, down to ``floor_mb``."""

    def __init__(self, start_mb: float, floor_mb: float) -> None:
        self.used_mb = start_mb
        self.floor_mb = floor_mb
        self.polls = 0

    def snapshot(self) -> _TelemetryReading:
        self.polls += 1
        self.used_mb = max(self.floor_mb, self.used_mb - 50.0)
        return _TelemetryReading(self.used_mb)


def test_wait_for_vram_release_polls_until_the_gpu_hands_the_memory_back() -> None:
    collector = _DrainingCollector(start_mb=300.0, floor_mb=100.0)
    settled_mb, released = bench.wait_for_vram_release(collector, 100.0, timeout_s=5.0)
    assert (settled_mb, released) == (100.0, True)
    assert collector.polls == 4  # 250, 200, 150, 100 MB


def test_wait_for_vram_release_tolerates_a_small_residual_above_the_baseline() -> None:
    collector = _DrainingCollector(start_mb=210.0, floor_mb=110.0)
    settled_mb, released = bench.wait_for_vram_release(collector, 100.0, timeout_s=5.0)
    assert (settled_mb, released) == (110.0, True)
    assert collector.polls == 2  # stops as soon as the reading is within the tolerance


def test_wait_for_vram_release_gives_up_when_the_memory_stays_allocated() -> None:
    class _StuckCollector:
        def snapshot(self) -> _TelemetryReading:
            return _TelemetryReading(900.0)

    started = time.perf_counter()
    settled_mb, released = bench.wait_for_vram_release(_StuckCollector(), 143.0, timeout_s=0.3)
    assert (settled_mb, released) == (900.0, False)
    assert time.perf_counter() - started >= 0.3


def test_worker_watchdog_kills_a_hung_child_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench, "WORKER_TIMEOUT_S", 1.0)
    started = time.perf_counter()
    outcome = bench._run_worker_process(
        [sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), "hung"
    )
    assert outcome.timed_out is True
    assert outcome.exit_code != 0
    assert time.perf_counter() - started < 30.0


def test_worker_result_is_read_from_the_file_the_child_wrote(tmp_path: Path) -> None:
    worker_output = tmp_path / "qwen3-asr.worker.json"
    worker_output.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    outcome = bench.WorkerProcessOutcome(exit_code=0, timed_out=False, wall_ms=1.0, log_lines=1)
    assert bench._read_worker_result(worker_output, outcome) == {"status": "ok"}


def test_missing_worker_result_reports_a_timeout_or_an_error(tmp_path: Path) -> None:
    missing = tmp_path / "faster-whisper.worker.json"
    timed_out = bench.WorkerProcessOutcome(exit_code=1, timed_out=True, wall_ms=1.0, log_lines=0)
    assert bench._read_worker_result(missing, timed_out)["status"] == "timeout"
    crashed = bench.WorkerProcessOutcome(exit_code=3, timed_out=False, wall_ms=1.0, log_lines=0)
    result = bench._read_worker_result(missing, crashed)
    assert result["status"] == "error"
    assert result["reason"] == "worker exited with 3 without a result file"


def test_run_worker_records_an_oom_status_instead_of_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-cache"))

    def run_out_of_memory(clips: Sequence[GoldenClip]) -> dict[str, object]:
        raise RuntimeError("CUDA failed with error out of memory")

    monkeypatch.setattr(bench, "run_faster_whisper_worker", run_out_of_memory)
    worker_output = tmp_path / "faster-whisper.worker.json"
    assert bench.run_worker("faster-whisper", MANIFEST_PATH, worker_output) == 1
    result = json.loads(worker_output.read_text(encoding="utf-8"))
    assert result["status"] == "oom"
    assert "out of memory" in result["reason"]


def test_run_worker_records_an_error_status_for_other_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-cache"))

    def blow_up(clips: Sequence[GoldenClip]) -> dict[str, object]:
        raise ValueError("bad manifest")

    monkeypatch.setattr(bench, "run_faster_whisper_worker", blow_up)
    worker_output = tmp_path / "faster-whisper.worker.json"
    assert bench.run_worker("faster-whisper", MANIFEST_PATH, worker_output) == 1
    assert json.loads(worker_output.read_text(encoding="utf-8")) == {
        "status": "error",
        "reason": "ValueError: bad manifest",
    }


def test_run_worker_treats_a_skipped_candidate_as_a_clean_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-cache"))

    def probe() -> dict[str, object]:
        return {"status": "skipped_incompatible", "reason": "r", "probe_evidence": "e"}

    monkeypatch.setattr(bench, "run_qwen3_asr_probe", probe)
    worker_output = tmp_path / "qwen3-asr.worker.json"
    assert bench.run_worker("qwen3-asr", MANIFEST_PATH, worker_output) == 0
    assert json.loads(worker_output.read_text(encoding="utf-8"))["status"] == "skipped_incompatible"


# --------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------


def _run_script(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


def test_cli_help_runs_in_a_fresh_interpreter() -> None:
    completed = _run_script("--help")
    assert completed.returncode == 0, completed.stderr
    for option in ("--candidate", "--manifest", "--output", "--worker"):
        assert option in completed.stdout
    for candidate in bench.CANDIDATE_ORDER:
        assert candidate in completed.stdout


def test_cli_rejects_a_worker_that_is_asked_to_run_every_candidate(tmp_path: Path) -> None:
    completed = _run_script(
        "--worker", "--candidate", "all", "--worker-output", str(tmp_path / "worker.json")
    )
    assert completed.returncode == 2
    assert "--worker needs a single --candidate" in completed.stderr


def test_importing_the_parent_script_does_not_load_the_gpu_stack() -> None:
    """The parent never imports the engines: each candidate only lives in its own child."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import benchmarks.bench_asr; "
        f"print(sorted(name for name in sys.modules if name in {GPU_STACK_MODULES!r}))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code, str(REPO_ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"


def _cli_payload(candidate_a_status: str) -> dict[str, object]:
    """A complete synthetic result whose Candidate A carries ``candidate_a_status``."""
    payload = _synthetic_payload()
    if candidate_a_status != "ok":
        _block(payload, "candidates")[WHISPER_KEY] = {
            "status": candidate_a_status,
            "reason": "synthetic failure",
        }
    return payload


def test_cli_returns_non_zero_when_a_candidate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(candidate: str, manifest: Path, output: Path) -> dict[str, object]:
        return _cli_payload("oom")

    monkeypatch.setattr(bench, "run_benchmark", failed)
    assert bench.main(["--candidate", "all", "--output", str(tmp_path / "result.json")]) == 1


def test_cli_returns_non_zero_when_the_result_fails_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def invalid(candidate: str, manifest: Path, output: Path) -> dict[str, object]:
        raise bench.BenchSchemaError("candidates is missing 'qwen3_asr_0_6b'")

    monkeypatch.setattr(bench, "run_benchmark", invalid)
    assert bench.main(["--candidate", "all", "--output", str(tmp_path / "result.json")]) == 1


def test_cli_returns_zero_when_every_candidate_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def completed(candidate: str, manifest: Path, output: Path) -> dict[str, object]:
        return _cli_payload("ok")

    monkeypatch.setattr(bench, "run_benchmark", completed)
    assert bench.main(["--candidate", "all", "--output", str(tmp_path / "result.json")]) == 0


# --------------------------------------------------------------------------------------
# The real benchmarks/asr_benchmark.json
# --------------------------------------------------------------------------------------


def test_real_result_file_is_ascii_json_with_the_top_level_schema(
    result_payload: dict[str, Any],
) -> None:
    raw = RESULT_PATH.read_bytes()
    assert raw.isascii()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    assert result_payload == json.loads(raw)
    for key in bench.TOP_LEVEL_KEYS:
        assert key in result_payload
    assert result_payload["asr_vram_budget_mb"] == 1700.0
    assert result_payload["system_vram_budget_mb"] == 4800.0
    assert result_payload["manifest"] == "benchmarks/golden_manifest.json"
    assert "3050" in result_payload["gpu"]
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}", result_payload["timestamp"]
    )


def test_real_result_was_written_by_the_script_that_is_on_disk(
    result_payload: dict[str, Any],
) -> None:
    """The recorded numbers belong to exactly this version of ``bench_asr.py``."""
    fingerprint = hashlib.sha256(
        SCRIPT_PATH.read_text(encoding="utf-8").encode("utf-8")
    ).hexdigest()
    assert result_payload["benchmark_script_sha256"] == fingerprint


def test_real_result_passes_the_full_schema_validation(result_payload: dict[str, Any]) -> None:
    bench.validate_benchmark_results(result_payload)  # raises nothing


def test_real_aggregate_blocks_stay_concise_for_the_summary_command(
    result_payload: dict[str, Any], whisper: dict[str, Any]
) -> None:
    """Each block holds aggregates only; the rows live under the candidate's ``per_clip``."""
    for name in bench.PER_CLIP_BLOCKS:
        assert "per_clip" not in _block(whisper, name)
        assert _clip_rows(whisper, name)
    assert set(_block(whisper, "per_clip")) == set(bench.PER_CLIP_BLOCKS)
    qwen = _block(_block(result_payload, "candidates"), QWEN_KEY)
    if qwen["status"] == "skipped_incompatible":
        assert "per_clip" not in qwen


def test_real_faster_whisper_ran_on_cuda_inside_an_isolated_subprocess(
    whisper: dict[str, Any],
) -> None:
    assert whisper["status"] == "ok"
    assert whisper["engine"] == "faster-whisper"
    assert (whisper["device"], whisper["compute_type"]) == ("cuda", "int8")
    assert whisper["model_repo"] == bench.FASTER_WHISPER_REPO
    assert whisper["model_revision"] == bench.FASTER_WHISPER_REVISION
    assert whisper["model_sha256_verified"] is True
    model_bin = next(item for item in whisper["model_files"] if item["name"] == "model.bin")
    assert model_bin["sha256"] == bench.FASTER_WHISPER_MODEL_SHA256
    options = whisper["decode_options"]
    assert (options["beam_size"], options["vad_filter"]) == (1, False)
    assert options["condition_on_previous_text"] is False
    assert options["temperature"][0] == 0.0
    assert whisper["warmup_clip_ids"] == ["en_01", "vi_01"]
    assert whisper["streaming_step_ms"] == 480
    assert _is_non_negative_number(whisper["load_time_ms"])
    assert whisper["engine_version"] and whisper["ctranslate2_version"]
    isolation = _block(whisper, "process_isolation")
    assert isolation["isolated_subprocess"] is True
    assert isolation["exit_code"] == 0
    assert isolation["timed_out"] is False
    assert isolation["returned_to_baseline"] is True


def test_real_clause_commit_covers_exactly_the_24_manifest_speech_clips(
    whisper: dict[str, Any], golden_clips: list[GoldenClip]
) -> None:
    speech = {clip.clip_id: clip for clip in golden_clips if clip.category == "speech"}
    clause = _block(whisper, "clause_commit")
    rows = _clip_rows(whisper, "clause_commit")
    assert len(rows) == 24
    assert {row["clip_id"] for row in rows} == set(speech)
    for row in rows:
        clip = speech[row["clip_id"]]
        assert (row["source_lang"], row["style"]) == (clip.source_lang, clip.style)
        assert row["duration_sec"] == clip.duration_sec
        assert row["reference"] == clip.text
        assert row["hypothesis"].strip()
        assert _is_non_negative_number(row["decode_ms"])
        assert row["rtf"] == pytest.approx(
            row["decode_ms"] / 1000.0 / row["duration_sec"], abs=1e-4
        )
        assert _is_non_negative_number(row["cer"])
        if clip.source_lang == "zh":
            assert row["wer"] is None
        else:
            assert _is_non_negative_number(row["wer"])
        for key in ("avg_logprob", "no_speech_prob", "compression_ratio"):
            assert isinstance(row[key], int | float) and math.isfinite(row[key])
    for key in ("vi_mean_wer", "en_mean_wer", "zh_mean_cer", "mean_rtf"):
        assert _is_non_negative_number(clause[key])
    assert clause["short_clause_latency"]["count"] == 12
    assert clause["balanced_sentence_latency"]["count"] == 12
    assert clause["overall_latency"]["count"] == 24


def test_real_clause_scores_recompute_from_the_stored_texts(whisper: dict[str, Any]) -> None:
    for row in _clip_rows(whisper, "clause_commit"):
        lang = row["source_lang"]
        assert row["cer"] == pytest.approx(
            compute_cer(row["reference"], row["hypothesis"], lang), abs=1e-4
        )
        if lang != "zh":
            assert row["wer"] == pytest.approx(
                compute_wer(row["reference"], row["hypothesis"], lang), abs=1e-4
            )


def test_real_latency_aggregates_recompute_from_the_per_clip_decodes(
    whisper: dict[str, Any],
) -> None:
    clause = _block(whisper, "clause_commit")
    rows = _clip_rows(whisper, "clause_commit")
    groups = {
        "short_clause_latency": [row for row in rows if row["style"] == "short_clause"],
        "balanced_sentence_latency": [row for row in rows if row["style"] == "balanced_sentence"],
        "overall_latency": rows,
    }
    for key, group in groups.items():
        assert clause[key] == asdict(compute_percentiles([row["decode_ms"] for row in group]))
    for lang in LANGUAGES:
        group = [row for row in rows if row["source_lang"] == lang]
        assert clause["latency_by_language"][lang] == asdict(
            compute_percentiles([row["decode_ms"] for row in group])
        )
        scored = [row["cer"] if lang == "zh" else row["wer"] for row in group]
        mean_key = "zh_mean_cer" if lang == "zh" else f"{lang}_mean_wer"
        assert clause[mean_key] == pytest.approx(statistics.fmean(scored), abs=1e-4)
    assert clause["mean_rtf"] == pytest.approx(
        statistics.fmean([row["rtf"] for row in rows]), abs=1e-4
    )


def test_real_vram_peak_is_an_nvml_reading_inside_both_budgets(
    result_payload: dict[str, Any], whisper: dict[str, Any]
) -> None:
    resources = _block(whisper, "resources")
    assert resources["gpu_name"] == result_payload["gpu"]
    assert isinstance(resources["samples"], int) and resources["samples"] >= 1
    assert 0.0 < resources["baseline_vram_mb"] < resources["peak_vram_mb"]
    assert resources["delta_vram_mb"] == pytest.approx(
        resources["peak_vram_mb"] - resources["baseline_vram_mb"], abs=0.01
    )
    assert resources["asr_vram_budget_mb"] == bench.ASR_VRAM_BUDGET_MB
    assert resources["system_vram_budget_mb"] == bench.SYSTEM_VRAM_BUDGET_MB
    assert resources["sample_interval_s"] == bench.SAMPLE_INTERVAL_S
    assert resources["within_asr_budget"] is True
    assert resources["within_system_budget"] is True
    assert resources["delta_vram_mb"] <= bench.ASR_VRAM_BUDGET_MB
    assert resources["peak_vram_mb"] <= bench.SYSTEM_VRAM_BUDGET_MB
    for key in ("avg_cpu_percent", "peak_cpu_percent"):
        assert _is_non_negative_number(resources[key])
    isolation = _block(whisper, "process_isolation")
    assert abs(isolation["parent_baseline_vram_mb"] - resources["baseline_vram_mb"]) <= (
        bench.GPU_RELEASE_TOLERANCE_MB
    )
    assert (
        isolation["settled_vram_mb"]
        <= isolation["parent_baseline_vram_mb"] + bench.GPU_RELEASE_TOLERANCE_MB
    )


def test_real_streaming_trace_grows_monotonically_and_ends_with_one_tail_commit(
    whisper: dict[str, Any], golden_clips: list[GoldenClip]
) -> None:
    streaming = _block(whisper, "streaming_local_agreement")
    assert (streaming["step_ms"], streaming["agreement_window"], streaming["clip_count"]) == (
        480,
        2,
        24,
    )
    speech = {clip.clip_id: clip for clip in golden_clips if clip.category == "speech"}
    partial_decodes: list[float] = []
    tails: list[float] = []
    for row in _clip_rows(whisper, "streaming_local_agreement"):
        pcm, _ = load_wav_pcm16(speech[row["clip_id"]].wav_path)
        trace = _rows(row, "step_trace")
        assert row["step_count"] == math.ceil(pcm.size / bench.STREAM_STEP_SAMPLES) == len(trace)
        assert [step["step"] for step in trace] == list(range(1, len(trace) + 1))
        finals = [step for step in trace if step["final"] is True]
        assert len(finals) == 1
        assert trace[-1] is finals[0]
        assert finals[0]["audio_ms"] == pytest.approx(
            pcm.size * 1000.0 / GOLDEN_SAMPLERATE_HZ, abs=0.11
        )
        committed = [step["committed_chars"] for step in trace]
        assert committed == sorted(committed)
        assert row["tail_commit_ms"] == trace[-1]["decode_ms"]
        assert 0.0 <= row["committed_fraction_before_flush"] <= 1.0
        assert row["flush_revised_commit"] == (
            not row["final_hypothesis"].startswith(row["committed_text_before_flush"])
        )
        assert row["committed_tokens_before_flush"] == _token_count(
            row["token_unit"], row["committed_text_before_flush"]
        )
        assert row["final_token_count"] == _token_count(row["token_unit"], row["final_hypothesis"])
        # What was stable before the end-of-audio decode is exactly what the trace shows.
        stable_text = row["committed_text_before_final_step"]
        assert trace[-2]["committed_chars"] == len(stable_text)
        assert row["committed_tokens_before_final_step"] == _token_count(
            row["token_unit"], stable_text
        )
        assert 0.0 <= row["committed_fraction_before_final_step"] <= 1.0
        # The committed prefix never shrinks: the text agreed at the final step still starts
        # with every token that was stable before it (a token's surface punctuation may be
        # refined by a later decode, so tokens are compared the way the buffer compares them).
        stable_keys = _token_keys(
            row["token_unit"], row["source_lang"], row["committed_text_before_final_step"]
        )
        flush_keys = _token_keys(
            row["token_unit"], row["source_lang"], row["committed_text_before_flush"]
        )
        assert flush_keys[: len(stable_keys)] == stable_keys
        partial_decodes.extend(step["decode_ms"] for step in trace[:-1])
        tails.append(row["tail_commit_ms"])
    assert streaming["first_partial_step_ms"] == round(statistics.median(partial_decodes), 2)
    assert streaming["partial_step_latency"] == asdict(compute_percentiles(partial_decodes))
    assert streaming["tail_commit_latency"] == asdict(compute_percentiles(tails))
    assert streaming["tail_commit_sla_ms"] == bench.TAIL_COMMIT_SLA_MS
    tail_p95 = streaming["tail_commit_latency"]["p95_ms"]
    assert streaming["tail_commit_p95_within_sla"] is (tail_p95 <= bench.TAIL_COMMIT_SLA_MS)
    for key in (
        "mean_committed_fraction_before_flush",
        "mean_committed_fraction_before_final_step",
        "streaming_vi_wer",
        "streaming_en_wer",
        "streaming_zh_cer",
    ):
        assert _is_non_negative_number(streaming[key])
    assert streaming["mean_committed_fraction_before_final_step"] == pytest.approx(
        statistics.fmean(
            [
                row["committed_fraction_before_final_step"]
                for row in _clip_rows(whisper, "streaming_local_agreement")
            ]
        ),
        abs=1e-4,
    )
    assert streaming["flush_revised_commit_count"] == sum(
        1
        for row in _clip_rows(whisper, "streaming_local_agreement")
        if row["flush_revised_commit"] is True
    )


def test_real_stress_probe_covers_the_six_manifest_stress_clips(
    whisper: dict[str, Any], golden_clips: list[GoldenClip]
) -> None:
    stress_ids = {clip.clip_id for clip in golden_clips if clip.category == "stress"}
    stress = _block(whisper, "stress_clips")
    rows = _clip_rows(whisper, "stress_clips")
    assert {row["clip_id"] for row in rows} == stress_ids
    assert set(bench.PHANTOM_CLIP_IDS) | {PAUSE_GAP_CLIP_ID} == stress_ids
    for row in rows:
        assert isinstance(row["emitted_text"], str)
        assert row["phantom_output"] is bool(row["emitted_text"].strip())
        assert _is_non_negative_number(row["decode_ms"])
        for key in ("avg_logprob", "no_speech_prob", "compression_ratio"):
            value = row[key]
            assert value is None or (isinstance(value, int | float) and math.isfinite(value))
        assert isinstance(row["unguarded_text"], str)
        unguarded = _block(row, "unguarded")
        assert unguarded["phantom_output"] is bool(row["unguarded_text"].strip())
        assert _is_non_negative_number(unguarded["decode_ms"])
    recount = bench.analyze_stress_hallucinations(rows)
    assert stress["phantom_output_count"] == recount["phantom_output_count"]
    assert stress["phantom_clip_ids"] == recount["phantom_clip_ids"]
    assert stress["no_speech_clip_count"] == 5
    assert not set(stress["phantom_clip_ids"]) & {PAUSE_GAP_CLIP_ID}
    assert (
        stress["unguarded_phantom_output_count"]
        == bench.analyze_stress_hallucinations(rows, text_key="unguarded_text")[
            "phantom_output_count"
        ]
    )
    assert stress["guarded_thresholds"] == {
        "no_speech_threshold": 0.6,
        "log_prob_threshold": -1.0,
        "compression_ratio_threshold": 2.4,
    }
    assert stress["unguarded_thresholds"] == {
        "no_speech_threshold": 1.0,
        "log_prob_threshold": -10.0,
        "compression_ratio_threshold": 10.0,
    }


def test_real_glossary_probe_recomputes_every_term_hit(
    whisper: dict[str, Any], golden_clips: list[GoldenClip]
) -> None:
    speech = {clip.clip_id: clip for clip in golden_clips if clip.category == "speech"}
    clause_rows = {row["clip_id"]: row for row in _clip_rows(whisper, "clause_commit")}
    glossary = _block(whisper, "glossary_probe")
    rows = _clip_rows(whisper, "glossary_probe")
    assert {row["clip_id"] for row in rows} == set(bench.GLOSSARY_CLIP_IDS)
    assert glossary["initial_prompt"] == bench.GLOSSARY_PROMPT
    assert glossary["hotwords"] == bench.GLOSSARY_HOTWORDS
    for term in ("Kubernetes", "API gateway", "SLA"):
        assert term.lower() in glossary["initial_prompt"].lower()
        assert term.lower() in glossary["hotwords"].lower()
    opportunities = hits_before = hits_after = 0
    for row in rows:
        expected = bench.count_term_hits(speech[row["clip_id"]].text)
        assert row["reference"] == speech[row["clip_id"]].text
        assert row["terms_expected"] == expected
        for side in ("baseline", "prompted"):
            block = _block(row, side)
            assert block["term_hits"] == bench.count_term_hits(block["hypothesis"])
            assert _is_non_negative_number(block["decode_ms"])
            assert _is_non_negative_number(block["cer"])
        assert row["baseline"]["hypothesis"] == clause_rows[row["clip_id"]]["hypothesis"]
        for term, is_expected in expected.items():
            if is_expected:
                opportunities += 1
                hits_before += int(row["baseline"]["term_hits"][term])
                hits_after += int(row["prompted"]["term_hits"][term])
    assert opportunities > 0
    assert (glossary["term_opportunities"], glossary["term_hits_before"]) == (
        opportunities,
        hits_before,
    )
    assert glossary["term_hits_after"] == hits_after
    assert glossary["term_hit_rate_before"] == round(hits_before / opportunities, 4)
    assert glossary["term_hit_rate_after"] == round(hits_after / opportunities, 4)
    assert "zh" not in glossary["wer_by_language"]["prompted"]
    assert "zh" in glossary["cer_by_language"]["prompted"]


def test_real_qwen_candidate_is_present_with_a_factual_status(
    result_payload: dict[str, Any],
) -> None:
    qwen = _block(_block(result_payload, "candidates"), QWEN_KEY)
    assert qwen["model_repo"] == bench.QWEN_REPO
    assert re.fullmatch(r"[0-9a-f]{40}", qwen["model_revision"])
    assert _block(qwen, "process_isolation")["isolated_subprocess"] is True
    assert qwen["status"] in ("ok", "skipped_incompatible")
    if qwen["status"] == "ok":
        return
    assert qwen["reason"].strip()
    assert qwen["probe_evidence"].strip()
    # Nothing was benchmarked for this candidate, so the file claims no numbers for it.
    assert "clause_commit" not in qwen
    assert "resources" not in qwen
    # The probe installed nothing into the project environment.
    assert _installed(bench.QWEN_PACKAGE) is None
    assert _installed("torch") is None


def test_real_comparison_summary_names_the_measured_candidate(
    result_payload: dict[str, Any], whisper: dict[str, Any]
) -> None:
    summary = _block(result_payload, "comparison_summary")
    expected = WHISPER_KEY if whisper["status"] == "ok" else "none"
    assert summary["recommended_candidate"] == expected
    assert summary["rationale"].strip()
    assert "Candidate B (Qwen3-ASR-0.6B)" in summary["rationale"]
