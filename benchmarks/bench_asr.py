"""Empirical GPU ASR benchmark for Phase 1 (P1-T02): faster-whisper vs Qwen3-ASR.

The parent process orchestrates one isolated child process per candidate so that NVML
Peak VRAM is never shared between candidates, verifies that the GPU returns to its
baseline after each child exits, and merges the worker results into
``benchmarks/asr_benchmark.json``. The parent never imports ctranslate2, faster_whisper
or torch.

A worker process (``--worker``) runs exactly one candidate:

* ``faster-whisper``: ``large-v3-turbo`` INT8 on CUDA -- clause-commit on the 24 speech
  clips, LocalAgreement-2 streaming in 480 ms steps, the 6 stress clips and a glossary
  biasing probe. Model load, warm-up and the whole benchmark loop run inside
  ``VramPeakMonitor(vram_budget_mb=1700.0)``.
* ``qwen3-asr``: a compatibility probe that collects facts only (HF model files, PyPI
  requirements, ``pip install --dry-run``). It installs nothing and never touches the
  GPU; when the runtime cannot run here (a required backend has no Windows wheel, no
  CUDA build is available from wheels, or the install would downgrade packages that are
  already in the project environment) it reports ``skipped_incompatible`` with the exact
  evidence.

Usage (Windows PowerShell)::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\bench_asr.py --candidate all
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any, Final

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for module_root in (REPO_ROOT, BACKEND_DIR):
    if str(module_root) not in sys.path:
        sys.path.insert(0, str(module_root))

from app.core.telemetry import HardwareTelemetryCollector  # noqa: E402

from benchmarks.harness import (  # noqa: E402
    GOLDEN_SAMPLERATE_HZ,
    GoldenClip,
    ResourceSummary,
    VramPeakMonitor,
    compute_cer,
    compute_percentiles,
    compute_wer,
    load_golden_manifest,
    load_wav_pcm16,
    write_benchmark_report,
)

ASR_VRAM_BUDGET_MB: Final[float] = 1700.0
SYSTEM_VRAM_BUDGET_MB: Final[float] = 4800.0
SAMPLE_INTERVAL_S: Final[float] = 0.05
STREAM_STEP_MS: Final[int] = 480
STREAM_STEP_SAMPLES: Final[int] = GOLDEN_SAMPLERATE_HZ * STREAM_STEP_MS // 1000
AGREEMENT_WINDOW: Final[int] = 2
SPEECH_CLIP_COUNT: Final[int] = 24
STRESS_CLIP_COUNT: Final[int] = 6
TAIL_COMMIT_SLA_MS: Final[float] = 300.0  # upper bound of the 240-300 ms ASR stage SLA
#: Languages scored by WER; Chinese has no word boundaries, so it is scored by CER only.
WORD_ERROR_LANGUAGES: Final[tuple[str, ...]] = ("vi", "en")
#: ``transcribe`` options this benchmark leaves at the engine default and records in the JSON.
ENGINE_OPTION_NAMES: Final[tuple[str, ...]] = (
    "temperature",
    "no_speech_threshold",
    "log_prob_threshold",
    "compression_ratio_threshold",
    "hallucination_silence_threshold",
    "word_timestamps",
)

#: Candidate A -- pinned so every run benchmarks exactly the same CTranslate2 weights.
FASTER_WHISPER_NAME: Final = "faster-whisper"
FASTER_WHISPER_KEY: Final = "faster_whisper_large_v3_turbo_int8"
FASTER_WHISPER_REPO: Final = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
FASTER_WHISPER_REVISION: Final = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
FASTER_WHISPER_MODEL_SHA256: Final = (
    "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"
)
FASTER_WHISPER_DIR: Final[Path] = REPO_ROOT / "models" / "asr" / "faster-whisper-large-v3-turbo"
FASTER_WHISPER_RELATIVE_DIR: Final = "models/asr/faster-whisper-large-v3-turbo"
FASTER_WHISPER_REQUIRED_FILES: Final[tuple[str, ...]] = (
    "config.json",
    "model.bin",
    "preprocessor_config.json",
    "tokenizer.json",
    "vocabulary.json",
)
WARMUP_CLIP_IDS: Final[tuple[str, ...]] = ("en_01", "vi_01")
GLOSSARY_CLIP_IDS: Final[tuple[str, ...]] = ("vi_04", "vi_05", "en_05", "en_06", "zh_05")
GLOSSARY_PROMPT: Final = "Kubernetes, API gateway, SLA, production"
GLOSSARY_HOTWORDS: Final = "Kubernetes API gateway SLA production"
#: The five clips without any speech; ``stress_06`` contains real speech and is excluded.
PHANTOM_CLIP_IDS: Final[tuple[str, ...]] = (
    "stress_01_silence",
    "stress_02_hvac_hum",
    "stress_03_keyboard_clicks",
    "stress_04_hold_chime",
    "stress_05_short_transient",
)

GUARD_OPTION_NAMES: Final[tuple[str, ...]] = (
    "no_speech_threshold",
    "log_prob_threshold",
    "compression_ratio_threshold",
)
#: Thresholds that switch the engine's own hallucination guards off.
UNGUARDED_THRESHOLDS: Final[dict[str, float]] = {
    "no_speech_threshold": 1.0,
    "log_prob_threshold": -10.0,
    "compression_ratio_threshold": 10.0,
}

#: Candidate B -- probe only.
QWEN_NAME: Final = "qwen3-asr"
QWEN_KEY: Final = "qwen3_asr_0_6b"
QWEN_REPO: Final = "Qwen/Qwen3-ASR-0.6B"
QWEN_PACKAGE: Final = "qwen-asr"
PYPI_REQUEST_TIMEOUT_S: Final[float] = 30.0
PIP_DRY_RUN_TIMEOUT_S: Final[float] = 600.0

CANDIDATE_ORDER: Final[tuple[str, ...]] = (FASTER_WHISPER_NAME, QWEN_NAME)
CANDIDATE_KEYS: Final[dict[str, str]] = {
    FASTER_WHISPER_NAME: FASTER_WHISPER_KEY,
    QWEN_NAME: QWEN_KEY,
}
WORKER_TIMEOUT_S: Final[float] = 3600.0
GPU_RELEASE_TIMEOUT_S: Final[float] = 20.0
GPU_RELEASE_TOLERANCE_MB: Final[float] = 24.0


class BenchSchemaError(ValueError):
    """A benchmark result violates the P1-T02 schema or carries a non-finite number."""


# --------------------------------------------------------------------------------------
# Small shared helpers
# --------------------------------------------------------------------------------------


def _as_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise BenchSchemaError(f"Expected a JSON object, got {type(value).__name__}")
    return value


def _as_sequence(value: object) -> list[Mapping[str, object]]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise BenchSchemaError(f"Expected a JSON array of objects, got {type(value).__name__}")
    return [_as_mapping(item) for item in value]


def _as_str_list(value: object) -> list[str]:
    """A JSON array of strings, as PyPI uses for ``requires_dist``."""
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise BenchSchemaError(f"Expected a JSON array of strings, got {type(value).__name__}")
    return [str(item) for item in value]


def _check_number(block: Mapping[str, object], key: str, minimum: float = 0.0) -> float:
    """Return ``block[key]`` as a finite float not below ``minimum`` or raise."""
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise BenchSchemaError(f"{key!r} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < minimum:
        raise BenchSchemaError(f"{key!r} must be a finite number >= {minimum}, got {number}")
    return number


def _check_optional_number(block: Mapping[str, object], key: str) -> float | None:
    """``None`` is allowed (no segment was emitted); otherwise the value must be finite."""
    value = block.get(key)
    if value is None:
        return None
    return _check_number(block, key, minimum=-float("inf"))


def _mean(values: Sequence[float]) -> float:
    return round(statistics.fmean(values), 4)


def _latency_stats(values: Sequence[float]) -> dict[str, object]:
    return asdict(compute_percentiles(list(values)))


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _normalize_version(version: str) -> str:
    return version.split("+")[0]


def _version_key(version: str) -> tuple[int, ...]:
    """Numeric parts of a version, enough to order plain ``major.minor.patch`` strings."""
    return tuple(int(part) for part in re.findall(r"\d+", version))


def _configure_streams() -> None:
    """UTF-8 stdout / stderr so a legacy Windows code page never breaks progress output."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="backslashreplace")


def _log(message: str) -> None:
    print(message, flush=True)


# --------------------------------------------------------------------------------------
# LocalAgreement-2 streaming buffer
# --------------------------------------------------------------------------------------


def _is_removable(char: str) -> bool:
    return unicodedata.category(char).startswith(("P", "S"))


def _comparison_key(token: str) -> str:
    """Case-fold a token and drop punctuation around it so ``Hello,`` equals ``hello``."""
    folded = unicodedata.normalize("NFKC", token).lower()
    start, end = 0, len(folded)
    while start < end and _is_removable(folded[start]):
        start += 1
    while end > start and _is_removable(folded[end - 1]):
        end -= 1
    return folded[start:end]


def _common_prefix_length(first: Sequence[str], second: Sequence[str]) -> int:
    length = min(len(first), len(second))
    index = 0
    while index < length and _comparison_key(first[index]) == _comparison_key(second[index]):
        index += 1
    return index


class LocalAgreementBuffer:
    """LocalAgreement-2 commit buffer for incremental streaming hypotheses.

    Feed the hypothesis of every incremental decode to :meth:`update`. A token is
    committed once it sits in the common prefix of the last ``window`` hypotheses
    (words for Latin scripts, characters for Chinese); the committed prefix never
    shrinks, and :meth:`flush` commits the rest of the latest hypothesis when the
    audio ends. Tokens are compared case-insensitively and without surrounding
    punctuation, so a trailing comma or a change of letter case never blocks agreement.
    """

    def __init__(self, lang: str, window: int = AGREEMENT_WINDOW) -> None:
        if window < 2:
            raise ValueError(f"window must be at least 2, got {window}")
        self._character_mode = lang.split("-")[0].strip().lower() == "zh"
        self._window = window
        self._recent: list[list[str]] = []
        self._committed: list[str] = []
        self._latest: list[str] = []

    @property
    def committed_text(self) -> str:
        return self._join(self._committed)

    @property
    def committed_token_count(self) -> int:
        return len(self._committed)

    def update(self, hypothesis_text: str) -> str:
        """Feed one decode; return the text that is committed after it."""
        tokens = self._tokenize(hypothesis_text)
        self._latest = tokens
        common: list[str] = []
        if len(self._recent) == self._window - 1:
            common = tokens
            for previous in self._recent:
                common = common[: _common_prefix_length(previous, common)]
        if len(common) > len(self._committed):
            self._committed = list(common)  # only ever grows: the prefix never shrinks
        self._recent.append(tokens)
        del self._recent[: max(0, len(self._recent) - (self._window - 1))]
        return self.committed_text

    @property
    def token_unit(self) -> str:
        """``"character"`` for Chinese, ``"word"`` for the space-separated languages."""
        return "character" if self._character_mode else "word"

    def token_count(self, text: str) -> int:
        """Number of commit units (words, or characters for Chinese) in ``text``."""
        return len(self._tokenize(text))

    def flush(self) -> str:
        """Audio ended: commit the rest of the latest hypothesis."""
        return self._join(self._latest)

    def _tokenize(self, text: str) -> list[str]:
        if self._character_mode:
            return [char for char in text if not char.isspace()]
        return text.split()

    def _join(self, tokens: Sequence[str]) -> str:
        return "".join(tokens) if self._character_mode else " ".join(tokens)


# --------------------------------------------------------------------------------------
# Glossary term hits
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GlossaryTerm:
    """One technical term and the case-insensitive patterns that recognise it."""

    name: str
    patterns: tuple[re.Pattern[str], ...]


def _latin_phrase(*parts: str) -> re.Pattern[str]:
    """Match the words in order, ignoring letter case and spacing, but not inside words."""
    body = r"\s*".join(re.escape(part) for part in parts)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


GLOSSARY_TERMS: Final[tuple[GlossaryTerm, ...]] = (
    GlossaryTerm("Kubernetes", (_latin_phrase("kubernetes"),)),
    GlossaryTerm("API gateway", (_latin_phrase("api", "gateway"), _latin_phrase("api", "网关"))),
    GlossaryTerm("SLA", (_latin_phrase("sla"),)),
)


def count_term_hits(text: str, terms: Sequence[GlossaryTerm] = GLOSSARY_TERMS) -> dict[str, bool]:
    """Report, per glossary term, whether it occurs in ``text`` (case-insensitive)."""
    haystack = unicodedata.normalize("NFKC", text).lower()
    return {term.name: any(pattern.search(haystack) for pattern in term.patterns) for term in terms}


# --------------------------------------------------------------------------------------
# Stress hallucination analysis
# --------------------------------------------------------------------------------------


def analyze_stress_hallucinations(
    per_clip: Sequence[Mapping[str, object]], text_key: str = "emitted_text"
) -> dict[str, object]:
    """Count phantom outputs on the five no-speech clips (``stress_06`` holds real speech).

    A phantom output is any non-blank transcript the engine emits for audio that
    contains no speech at all.
    """
    present = {str(entry.get("clip_id")) for entry in per_clip}
    missing = [clip_id for clip_id in PHANTOM_CLIP_IDS if clip_id not in present]
    if missing:
        raise BenchSchemaError(f"Stress results are missing the no-speech clips {missing}")
    phantom_ids = [
        str(entry["clip_id"])
        for entry in per_clip
        if str(entry.get("clip_id")) in PHANTOM_CLIP_IDS and str(entry.get(text_key, "")).strip()
    ]
    count = len(phantom_ids)
    return {
        "no_speech_clip_count": len(PHANTOM_CLIP_IDS),
        "phantom_output_count": count,
        "phantom_clip_ids": phantom_ids,
        "phantom_rate": round(count / len(PHANTOM_CLIP_IDS), 4),
    }


# --------------------------------------------------------------------------------------
# Aggregations shared by the worker, the tests and the schema check
# --------------------------------------------------------------------------------------


def _word_error_rate(reference: str, hypothesis: str, lang: str) -> float | None:
    """WER for the space-separated languages; ``None`` for Chinese.

    ``compute_wer`` splits on whitespace, so a Chinese sentence without punctuation would
    count as a single word; Chinese is scored by CER instead.
    """
    if lang not in WORD_ERROR_LANGUAGES:
        return None
    return round(compute_wer(reference, hypothesis, lang), 4)


def _by_language(
    per_clip: Sequence[Mapping[str, object]],
) -> dict[str, list[Mapping[str, object]]]:
    grouped: dict[str, list[Mapping[str, object]]] = {}
    for lang in ("vi", "en", "zh"):
        grouped[lang] = [clip for clip in per_clip if clip.get("source_lang") == lang]
        if not grouped[lang]:
            raise BenchSchemaError(f"Results contain no {lang} clip")
    return grouped


def summarize_clause_commit(per_clip: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Aggregate per-clip clause-commit results into the P1-T02 metrics block."""
    languages = _by_language(per_clip)
    short = [clip for clip in per_clip if clip.get("style") == "short_clause"]
    balanced = [clip for clip in per_clip if clip.get("style") == "balanced_sentence"]
    if not short or not balanced:
        raise BenchSchemaError("Clause-commit results need short clauses and balanced sentences")

    def decode_times(clips: Sequence[Mapping[str, object]]) -> list[float]:
        return [float(clip["decode_ms"]) for clip in clips]

    return {
        "clip_count": len(per_clip),
        "vi_mean_wer": _mean([float(clip["wer"]) for clip in languages["vi"]]),
        "en_mean_wer": _mean([float(clip["wer"]) for clip in languages["en"]]),
        "zh_mean_cer": _mean([float(clip["cer"]) for clip in languages["zh"]]),
        "vi_mean_cer": _mean([float(clip["cer"]) for clip in languages["vi"]]),
        "en_mean_cer": _mean([float(clip["cer"]) for clip in languages["en"]]),
        "short_clause_latency": _latency_stats(decode_times(short)),
        "balanced_sentence_latency": _latency_stats(decode_times(balanced)),
        "overall_latency": _latency_stats(decode_times(per_clip)),
        "latency_by_language": {
            lang: _latency_stats(decode_times(clips)) for lang, clips in languages.items()
        },
        "mean_rtf": _mean([float(clip["rtf"]) for clip in per_clip]),
    }


def summarize_streaming(per_clip: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Aggregate the simulated 480 ms streaming runs (the final step is the tail commit)."""
    languages = _by_language(per_clip)
    partial_steps = [
        float(step["decode_ms"])
        for clip in per_clip
        for step in _as_sequence(clip.get("step_trace"))
        if not step.get("final")
    ]
    tail_steps = [float(clip["tail_commit_ms"]) for clip in per_clip]
    if not partial_steps or not tail_steps:
        raise BenchSchemaError("Streaming results need partial steps and a final tail step")
    tail = _latency_stats(tail_steps)
    first_commits = [
        float(clip["first_commit_latency_ms"])
        for clip in per_clip
        if clip.get("first_commit_latency_ms") is not None
    ]
    return {
        "step_ms": STREAM_STEP_MS,
        "agreement_window": AGREEMENT_WINDOW,
        "clip_count": len(per_clip),
        "first_partial_step_ms": round(statistics.median(partial_steps), 2),
        "partial_step_latency": _latency_stats(partial_steps),
        "tail_commit_latency": tail,
        "tail_commit_sla_ms": TAIL_COMMIT_SLA_MS,
        "tail_commit_p50_within_sla": float(tail["p50_ms"]) <= TAIL_COMMIT_SLA_MS,
        "tail_commit_p95_within_sla": float(tail["p95_ms"]) <= TAIL_COMMIT_SLA_MS,
        "first_commit_latency": _latency_stats(first_commits) if first_commits else None,
        "mean_committed_fraction_before_flush": _mean(
            [float(clip["committed_fraction_before_flush"]) for clip in per_clip]
        ),
        "mean_committed_fraction_before_final_step": _mean(
            [float(clip["committed_fraction_before_final_step"]) for clip in per_clip]
        ),
        "flush_revised_commit_count": sum(
            1 for clip in per_clip if clip.get("flush_revised_commit") is True
        ),
        "streaming_vi_wer": _mean([float(clip["wer"]) for clip in languages["vi"]]),
        "streaming_en_wer": _mean([float(clip["wer"]) for clip in languages["en"]]),
        "streaming_zh_cer": _mean([float(clip["cer"]) for clip in languages["zh"]]),
    }


def summarize_glossary_probe(per_clip: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Exact term hit rate before (no prompt) and after (initial_prompt + hotwords)."""
    opportunities: list[tuple[str, str]] = []
    hits_before = 0
    hits_after = 0
    for clip in per_clip:
        expected = _as_mapping(clip.get("terms_expected"))
        baseline_hits = _as_mapping(_as_mapping(clip.get("baseline")).get("term_hits"))
        prompted_hits = _as_mapping(_as_mapping(clip.get("prompted")).get("term_hits"))
        for term, is_expected in expected.items():
            if is_expected:
                opportunities.append((str(clip["clip_id"]), str(term)))
                hits_before += int(bool(baseline_hits.get(term)))
                hits_after += int(bool(prompted_hits.get(term)))
    if not opportunities:
        raise BenchSchemaError("The glossary probe found no clip that contains a glossary term")

    def side_metric(side: str, field: str, lang: str) -> float | None:
        """Mean of ``field`` for one side and language; ``None`` where the metric is n/a."""
        values = [
            _as_mapping(clip.get(side))[field]
            for clip in per_clip
            if clip.get("source_lang") == lang
        ]
        if any(value is None for value in values):
            return None
        return _mean([float(value) for value in values if value is not None])

    def language_block(field: str) -> dict[str, dict[str, float]]:
        """``{baseline: {lang: mean}, prompted: {lang: mean}}``; Chinese has no WER block."""
        languages = sorted({str(clip.get("source_lang")) for clip in per_clip})
        block: dict[str, dict[str, float]] = {"baseline": {}, "prompted": {}}
        for side in block:
            for lang in languages:
                value = side_metric(side, field, lang)
                if value is not None:
                    block[side][lang] = value
        return block

    return {
        "initial_prompt": GLOSSARY_PROMPT,
        "hotwords": GLOSSARY_HOTWORDS,
        "terms": [term.name for term in GLOSSARY_TERMS],
        "clip_count": len(per_clip),
        "term_opportunities": len(opportunities),
        "term_hits_before": hits_before,
        "term_hits_after": hits_after,
        "term_hit_rate_before": round(hits_before / len(opportunities), 4),
        "term_hit_rate_after": round(hits_after / len(opportunities), 4),
        "wer_by_language": language_block("wer"),
        "cer_by_language": language_block("cer"),
    }


def summarize_resources(summary: ResourceSummary, gpu_name: str) -> dict[str, object]:
    """One worker's VRAM / CPU footprint against the ASR ceiling and the system ceiling.

    ``delta_vram_mb`` is the memory the ASR process itself added (system peak minus the
    system baseline taken before the model was loaded), which is what the 1700 MB ASR
    ceiling is compared against; ``peak_vram_mb`` is the raw system-wide NVML reading.
    """
    return {
        "baseline_vram_mb": summary.baseline_vram_mb,
        "peak_vram_mb": summary.peak_vram_mb,
        "delta_vram_mb": summary.delta_vram_mb,
        "asr_vram_budget_mb": ASR_VRAM_BUDGET_MB,
        "within_asr_budget": summary.delta_vram_mb <= ASR_VRAM_BUDGET_MB,
        "system_vram_budget_mb": SYSTEM_VRAM_BUDGET_MB,
        "within_system_budget": summary.peak_vram_mb <= SYSTEM_VRAM_BUDGET_MB,
        "samples": summary.samples,
        "sample_interval_s": SAMPLE_INTERVAL_S,
        "avg_cpu_percent": summary.avg_cpu_percent,
        "peak_cpu_percent": summary.peak_cpu_percent,
        "gpu_name": gpu_name,
    }


# --------------------------------------------------------------------------------------
# Candidate B probe: pure parsing helpers
# --------------------------------------------------------------------------------------


def parse_would_install(line: str) -> dict[str, str]:
    """Parse pip's ``Would install name-1.0 other-2.3`` line into ``{name: version}``."""
    planned: dict[str, str] = {}
    for item in line.removeprefix("Would install").split():
        name, separator, version = item.rpartition("-")
        if separator and name and version:
            planned[_normalize_name(name)] = version
    return planned


def find_replacements(
    planned: Mapping[str, str], installed: Callable[[str], str | None]
) -> list[dict[str, str]]:
    """List the planned packages that would change the version of an installed one."""
    replacements: list[dict[str, str]] = []
    for name, planned_version in sorted(planned.items()):
        current = installed(name)
        if current is None or _normalize_version(current) == _normalize_version(planned_version):
            continue
        direction = (
            "downgrade" if _version_key(planned_version) < _version_key(current) else "upgrade"
        )
        replacements.append(
            {"name": name, "installed": current, "planned": planned_version, "direction": direction}
        )
    return replacements


def requirement_pin(requirements: Sequence[str], prefix: str) -> str:
    """The ``name==version`` entry starting with ``prefix`` (``""`` when there is none).

    The environment marker after ``;`` is dropped, so ``vllm==0.14.0; extra == "vllm"``
    yields ``vllm==0.14.0``.
    """
    for item in requirements:
        name_part = item.split(";", 1)[0].strip()
        if name_part.lower().startswith(prefix.lower()):
            return name_part
    return ""


def pinned_version(pin: str) -> str:
    """Version of a ``name==version`` pin, or ``""`` when the pin is not an equality."""
    return pin.partition("==")[2].strip() if "==" in pin else ""


def requirements_txt_entries(path: Path) -> dict[str, str]:
    """``{normalised name: requirement line}`` of a pip requirements file."""
    entries: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*", raw.strip())
        if match:
            entries[_normalize_name(match.group(0))] = raw.strip()
    return entries


def _requirement_applies_on_windows(requirement: str) -> bool:
    """A Requires-Dist entry is active here unless it is an optional extra or Linux-only."""
    _, separator, marker = requirement.partition(";")
    if not separator or not marker.strip():
        return True
    if "extra ==" in marker:
        return False
    return 'platform_system == "Linux"' not in marker


def torch_wheel_facts(
    torch_json: Mapping[str, object], python_tag: str = "cp312", platform_tag: str = "win_amd64"
) -> dict[str, object]:
    """Say whether the PyPI wheel pip picks for this platform carries CUDA."""
    urls = [
        entry
        for entry in _as_sequence(torch_json.get("urls"))
        if python_tag in str(entry["filename"]) and platform_tag in str(entry["filename"])
    ]
    if not urls:
        return {
            "wheel": None,
            "size_bytes": None,
            "cuda_requirements": [],
            "cuda_requirements_on_this_platform": [],
            "cuda_enabled": False,
        }
    requires = _as_str_list(_as_mapping(torch_json.get("info")).get("requires_dist"))
    cuda_related = [
        item
        for item in requires
        if any(keyword in item.lower() for keyword in ("cuda", "nvidia", "triton"))
    ]
    active_here = [item for item in cuda_related if _requirement_applies_on_windows(item)]
    return {
        "wheel": str(urls[0]["filename"]),
        "size_bytes": int(urls[0]["size"]),
        "cuda_requirements": cuda_related,
        "cuda_requirements_on_this_platform": active_here,
        "cuda_enabled": bool(active_here),
    }


# --------------------------------------------------------------------------------------
# Schema and sanity check of a benchmark result
# --------------------------------------------------------------------------------------


def _validate_latency_stats(block: Mapping[str, object], label: str) -> None:
    for key in ("min_ms", "mean_ms", "p50_ms", "p95_ms", "max_ms"):
        _check_number(block, key)
    count = block.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise BenchSchemaError(f"{label}.count must be a positive integer, got {count!r}")
    values = [float(block[key]) for key in ("min_ms", "p50_ms", "p95_ms", "max_ms")]
    if values != sorted(values):
        raise BenchSchemaError(f"{label} is not monotonic: {values}")


def _validate_word_error_rate(clip: Mapping[str, object]) -> None:
    """``wer`` is a finite number for vi/en; Chinese is scored by CER, so ``wer`` is null."""
    if str(clip.get("source_lang")) in WORD_ERROR_LANGUAGES:
        _check_number(clip, "wer")
    elif clip.get("wer") is not None:
        raise BenchSchemaError(
            f"{clip.get('clip_id')!r}: Chinese clips are scored by CER, 'wer' must be null, "
            f"got {clip.get('wer')!r}"
        )


def _validate_clip_scores(clip: Mapping[str, object]) -> None:
    for key in ("decode_ms", "rtf", "cer"):
        _check_number(clip, key)
    _validate_word_error_rate(clip)
    if not isinstance(clip.get("hypothesis"), str):
        raise BenchSchemaError(f"{clip.get('clip_id')!r}: 'hypothesis' must be a string")
    _check_optional_number(clip, "avg_logprob")
    _check_optional_number(clip, "no_speech_prob")
    _check_optional_number(clip, "compression_ratio")


def _validate_model_identity(block: Mapping[str, object]) -> None:
    repo = block.get("model_repo")
    revision = block.get("model_revision")
    if not isinstance(repo, str) or not repo.strip():
        raise BenchSchemaError("'model_repo' must be a non-empty string")
    if not isinstance(revision, str) or re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise BenchSchemaError(f"'model_revision' must be a 40-hex commit SHA, got {revision!r}")


def _validate_resources(block: Mapping[str, object]) -> None:
    baseline = _check_number(block, "baseline_vram_mb")
    peak = _check_number(block, "peak_vram_mb")
    delta = _check_number(block, "delta_vram_mb")
    if peak < baseline or delta <= 0.0:
        raise BenchSchemaError(
            f"resources must show a real NVML peak: baseline={baseline} peak={peak} delta={delta}"
        )
    budget = _check_number(block, "asr_vram_budget_mb")
    if block.get("within_asr_budget") is not (delta <= budget):
        raise BenchSchemaError("'within_asr_budget' disagrees with delta_vram_mb")
    if block.get("samples") is None or int(block["samples"]) < 1:
        raise BenchSchemaError("resources must contain at least one NVML sample")


def _per_clip(candidate: Mapping[str, object], block_name: str) -> list[Mapping[str, object]]:
    """The per-clip rows a candidate stores for one benchmark block."""
    per_clip = _as_mapping(candidate.get("per_clip"))
    if block_name not in per_clip:
        raise BenchSchemaError(f"per_clip.{block_name} is missing")
    return _as_sequence(per_clip.get(block_name))


def _validate_clause_commit(
    block: Mapping[str, object], per_clip: Sequence[Mapping[str, object]]
) -> None:
    clip_ids = [str(clip.get("clip_id")) for clip in per_clip]
    if len(per_clip) != SPEECH_CLIP_COUNT or len(set(clip_ids)) != SPEECH_CLIP_COUNT:
        raise BenchSchemaError(
            f"clause_commit must hold {SPEECH_CLIP_COUNT} distinct speech clips, "
            f"got {len(per_clip)}"
        )
    for clip in per_clip:
        _validate_clip_scores(clip)
    for key in (
        "vi_mean_wer",
        "en_mean_wer",
        "zh_mean_cer",
        "vi_mean_cer",
        "en_mean_cer",
        "mean_rtf",
    ):
        _check_number(block, key)
    for key in ("short_clause_latency", "balanced_sentence_latency", "overall_latency"):
        _validate_latency_stats(_as_mapping(block.get(key)), f"clause_commit.{key}")


def _validate_streaming(
    block: Mapping[str, object], per_clip: Sequence[Mapping[str, object]]
) -> None:
    if len(per_clip) != SPEECH_CLIP_COUNT:
        raise BenchSchemaError(f"streaming must cover {SPEECH_CLIP_COUNT} speech clips")
    for clip in per_clip:
        trace = _as_sequence(clip.get("step_trace"))
        finals = [step for step in trace if step.get("final") is True]
        if len(trace) < 2 or len(finals) != 1 or trace[-1].get("final") is not True:
            raise BenchSchemaError(
                f"{clip.get('clip_id')!r}: step_trace must end with one final step"
            )
        for step in trace:
            _check_number(step, "decode_ms")
        committed_lengths = [_check_number(step, "committed_chars") for step in trace]
        if committed_lengths != sorted(committed_lengths):
            raise BenchSchemaError(f"{clip.get('clip_id')!r}: the committed prefix shrank")
        _check_number(clip, "tail_commit_ms")
        _check_number(clip, "cer")
        _validate_word_error_rate(clip)
        if not isinstance(clip.get("final_hypothesis"), str):
            raise BenchSchemaError(f"{clip.get('clip_id')!r}: 'final_hypothesis' must be a string")
        for key in ("committed_fraction_before_flush", "committed_fraction_before_final_step"):
            if _check_number(clip, key) > 1.0:
                raise BenchSchemaError(f"{clip.get('clip_id')!r}: {key} must not exceed 1.0")
    _check_number(block, "first_partial_step_ms")
    _validate_latency_stats(
        _as_mapping(block.get("partial_step_latency")), "streaming.partial_step_latency"
    )
    tail = _as_mapping(block.get("tail_commit_latency"))
    _validate_latency_stats(tail, "streaming.tail_commit_latency")
    sla_ms = _check_number(block, "tail_commit_sla_ms")
    for percentile in ("p50", "p95"):
        expected = float(tail[f"{percentile}_ms"]) <= sla_ms
        if block.get(f"tail_commit_{percentile}_within_sla") is not expected:
            raise BenchSchemaError(
                f"tail_commit_{percentile}_within_sla disagrees with its latency"
            )
    if block.get("first_commit_latency") is not None:
        _validate_latency_stats(
            _as_mapping(block.get("first_commit_latency")), "streaming.first_commit_latency"
        )
    for key in (
        "streaming_vi_wer",
        "streaming_en_wer",
        "streaming_zh_cer",
        "mean_committed_fraction_before_flush",
        "mean_committed_fraction_before_final_step",
    ):
        _check_number(block, key)
    if block.get("step_ms") != STREAM_STEP_MS:
        raise BenchSchemaError(
            f"streaming step_ms must be {STREAM_STEP_MS}, got {block.get('step_ms')!r}"
        )


def _validate_stress(block: Mapping[str, object], per_clip: Sequence[Mapping[str, object]]) -> None:
    clip_ids = {str(clip.get("clip_id")) for clip in per_clip}
    if len(per_clip) != STRESS_CLIP_COUNT or not set(PHANTOM_CLIP_IDS) <= clip_ids:
        raise BenchSchemaError(f"stress_clips must hold the {STRESS_CLIP_COUNT} stress clips")
    for clip in per_clip:
        if not isinstance(clip.get("emitted_text"), str):
            raise BenchSchemaError(f"{clip.get('clip_id')!r}: 'emitted_text' must be a string")
        _check_optional_number(clip, "avg_logprob")
        _check_optional_number(clip, "no_speech_prob")
        _check_optional_number(clip, "compression_ratio")
    count = block.get("phantom_output_count")
    if (
        isinstance(count, bool)
        or not isinstance(count, int)
        or not 0 <= count <= len(PHANTOM_CLIP_IDS)
    ):
        raise BenchSchemaError(
            f"phantom_output_count must be an integer 0..{len(PHANTOM_CLIP_IDS)}"
        )
    expected = sum(
        1
        for clip in per_clip
        if str(clip.get("clip_id")) in PHANTOM_CLIP_IDS and str(clip["emitted_text"]).strip()
    )
    if count != expected:
        raise BenchSchemaError(
            f"phantom_output_count is {count} but the per-clip texts show {expected}"
        )


def _validate_glossary(
    block: Mapping[str, object], per_clip: Sequence[Mapping[str, object]]
) -> None:
    if {str(clip.get("clip_id")) for clip in per_clip} != set(GLOSSARY_CLIP_IDS):
        raise BenchSchemaError(f"glossary_probe must cover exactly {list(GLOSSARY_CLIP_IDS)}")
    opportunities = block.get("term_opportunities")
    if isinstance(opportunities, bool) or not isinstance(opportunities, int) or opportunities < 1:
        raise BenchSchemaError("term_opportunities must be a positive integer")
    for key in ("term_hit_rate_before", "term_hit_rate_after"):
        _check_number(block, key)
        if float(block[key]) > 1.0:
            raise BenchSchemaError(f"{key} must not exceed 1.0")


#: Benchmark block -> validator of its aggregates plus its per-clip rows.
BLOCK_VALIDATORS: Final[
    dict[str, Callable[[Mapping[str, object], Sequence[Mapping[str, object]]], None]]
] = {
    "clause_commit": _validate_clause_commit,
    "streaming_local_agreement": _validate_streaming,
    "stress_clips": _validate_stress,
    "glossary_probe": _validate_glossary,
}
PER_CLIP_BLOCKS: Final[tuple[str, ...]] = tuple(BLOCK_VALIDATORS)
QWEN_BLOCKS: Final[tuple[str, ...]] = ("clause_commit", "stress_clips")


def _validate_benchmark_blocks(candidate: Mapping[str, object], blocks: Sequence[str]) -> None:
    """Check ``resources`` and each named benchmark block against its per-clip rows."""
    _validate_resources(_as_mapping(candidate.get("resources")))
    for name in blocks:
        BLOCK_VALIDATORS[name](_as_mapping(candidate.get(name)), _per_clip(candidate, name))


def _validate_faster_whisper(candidate: Mapping[str, object]) -> None:
    if candidate.get("status") != "ok":
        raise BenchSchemaError(
            f"{FASTER_WHISPER_KEY}.status is {candidate.get('status')!r}, expected 'ok': "
            f"{candidate.get('reason', '')}"
        )
    _validate_model_identity(candidate)
    _validate_benchmark_blocks(candidate, PER_CLIP_BLOCKS)


def _validate_qwen(candidate: Mapping[str, object]) -> None:
    status = candidate.get("status")
    if status == "skipped_incompatible":
        for key in ("reason", "probe_evidence"):
            if not str(candidate.get(key, "")).strip():
                raise BenchSchemaError(f"{QWEN_KEY}.{key} must be a non-empty, factual text")
    elif status == "ok":
        _validate_model_identity(candidate)
        _validate_benchmark_blocks(candidate, QWEN_BLOCKS)
    else:
        raise BenchSchemaError(
            f"{QWEN_KEY}.status is {status!r}; expected 'ok' or 'skipped_incompatible'"
        )


def validate_benchmark_results(payload: Mapping[str, object], require_all: bool = True) -> None:
    """Raise :class:`BenchSchemaError` unless ``payload`` is a complete, sane P1-T02 result.

    A ``--candidate all`` run must carry both candidates (``require_all``); the result of a
    single-candidate run is checked for the candidate it does contain.
    """
    for key in TOP_LEVEL_KEYS:
        if key not in payload:
            raise BenchSchemaError(f"Missing top-level key {key!r}")
    _check_number(payload, "asr_vram_budget_mb")
    _check_number(payload, "system_vram_budget_mb")
    if re.fullmatch(r"[0-9a-f]{64}", str(payload.get("benchmark_script_sha256"))) is None:
        raise BenchSchemaError("'benchmark_script_sha256' must be a 64-hex digest")
    candidates = _as_mapping(payload["candidates"])
    for key in (FASTER_WHISPER_KEY, QWEN_KEY):
        if key not in candidates and require_all:
            raise BenchSchemaError(f"candidates is missing {key!r}")
    if FASTER_WHISPER_KEY in candidates:
        _validate_faster_whisper(_as_mapping(candidates[FASTER_WHISPER_KEY]))
    if QWEN_KEY in candidates:
        _validate_qwen(_as_mapping(candidates[QWEN_KEY]))

    summary = _as_mapping(payload["comparison_summary"])
    for key in ("recommended_candidate", "rationale"):
        if not isinstance(summary.get(key), str) or not summary[key].strip():
            raise BenchSchemaError(f"comparison_summary.{key} must be a non-empty string")


TOP_LEVEL_KEYS: Final[tuple[str, ...]] = (
    "timestamp",
    "gpu",
    "asr_vram_budget_mb",
    "system_vram_budget_mb",
    "manifest",
    "benchmark_script_sha256",
    "candidates",
    "comparison_summary",
)


# --------------------------------------------------------------------------------------
# Comparison summary
# --------------------------------------------------------------------------------------


def build_comparison_summary(results: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    """Data-driven recommendation; the model lock-in itself stays Gemini Neon's decision."""
    whisper = _as_mapping(results.get(FASTER_WHISPER_KEY, {}))
    qwen = _as_mapping(results.get(QWEN_KEY, {}))
    notes: list[str] = []
    recommended = "none"
    if whisper.get("status") == "ok":
        clause = _as_mapping(whisper.get("clause_commit"))
        streaming = _as_mapping(whisper.get("streaming_local_agreement"))
        resources = _as_mapping(whisper.get("resources"))
        stress = _as_mapping(whisper.get("stress_clips"))
        glossary = _as_mapping(whisper.get("glossary_probe"))
        short = _as_mapping(clause.get("short_clause_latency"))
        balanced = _as_mapping(clause.get("balanced_sentence_latency"))
        tail = _as_mapping(streaming.get("tail_commit_latency"))
        delta_mb = float(resources["delta_vram_mb"])
        tail_p50, tail_p95 = float(tail["p50_ms"]), float(tail["p95_ms"])
        sla_verdict = "within" if tail_p95 <= TAIL_COMMIT_SLA_MS else "above"
        vram_verdict = "within" if bool(resources.get("within_asr_budget")) else "above"
        stable_share = float(streaming["mean_committed_fraction_before_final_step"]) * 100.0
        first_commit = streaming.get("first_commit_latency")
        first_commit_note = (
            f", first stable partial after {float(_as_mapping(first_commit)['p50_ms']):.0f} ms "
            "p50 on the simulated clock"
            if first_commit is not None
            else ""
        )
        phantom = int(stress["phantom_output_count"])
        recommended = FASTER_WHISPER_KEY
        notes.append(
            f"Candidate A (faster-whisper large-v3-turbo INT8, CUDA) is the only candidate "
            f"measured on this GPU: VI WER {float(clause['vi_mean_wer']):.4f}, EN WER "
            f"{float(clause['en_mean_wer']):.4f}, ZH CER {float(clause['zh_mean_cer']):.4f}; "
            f"clause-commit p50/p95 {float(short['p50_ms']):.0f}/{float(short['p95_ms']):.0f} ms "
            f"(short clauses) and {float(balanced['p50_ms']):.0f}/"
            f"{float(balanced['p95_ms']):.0f} ms (balanced sentences), mean RTF "
            f"{float(clause['mean_rtf']):.3f}; VRAM delta {delta_mb:.0f} MB ({vram_verdict} the "
            f"{ASR_VRAM_BUDGET_MB:.0f} MB ASR ceiling)."
        )
        notes.append(
            f"Streaming (LocalAgreement-2, {STREAM_STEP_MS} ms steps): tail-commit p50/p95 "
            f"{tail_p50:.0f}/{tail_p95:.0f} ms, {sla_verdict} the {TAIL_COMMIT_SLA_MS:.0f} ms "
            f"ASR stage SLA at p95; {stable_share:.1f}% of the final tokens are already committed "
            f"before the final (end-of-audio) decode{first_commit_note}."
        )
        notes.append(
            f"Stress: {phantom}/{len(PHANTOM_CLIP_IDS)} no-speech clips still emit text with "
            "the engine's own guards, so a VAD gate in front of ASR is mandatory. Glossary "
            "biasing (initial_prompt + hotwords): term hit rate "
            f"{float(glossary['term_hit_rate_before']):.4f} -> "
            f"{float(glossary['term_hit_rate_after']):.4f} on "
            f"{int(glossary['term_opportunities'])} expected terms."
        )
        if sla_verdict == "above":
            notes.append(
                "The measured tail-commit cost must be reconciled with the latency budget "
                "before the model lock-in."
            )
    else:
        notes.append(
            f"Candidate A (faster-whisper large-v3-turbo INT8) did not complete: "
            f"status {whisper.get('status')!r}."
        )
    if qwen.get("status") == "ok":
        notes.append(
            "Candidate B (Qwen3-ASR-0.6B) is measured too: compare its clause_commit and "
            "resources blocks with Candidate A."
        )
    else:
        reason = str(qwen.get("reason", "")).strip()
        closing = "" if reason.endswith((".", "!", "?")) else "."
        notes.append(f"Candidate B (Qwen3-ASR-0.6B): {qwen.get('status')} - {reason}{closing}")
    notes.append(
        "Every figure comes from benchmarks/asr_benchmark.json; the model lock-in is "
        "Gemini Neon's decision."
    )
    return {"recommended_candidate": recommended, "rationale": " ".join(notes)}


# --------------------------------------------------------------------------------------
# Worker: Candidate A -- faster-whisper large-v3-turbo INT8 on CUDA
# --------------------------------------------------------------------------------------


def _sha256_of(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def script_fingerprint() -> str:
    """SHA-256 of this script's text (line-ending independent), stamped into every result.

    ``tests/test_bench_asr.py`` compares it with the script on disk, so a result file can
    never be mistaken for the output of a different version of ``bench_asr.py``.
    """
    text = Path(__file__).read_text(encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ensure_faster_whisper_model() -> dict[str, object]:
    """Make the pinned CTranslate2 checkpoint available locally and verify its integrity.

    The checkpoint is downloaded once into ``models/asr`` (git-ignored) at the pinned
    commit. Later runs reuse it; when the Hub is unreachable but every required file is
    present and ``model.bin`` matches the pinned SHA-256, the local copy is used.
    """
    from huggingface_hub import snapshot_download

    model_source = "huggingface_hub.snapshot_download"
    try:
        snapshot_download(
            repo_id=FASTER_WHISPER_REPO,
            revision=FASTER_WHISPER_REVISION,
            local_dir=str(FASTER_WHISPER_DIR),
            max_workers=4,
        )
    except Exception as exc:  # Hub outage: fall back to a complete, hash-verified local copy
        complete = all(
            (FASTER_WHISPER_DIR / name).is_file() for name in FASTER_WHISPER_REQUIRED_FILES
        )
        if not complete:
            raise RuntimeError(
                f"Cannot download {FASTER_WHISPER_REPO}@{FASTER_WHISPER_REVISION} and no "
                f"complete local copy exists in {FASTER_WHISPER_DIR}: {type(exc).__name__}: {exc}"
            ) from exc
        model_source = f"local copy (Hub unreachable: {type(exc).__name__})"
    files: list[dict[str, object]] = []
    for name in FASTER_WHISPER_REQUIRED_FILES:
        path = FASTER_WHISPER_DIR / name
        if not path.is_file():
            raise RuntimeError(f"{path} is missing after the model download")
        files.append(
            {
                "name": name,
                "size_bytes": path.stat().st_size,
                "sha256": _sha256_of(path) if name == "model.bin" else None,
            }
        )
    model_digest = next(str(item["sha256"]) for item in files if item["name"] == "model.bin")
    if model_digest != FASTER_WHISPER_MODEL_SHA256:
        raise RuntimeError(
            f"model.bin SHA-256 {model_digest} does not match the pinned checkpoint "
            f"{FASTER_WHISPER_MODEL_SHA256}"
        )
    return {
        "model_repo": FASTER_WHISPER_REPO,
        "model_revision": FASTER_WHISPER_REVISION,
        "model_path": FASTER_WHISPER_RELATIVE_DIR,
        "model_files": files,
        "model_sha256_verified": True,
        "model_source": model_source,
    }


@dataclass(frozen=True, slots=True)
class DecodeOutcome:
    """Everything one ``transcribe`` call produced, plus the wall-clock time it took."""

    text: str
    decode_ms: float
    detected_language: str
    language_probability: float
    segments: tuple[dict[str, object], ...]
    avg_logprob: float | None
    no_speech_prob: float | None
    compression_ratio: float | None


def _decode(
    model: Any, audio: np.ndarray, language: str | None, **options: object
) -> DecodeOutcome:
    """Run one greedy decode with the Work Order engine settings and time it."""
    started = time.perf_counter()
    segments, info = model.transcribe(
        audio,
        language=language,
        beam_size=1,
        vad_filter=False,
        condition_on_previous_text=False,
        **options,
    )
    collected = list(segments)  # faster-whisper decodes lazily: consume inside the timer
    decode_ms = (time.perf_counter() - started) * 1000.0
    facts: list[dict[str, object]] = []
    for segment in collected:
        token_count = len(segment.tokens)
        facts.append(
            {
                "start": round(float(segment.start), 3),
                "end": round(float(segment.end), 3),
                "text": segment.text.strip(),
                "avg_logprob": round(float(segment.avg_logprob), 4),
                "no_speech_prob": round(float(segment.no_speech_prob), 4),
                "compression_ratio": round(float(segment.compression_ratio), 4),
                "token_count": token_count,
            }
        )
    token_total = sum(int(fact["token_count"]) for fact in facts)
    weighted = sum(float(fact["avg_logprob"]) * int(fact["token_count"]) for fact in facts)
    return DecodeOutcome(
        text=" ".join(str(fact["text"]) for fact in facts).strip(),
        decode_ms=decode_ms,
        detected_language=str(info.language),
        language_probability=round(float(info.language_probability), 4),
        segments=tuple(facts),
        avg_logprob=round(weighted / token_total, 4) if token_total else None,
        no_speech_prob=max((float(fact["no_speech_prob"]) for fact in facts), default=None)
        if facts
        else None,
        compression_ratio=max((float(fact["compression_ratio"]) for fact in facts), default=None)
        if facts
        else None,
    )


def _float_audio(clip: GoldenClip) -> np.ndarray:
    pcm, _ = load_wav_pcm16(clip.wav_path)
    return pcm.astype(np.float32) / 32768.0


def benchmark_clause_commit(model: Any, speech_clips: Sequence[GoldenClip]) -> dict[str, object]:
    """Decode every speech clip once, as one committed clause."""
    per_clip: list[dict[str, object]] = []
    for clip in speech_clips:
        outcome = _decode(model, _float_audio(clip), clip.source_lang)
        decode_ms = round(outcome.decode_ms, 2)
        rtf = round(outcome.decode_ms / 1000.0 / clip.duration_sec, 4)
        per_clip.append(
            {
                "clip_id": clip.clip_id,
                "source_lang": clip.source_lang,
                "style": clip.style,
                "duration_sec": clip.duration_sec,
                "reference": clip.text,
                "hypothesis": outcome.text,
                "decode_ms": decode_ms,
                "rtf": rtf,
                "wer": _word_error_rate(clip.text, outcome.text, clip.source_lang),
                "cer": round(compute_cer(clip.text, outcome.text, clip.source_lang), 4),
                "avg_logprob": outcome.avg_logprob,
                "no_speech_prob": outcome.no_speech_prob,
                "compression_ratio": outcome.compression_ratio,
                "segment_count": len(outcome.segments),
                "segments": list(outcome.segments),
                "detected_language": outcome.detected_language,
                "language_probability": outcome.language_probability,
            }
        )
        _log(f"  clause-commit {clip.clip_id}: {decode_ms:.1f} ms, rtf {rtf:.3f}")
    return {"per_clip": per_clip, **summarize_clause_commit(per_clip)}


def benchmark_streaming(model: Any, speech_clips: Sequence[GoldenClip]) -> dict[str, object]:
    """Simulate 480 ms audio arrival: decode every growing prefix, commit by LocalAgreement-2."""
    per_clip: list[dict[str, object]] = []
    for clip in speech_clips:
        pcm, _ = load_wav_pcm16(clip.wav_path)
        audio = pcm.astype(np.float32) / 32768.0
        step_count = max(1, math.ceil(pcm.size / STREAM_STEP_SAMPLES))
        buffer = LocalAgreementBuffer(clip.source_lang)
        trace: list[dict[str, object]] = []
        tail_commit_ms = 0.0
        first_commit_ms: float | None = None
        committed_before_flush = ""
        committed_before_final = ""
        for step_index in range(1, step_count + 1):
            prefix = audio[: step_index * STREAM_STEP_SAMPLES]
            outcome = _decode(model, prefix, clip.source_lang)
            committed = buffer.update(outcome.text)
            committed_before_flush = committed
            is_final = step_index == step_count
            if not is_final:
                committed_before_final = committed  # stable before the end-of-audio decode
            audio_ms = round(prefix.size * 1000.0 / GOLDEN_SAMPLERATE_HZ, 1)
            if is_final:
                tail_commit_ms = outcome.decode_ms  # the decode that sees the end of the audio
            if committed.strip() and first_commit_ms is None:
                # Simulated clock: chunk k has fully arrived at k * 480 ms and its decode
                # ends decode_ms later, which is when the first stable partial becomes usable.
                first_commit_ms = round(audio_ms + outcome.decode_ms, 2)
            trace.append(
                {
                    "step": step_index,
                    "audio_ms": audio_ms,
                    "decode_ms": round(outcome.decode_ms, 2),
                    "hypothesis_chars": len(outcome.text),
                    "committed_chars": len(committed),
                    "final": is_final,
                }
            )
        final_text = buffer.flush()
        final_tokens = buffer.token_count(final_text)
        committed_tokens = buffer.token_count(committed_before_flush)
        stable_tokens = buffer.token_count(committed_before_final)
        per_clip.append(
            {
                "clip_id": clip.clip_id,
                "source_lang": clip.source_lang,
                "style": clip.style,
                "duration_sec": clip.duration_sec,
                "reference": clip.text,
                "final_hypothesis": final_text,
                "step_count": step_count,
                "tail_commit_ms": round(tail_commit_ms, 2),
                "token_unit": buffer.token_unit,
                "committed_text_before_flush": committed_before_flush,
                "committed_tokens_before_flush": committed_tokens,
                "final_token_count": final_tokens,
                "committed_fraction_before_flush": (
                    round(committed_tokens / final_tokens, 4) if final_tokens else 0.0
                ),
                "flush_revised_commit": not final_text.startswith(committed_before_flush),
                "committed_text_before_final_step": committed_before_final,
                "committed_tokens_before_final_step": stable_tokens,
                "committed_fraction_before_final_step": (
                    round(stable_tokens / final_tokens, 4) if final_tokens else 0.0
                ),
                "first_nonempty_step": next(
                    (int(step["step"]) for step in trace if int(step["hypothesis_chars"]) > 0),
                    None,
                ),
                "first_commit_latency_ms": first_commit_ms,
                "wer": _word_error_rate(clip.text, final_text, clip.source_lang),
                "cer": round(compute_cer(clip.text, final_text, clip.source_lang), 4),
                "step_trace": trace,
            }
        )
        _log(
            f"  streaming {clip.clip_id}: {step_count} steps, tail commit {tail_commit_ms:.1f} ms, "
            f"{stable_tokens}/{final_tokens} {buffer.token_unit}s stable before the final step"
        )
    return {"per_clip": per_clip, **summarize_streaming(per_clip)}


def benchmark_stress(
    model: Any, stress_clips: Sequence[GoldenClip], engine_defaults: Mapping[str, object]
) -> dict[str, object]:
    """Decode the stress clips with language detection on; expose raw phantom outputs.

    ``emitted_text`` is what the engine outputs with its own default guards; ``unguarded_*``
    repeats the decode with every guard switched off. Only ``stress_01``..``stress_05`` hold
    no speech; ``stress_06`` contains real speech and must not count as a phantom.
    """
    per_clip: list[dict[str, object]] = []
    for clip in stress_clips:
        audio = _float_audio(clip)
        guarded = _decode(model, audio, None)
        unguarded = _decode(model, audio, None, **UNGUARDED_THRESHOLDS)
        phantom = bool(guarded.text.strip())
        per_clip.append(
            {
                "clip_id": clip.clip_id,
                "duration_sec": clip.duration_sec,
                "decode_ms": round(guarded.decode_ms, 2),
                "emitted_text": guarded.text,
                "phantom_output": phantom,
                "avg_logprob": guarded.avg_logprob,
                "no_speech_prob": guarded.no_speech_prob,
                "compression_ratio": guarded.compression_ratio,
                "detected_language": guarded.detected_language,
                "language_probability": guarded.language_probability,
                "segments": list(guarded.segments),
                "unguarded_text": unguarded.text,
                "unguarded": {
                    "phantom_output": bool(unguarded.text.strip()),
                    "decode_ms": round(unguarded.decode_ms, 2),
                    "avg_logprob": unguarded.avg_logprob,
                    "no_speech_prob": unguarded.no_speech_prob,
                    "compression_ratio": unguarded.compression_ratio,
                    "segments": list(unguarded.segments),
                },
            }
        )
        _log(
            f"  stress {clip.clip_id}: {guarded.decode_ms:.1f} ms, phantom={phantom}, "
            f"text={guarded.text.strip()!r}, no_speech_prob={guarded.no_speech_prob}"
        )
    analysis = analyze_stress_hallucinations(per_clip)
    analysis["unguarded_phantom_output_count"] = analyze_stress_hallucinations(
        per_clip, text_key="unguarded_text"
    )["phantom_output_count"]
    return {
        "language_mode": "auto (language=None)",
        "guarded_thresholds": {name: engine_defaults[name] for name in GUARD_OPTION_NAMES},
        "unguarded_thresholds": dict(UNGUARDED_THRESHOLDS),
        "per_clip": per_clip,
        **analysis,
    }


def benchmark_glossary(
    model: Any,
    speech_clips: Sequence[GoldenClip],
    clause_by_id: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """Re-decode the technical clips with the glossary prompt and compare term hits."""
    per_clip: list[dict[str, object]] = []
    for clip in (clip for clip in speech_clips if clip.clip_id in GLOSSARY_CLIP_IDS):
        baseline = clause_by_id[clip.clip_id]
        baseline_text = str(baseline["hypothesis"])
        baseline_hits = count_term_hits(baseline_text)
        prompted = _decode(
            model,
            _float_audio(clip),
            clip.source_lang,
            initial_prompt=GLOSSARY_PROMPT,
            hotwords=GLOSSARY_HOTWORDS,
        )
        per_clip.append(
            {
                "clip_id": clip.clip_id,
                "source_lang": clip.source_lang,
                "reference": clip.text,
                "terms_expected": count_term_hits(clip.text),
                "baseline": {
                    "hypothesis": baseline_text,
                    "decode_ms": baseline["decode_ms"],
                    "wer": baseline["wer"],
                    "cer": baseline["cer"],
                    "term_hits": baseline_hits,
                },
                "prompted": {
                    "hypothesis": prompted.text,
                    "decode_ms": round(prompted.decode_ms, 2),
                    "wer": _word_error_rate(clip.text, prompted.text, clip.source_lang),
                    "cer": round(compute_cer(clip.text, prompted.text, clip.source_lang), 4),
                    "term_hits": count_term_hits(prompted.text),
                },
            }
        )
        _log(
            f"  glossary {clip.clip_id}: term hits {sum(baseline_hits.values())} -> "
            f"{sum(count_term_hits(prompted.text).values())}"
        )
    return {"per_clip": per_clip, **summarize_glossary_probe(per_clip)}


def _is_out_of_memory(exc: BaseException) -> bool:
    return isinstance(exc, MemoryError) or "out of memory" in str(exc).lower()


def _safe_summary(monitor: VramPeakMonitor) -> ResourceSummary | None:
    try:
        return monitor.summary()
    except RuntimeError:  # the monitor was never entered: there is nothing to summarise
        return None


def engine_decode_options(transcribe: Callable[..., object]) -> dict[str, object]:
    """Options this benchmark leaves at the engine default, read from the installed engine."""
    parameters = inspect.signature(transcribe).parameters
    missing = [name for name in ENGINE_OPTION_NAMES if name not in parameters]
    if missing:
        raise RuntimeError(f"The installed faster-whisper transcribe() lacks the options {missing}")
    return {name: parameters[name].default for name in ENGINE_OPTION_NAMES}


def hoist_per_clip(
    candidate: Mapping[str, object], block_names: Sequence[str]
) -> dict[str, object]:
    """Move the per-clip rows of each benchmark block under one candidate-level ``per_clip`` key.

    Every block in ``benchmarks/asr_benchmark.json`` then holds only its aggregates, next to
    ``per_clip.<block>`` -- the key the Work Order's summary command drops, so that command
    prints the aggregates without the raw per-clip traces.
    """
    result = dict(candidate)
    per_clip: dict[str, object] = {}
    for name in block_names:
        block = dict(_as_mapping(result.get(name)))
        per_clip[name] = block.pop("per_clip")
        result[name] = block
    result["per_clip"] = per_clip
    return result


def run_faster_whisper_worker(clips: Sequence[GoldenClip]) -> dict[str, object]:
    """Load the model on CUDA and run every Candidate A benchmark inside the VRAM monitor."""
    import app

    app.register_cuda_dll_dirs()  # exactly once, before ctranslate2 / faster_whisper load
    import faster_whisper

    speech_clips = [clip for clip in clips if clip.category == "speech"]
    stress_clips = [clip for clip in clips if clip.category == "stress"]
    if len(speech_clips) != SPEECH_CLIP_COUNT or len(stress_clips) != STRESS_CLIP_COUNT:
        raise RuntimeError(
            f"The benchmark needs {SPEECH_CLIP_COUNT} speech and {STRESS_CLIP_COUNT} stress clips"
        )
    engine_defaults = engine_decode_options(faster_whisper.WhisperModel.transcribe)
    result: dict[str, object] = {
        "status": "error",
        "engine": "faster-whisper",
        "engine_version": metadata.version("faster-whisper"),
        "ctranslate2_version": metadata.version("ctranslate2"),
        "device": "cuda",
        "compute_type": "int8",
        "decode_options": {
            "beam_size": 1,
            "vad_filter": False,
            "condition_on_previous_text": False,
            "language": "clip.source_lang on speech clips, None on stress clips",
            **engine_defaults,
        },
        "warmup_clip_ids": list(WARMUP_CLIP_IDS),
        "streaming_step_ms": STREAM_STEP_MS,
        **ensure_faster_whisper_model(),
    }
    monitor = VramPeakMonitor(vram_budget_mb=ASR_VRAM_BUDGET_MB, interval_s=SAMPLE_INTERVAL_S)
    try:
        with monitor:  # model load + warm-up + the whole benchmark loop stay inside
            started = time.perf_counter()
            model = faster_whisper.WhisperModel(
                str(FASTER_WHISPER_DIR), device="cuda", compute_type="int8"
            )
            result["load_time_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
            _log(f"  model loaded in {result['load_time_ms']} ms")
            try:
                for clip_id in WARMUP_CLIP_IDS:
                    clip = next(item for item in speech_clips if item.clip_id == clip_id)
                    _decode(model, _float_audio(clip), clip.source_lang)  # untimed warm-up
                _log("  warm-up done (en_01, vi_01)")
                result["clause_commit"] = benchmark_clause_commit(model, speech_clips)
                result["streaming_local_agreement"] = benchmark_streaming(model, speech_clips)
                result["stress_clips"] = benchmark_stress(model, stress_clips, engine_defaults)
                clause_block = _as_mapping(result["clause_commit"])
                clause_by_id = {
                    str(clip["clip_id"]): clip
                    for clip in _as_sequence(clause_block.get("per_clip"))
                }
                result["glossary_probe"] = benchmark_glossary(model, speech_clips, clause_by_id)
                result["status"] = "ok"
            finally:
                del model  # drop the CUDA buffers before the process exits
    except Exception:
        summary = _safe_summary(monitor)
        if summary is not None:
            result["resources"] = summarize_resources(summary, monitor.gpu_name)
        raise
    result["resources"] = summarize_resources(monitor.summary(), monitor.gpu_name)
    return hoist_per_clip(result, PER_CLIP_BLOCKS)


# --------------------------------------------------------------------------------------
# Worker: Candidate B -- Qwen3-ASR-0.6B compatibility probe (no install, no GPU)
# --------------------------------------------------------------------------------------


def _pypi_json(package: str, version: str | None = None) -> dict[str, object]:
    import urllib.request

    url = (
        f"https://pypi.org/pypi/{package}/{version}/json"
        if version
        else f"https://pypi.org/pypi/{package}/json"
    )
    with urllib.request.urlopen(url, timeout=PYPI_REQUEST_TIMEOUT_S) as response:
        payload: object = json.load(response)
    return dict(_as_mapping(payload))


def _installed_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _pip_dry_run(package: str = QWEN_PACKAGE) -> dict[str, object]:
    """Ask pip what ``install --only-binary=:all:`` would do; nothing is installed."""
    command = [sys.executable, "-m", "pip", "install", "--dry-run", "--only-binary=:all:", package]
    completed = subprocess.run(
        command,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=PIP_DRY_RUN_TIMEOUT_S,
        check=False,
    )
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    would_install = [line for line in lines if line.startswith("Would install")]
    return {
        "command": subprocess.list2cmdline(command),
        "exit_code": completed.returncode,
        "would_install_line": would_install[-1] if would_install else "",
        "output_tail": lines[-3:],
    }


def run_qwen3_asr_probe() -> dict[str, object]:
    """Collect the facts that decide whether Candidate B can run cleanly on this machine."""
    from huggingface_hub import HfApi, hf_hub_download

    model = HfApi().model_info(QWEN_REPO, files_metadata=True)
    model_files = [
        {"name": sibling.rfilename, "size_bytes": int(sibling.size or 0)}
        for sibling in sorted(model.siblings, key=lambda sibling: sibling.rfilename)
    ]
    _log(
        f"  HF {QWEN_REPO} @ {model.sha}: {len(model_files)} files, "
        + ", ".join(
            f"{item['name']} ({int(item['size_bytes']) / 1e6:.2f} MB)" for item in model_files
        )
    )
    package_info = _as_mapping(_pypi_json(QWEN_PACKAGE).get("info"))
    package_version = str(package_info["version"])
    all_requirements = _as_str_list(package_info.get("requires_dist"))
    requirements = [item for item in all_requirements if "extra ==" not in item]
    transformers_pin = requirement_pin(requirements, "transformers")
    transformers_version = pinned_version(transformers_pin)
    hub_requirement = ""
    if transformers_version:
        transformers_info = _as_mapping(
            _pypi_json("transformers", transformers_version).get("info")
        )
        hub_requirement = next(
            (
                item
                for item in _as_str_list(transformers_info.get("requires_dist"))
                if item.lower().startswith("huggingface-hub")
            ),
            "",
        )

    dry_run = _pip_dry_run()
    _log(f"  {dry_run['command']} -> exit {dry_run['exit_code']}")
    _log(f"  {dry_run['would_install_line'] or '(pip planned no package)'}")
    planned = parse_would_install(str(dry_run["would_install_line"]))
    replacements = find_replacements(planned, _installed_version)
    torch_facts = (
        torch_wheel_facts(_pypi_json("torch", planned["torch"]))
        if "torch" in planned
        else torch_wheel_facts({})
    )
    vllm_requirement = next(
        (item for item in all_requirements if item.lower().startswith("vllm")), ""
    )
    vllm_pin = requirement_pin(all_requirements, "vllm")
    vllm_version = pinned_version(vllm_pin)
    vllm_files = (
        sorted(
            str(entry["filename"])
            for entry in _as_sequence(_pypi_json("vllm", vllm_version).get("urls"))
        )
        if vllm_version
        else []
    )
    vllm_windows = [name for name in vllm_files if "win" in name.lower()]
    _log(
        f"  torch wheel for cp312/win_amd64: {torch_facts['wheel']}; CUDA requirements active "
        f"on Windows: {len(list(torch_facts['cuda_requirements_on_this_platform']))}"
    )
    _log(
        f"  vLLM {vllm_version or '(not pinned)'}: {len(vllm_files)} PyPI files, "
        f"Windows wheels {len(vllm_windows)}"
    )
    readme_path = Path(hf_hub_download(QWEN_REPO, "README.md"))
    streaming_quote = re.search(
        r"[^.]*streaming inference is only available with the vLLM backend[^.]*\.",
        readme_path.read_text(encoding="utf-8"),
    )
    model_card_quote = streaming_quote.group(0).strip() if streaming_quote else "(quote not found)"
    _log(f"  model card: {model_card_quote}")

    backend_requirements = requirements_txt_entries(REPO_ROOT / "backend" / "requirements.txt")
    blockers: list[str] = []
    if not planned or int(dry_run["exit_code"]) != 0:
        blockers.append(
            f"`{dry_run['command']}` exited with {dry_run['exit_code']} and planned no package, "
            "so qwen-asr cannot be installed from prebuilt wheels"
        )
    if vllm_files and not vllm_windows:
        source = (
            f'model card: "{model_card_quote}"'
            if streaming_quote
            else "the streaming statement was not found in the model card"
        )
        blockers.append(
            f"streaming inference needs the vLLM backend ({source}), but the optional extra "
            f"`{vllm_requirement}` resolves to {len(vllm_files)} PyPI file(s) and none is a "
            "Windows wheel"
        )
    if "torch" in planned and not bool(torch_facts["cuda_enabled"]):
        blockers.append(
            f"the only {torch_facts['wheel']} wheel pip can choose is CPU-only: its CUDA "
            "requirements are declared for platform_system == 'Linux' only, so no real-GPU "
            "NVML measurement is possible from a wheel-only install"
        )
    listed = [
        f"{name} (`{backend_requirements[name]}`)"
        for name in sorted(backend_requirements)
        if any(item["name"] == name for item in replacements)
    ]
    if replacements:
        described = ", ".join(
            f"{item['name']} {item['installed']} -> {item['planned']} ({item['direction']})"
            for item in replacements
        )
        blocker = (
            f"installing {QWEN_PACKAGE}=={package_version} into the shared project .venv is "
            f"not a clean add-on: pip plans {len(planned)} packages and would downgrade "
            f"{len(replacements)} already-installed package(s) ({described})"
        )
        if listed:
            blocker += f"; {', '.join(listed)} is declared in backend/requirements.txt"
        if any(item["name"] == "huggingface-hub" for item in replacements):
            blocker += (
                f"; the downgrade comes from {transformers_pin} requiring {hub_requirement} "
                f"while this environment runs huggingface-hub "
                f"{_installed_version('huggingface-hub')}"
            )
        blockers.append(blocker)
    if not blockers:
        raise RuntimeError(
            "The Qwen3-ASR compatibility probe found no blocker, but its runtime is not "
            "installed and this script never installs packages; install the approved runtime "
            "first (Work Order P1-T02 section 5.3, Path 1)."
        )
    for blocker in blockers:
        _log(f"  blocker: {blocker}")

    cuda_requirements = "; ".join(str(item) for item in list(torch_facts["cuda_requirements"]))
    evidence = "\n".join(
        [
            f"[1] HF {QWEN_REPO} @ {model.sha}: "
            + ", ".join(
                f"{item['name']} {int(item['size_bytes']) / 1e6:.2f} MB" for item in model_files
            ),
            f"[2] PyPI {QWEN_PACKAGE} {package_version} requires: {', '.join(requirements)}",
            f"[3] {transformers_pin or 'transformers'} requires "
            f"{hub_requirement or 'no huggingface-hub pin'} (installed huggingface-hub: "
            f"{_installed_version('huggingface-hub')})",
            f"[4] `{dry_run['command']}` -> exit {dry_run['exit_code']}; "
            f"{dry_run['would_install_line']}",
            f"[5] torch {torch_facts['wheel']} ({torch_facts['size_bytes']} bytes); "
            f"CUDA requirements: {cuda_requirements or 'none'}",
            f"[6] PyPI vllm {vllm_version or '(not pinned)'}: {len(vllm_files)} file(s) "
            f"{vllm_files or 'none'}; Windows wheels: {vllm_windows or 'none'}",
            f"[7] Model card: {model_card_quote}",
            "[8] backend/requirements.txt declares: "
            + (", ".join(listed) or "none of the packages pip would replace"),
        ]
    )
    return {
        "status": "skipped_incompatible",
        "model_repo": QWEN_REPO,
        "model_revision": model.sha,
        "model_files": model_files,
        "runtime_package": f"{QWEN_PACKAGE}=={package_version}",
        "reason": " | ".join(blockers),
        "probe_evidence": evidence,
        "probe": {
            "pip_dry_run": dry_run,
            "planned_packages": len(planned),
            "would_replace": replacements,
            "torch": torch_facts,
            "vllm_requirement": vllm_requirement,
            "vllm_files": vllm_files,
            "vllm_windows_wheels": vllm_windows,
            "requirements": requirements,
            "huggingface_hub_requirement": hub_requirement,
            "downgraded_packages_declared_in_backend": listed,
        },
    }


# --------------------------------------------------------------------------------------
# Worker entry point
# --------------------------------------------------------------------------------------


def run_worker(candidate: str, manifest_path: Path, worker_output: Path) -> int:
    """Run one candidate in this (child) process and write its result for the parent."""
    os.environ.setdefault("HF_HOME", str(REPO_ROOT / "models" / "hf-cache"))
    _configure_streams()
    exit_code = 1
    try:
        if candidate == FASTER_WHISPER_NAME:
            result: dict[str, object] = run_faster_whisper_worker(
                load_golden_manifest(manifest_path)
            )
        else:
            result = run_qwen3_asr_probe()
        exit_code = 0 if result.get("status") in ("ok", "skipped_incompatible") else 1
    except Exception as exc:
        _log(traceback.format_exc())
        result = {
            "status": "oom" if _is_out_of_memory(exc) else "error",
            "reason": f"{type(exc).__name__}: {exc}",
        }
    worker_output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"  worker {candidate} finished with status {result.get('status')!r}")
    return exit_code


# --------------------------------------------------------------------------------------
# Parent: isolated subprocess per candidate, VRAM release check, result assembly
# --------------------------------------------------------------------------------------


def build_worker_command(candidate: str, manifest_path: Path, worker_output: Path) -> list[str]:
    """Command line that re-launches this script as the isolated worker of one candidate."""
    return [
        sys.executable,
        "-u",
        str(Path(__file__).resolve()),
        "--worker",
        "--candidate",
        candidate,
        "--manifest",
        str(manifest_path),
        "--worker-output",
        str(worker_output),
    ]


def worker_environment() -> dict[str, str]:
    """Child environment: model weights and caches stay under ``D:\\BTL\\models``."""
    env = dict(os.environ)
    env.setdefault("HF_HOME", str(REPO_ROOT / "models" / "hf-cache"))
    return env


@dataclass(frozen=True, slots=True)
class WorkerProcessOutcome:
    exit_code: int
    timed_out: bool
    wall_ms: float
    log_lines: int


def _run_worker_process(
    command: Sequence[str], env: Mapping[str, str], label: str
) -> WorkerProcessOutcome:
    """Run one worker to completion, echoing its output with a label in front of every line."""
    started = time.perf_counter()
    process = subprocess.Popen(
        list(command),
        cwd=str(REPO_ROOT),
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    expired = threading.Event()

    def kill_on_timeout() -> None:
        expired.set()
        process.kill()

    watchdog = threading.Timer(WORKER_TIMEOUT_S, kill_on_timeout)
    watchdog.daemon = True
    watchdog.start()
    log_lines = 0
    stdout = process.stdout
    assert stdout is not None  # guaranteed by stdout=subprocess.PIPE
    for raw_line in stdout:
        log_lines += 1
        _log(f"[{label}] {raw_line.rstrip()}")
    returncode = process.wait()
    watchdog.cancel()
    return WorkerProcessOutcome(
        exit_code=returncode,
        timed_out=expired.is_set(),
        wall_ms=round((time.perf_counter() - started) * 1000.0, 1),
        log_lines=log_lines,
    )


def wait_for_vram_release(
    collector: Any,
    baseline_mb: float,
    timeout_s: float = GPU_RELEASE_TIMEOUT_S,
    tolerance_mb: float = GPU_RELEASE_TOLERANCE_MB,
) -> tuple[float, bool]:
    """Poll NVML until the GPU hands back the memory a worker held (or time runs out)."""
    deadline = time.monotonic() + timeout_s
    used_mb = float(collector.snapshot().vram_used_mb)
    while used_mb > baseline_mb + tolerance_mb and time.monotonic() < deadline:
        time.sleep(0.1)
        used_mb = float(collector.snapshot().vram_used_mb)
    return used_mb, used_mb <= baseline_mb + tolerance_mb


def _read_worker_result(worker_output: Path, outcome: WorkerProcessOutcome) -> dict[str, object]:
    if worker_output.is_file():
        loaded: object = json.loads(worker_output.read_text(encoding="utf-8"))
        return dict(_as_mapping(loaded))
    if outcome.timed_out:
        return {
            "status": "timeout",
            "reason": f"worker exceeded {WORKER_TIMEOUT_S:.0f} s and was killed",
        }
    return {
        "status": "error",
        "reason": f"worker exited with {outcome.exit_code} without a result file",
    }


def run_benchmark(candidate_arg: str, manifest_path: Path, output_path: Path) -> dict[str, object]:
    """Parent entry point: one isolated child per candidate, then merge and write the result."""
    load_golden_manifest(manifest_path)  # fail before any GPU process is started
    selected = CANDIDATE_ORDER if candidate_arg == "all" else (candidate_arg,)
    collector = HardwareTelemetryCollector(vram_budget_mb=SYSTEM_VRAM_BUDGET_MB)
    results: dict[str, dict[str, object]] = {}
    try:
        baseline = collector.snapshot()
        _log(
            f"GPU: {baseline.gpu_name} | system VRAM before any worker: {baseline.vram_used_mb} MB"
        )
        with tempfile.TemporaryDirectory(prefix="v2v_bench_asr_") as temp_dir:
            for index, candidate in enumerate(selected):
                key = CANDIDATE_KEYS[candidate]
                worker_output = Path(temp_dir) / f"{candidate}.worker.json"
                _log(f"=== {key}: starting isolated worker process ===")
                outcome = _run_worker_process(
                    build_worker_command(candidate, manifest_path, worker_output),
                    worker_environment(),
                    candidate,
                )
                results[key] = _read_worker_result(worker_output, outcome)
                settled_mb, released = wait_for_vram_release(collector, baseline.vram_used_mb)
                results[key]["process_isolation"] = {
                    "isolated_subprocess": True,
                    "exit_code": outcome.exit_code,
                    "timed_out": outcome.timed_out,
                    "wall_ms": outcome.wall_ms,
                    "log_lines": outcome.log_lines,
                    "parent_baseline_vram_mb": baseline.vram_used_mb,
                    "settled_vram_mb": settled_mb,
                    "returned_to_baseline": released,
                }
                _log(
                    f"=== {key}: {results[key].get('status')} | VRAM after worker "
                    f"{settled_mb} MB (baseline {baseline.vram_used_mb} MB, "
                    f"released={released}) ==="
                )
                if not released:
                    for remaining in selected[index + 1 :]:
                        results[CANDIDATE_KEYS[remaining]] = {
                            "status": "skipped_gpu_not_released",
                            "reason": (
                                f"{key} exited but GPU memory stayed at {settled_mb} MB instead of "
                                f"returning to {baseline.vram_used_mb} MB"
                            ),
                        }
                    break
    finally:
        collector.close()

    payload: dict[str, object] = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "gpu": baseline.gpu_name,
        "asr_vram_budget_mb": ASR_VRAM_BUDGET_MB,
        "system_vram_budget_mb": SYSTEM_VRAM_BUDGET_MB,
        "manifest": _display_path(manifest_path),
        "benchmark_script_sha256": script_fingerprint(),
        "parent_baseline_vram_mb": baseline.vram_used_mb,
        "candidates": results,
        "comparison_summary": build_comparison_summary(results),
    }
    write_benchmark_report(output_path, payload)  # written even when a candidate failed
    return payload


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _p50_p95(block: object) -> str:
    stats = _as_mapping(block)
    return f"{float(stats['p50_ms']):.0f}/{float(stats['p95_ms']):.0f} ms"


def print_summary(payload: Mapping[str, object], output_path: Path) -> None:
    """Compact console digest; the JSON file holds every per-clip detail."""
    whisper = _as_mapping(_as_mapping(payload["candidates"]).get(FASTER_WHISPER_KEY, {}))
    qwen = _as_mapping(_as_mapping(payload["candidates"]).get(QWEN_KEY, {}))
    _log("")
    _log(f"ASR benchmark written -> {_display_path(output_path)}")
    _log(f"GPU: {payload['gpu']}")
    if whisper.get("status") == "ok":
        clause = _as_mapping(whisper["clause_commit"])
        streaming = _as_mapping(whisper["streaming_local_agreement"])
        resources = _as_mapping(whisper["resources"])
        stress = _as_mapping(whisper["stress_clips"])
        glossary = _as_mapping(whisper["glossary_probe"])
        _log(
            f"{FASTER_WHISPER_KEY}: status ok | VI WER {clause['vi_mean_wer']} | "
            f"EN WER {clause['en_mean_wer']} | ZH CER {clause['zh_mean_cer']} | "
            f"clause p50/p95 {_p50_p95(clause['overall_latency'])} | mean RTF {clause['mean_rtf']}"
        )
        _log(
            f"  short clauses {_p50_p95(clause['short_clause_latency'])} | balanced "
            f"{_p50_p95(clause['balanced_sentence_latency'])} | tail commit "
            f"{_p50_p95(streaming['tail_commit_latency'])} (SLA <= "
            f"{TAIL_COMMIT_SLA_MS:.0f} ms: p50 {streaming['tail_commit_p50_within_sla']}, "
            f"p95 {streaming['tail_commit_p95_within_sla']}) | partial step median "
            f"{streaming['first_partial_step_ms']} ms"
        )
        if streaming.get("first_commit_latency") is not None:
            _log(
                f"  first stable partial (simulated clock) "
                f"{_p50_p95(streaming['first_commit_latency'])} | stable before the final "
                f"(end-of-audio) decode: "
                f"{float(streaming['mean_committed_fraction_before_final_step']) * 100:.1f}% "
                f"(final flush revised an earlier commit on "
                f"{streaming['flush_revised_commit_count']} clips)"
            )
        _log(
            f"  VRAM baseline {resources['baseline_vram_mb']} MB, "
            f"peak {resources['peak_vram_mb']} MB, delta {resources['delta_vram_mb']} MB "
            f"(<= {ASR_VRAM_BUDGET_MB:.0f} MB ASR ceiling: {resources['within_asr_budget']}) | "
            f"phantom outputs {stress['phantom_output_count']}/{len(PHANTOM_CLIP_IDS)} "
            f"(unguarded {stress.get('unguarded_phantom_output_count')}) | "
            f"glossary hits {glossary['term_hits_before']} -> {glossary['term_hits_after']} "
            f"of {glossary['term_opportunities']}"
        )
    else:
        _log(f"{FASTER_WHISPER_KEY}: {whisper.get('status')} - {whisper.get('reason')}")
    _log(f"{QWEN_KEY}: {qwen.get('status')} - {str(qwen.get('reason', ''))[:400]}")
    summary = _as_mapping(payload["comparison_summary"])
    _log(f"recommended_candidate: {summary['recommended_candidate']}")


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark GPU ASR candidates on the Golden Benchmark dataset (P1-T02)."
    )
    parser.add_argument(
        "--candidate",
        choices=(*CANDIDATE_ORDER, "all"),
        default="all",
        help="which candidate to benchmark (default: all, each in its own subprocess)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=REPO_ROOT / "benchmarks" / "golden_manifest.json",
        help="Golden Benchmark manifest",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "benchmarks" / "asr_benchmark.json",
        help="where the merged benchmark result is written",
    )
    parser.add_argument(
        "--worker", action="store_true", help="internal: run one candidate for the parent process"
    )
    parser.add_argument(
        "--worker-output",
        type=Path,
        help="internal: file a worker writes its JSON result to",
    )
    args = parser.parse_args(argv)
    _configure_streams()
    if args.worker:
        if args.candidate == "all" or args.worker_output is None:
            parser.error("--worker needs a single --candidate and a --worker-output file")
        return run_worker(args.candidate, args.manifest, args.worker_output)
    try:
        payload = run_benchmark(args.candidate, args.manifest, args.output)
        # The file is already on disk for diagnosis; every candidate that is present is
        # checked, and a full run must carry both of them.
        validate_benchmark_results(payload, require_all=args.candidate == "all")
    except BenchSchemaError as exc:  # a failed or malformed candidate never exits with 0
        _log(f"RESULT INVALID: {exc}")
        return 1
    print_summary(payload, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
