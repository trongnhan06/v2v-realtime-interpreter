"""Joint co-residency, ASR precision sweep and overlapped E2E proof for P1-T05.

* **Part A** runs three isolated ``faster-whisper`` subprocesses (``int8``,
  ``int8_float16``, ``float16``) over the 12 Golden ``short_clause`` clips with the
  latency-locked decode settings (``beam_size=1``, ``temperature=0.0``,
  ``without_timestamps=True``) and ranks them by speed under a VRAM ceiling.
* **Part B** keeps CPU Silero VAD v5, GPU ASR, the isolated GPU
  ``llama-server.exe`` MT engine and the CPU Piper TTS router resident at the same
  time, sampling VRAM every 50 ms against the 4.80 GB Constitution ceiling.
* **Part C** measures the overlapped ``VAD -> ASR -> streamed MT -> clause detector
  -> CPU TTS`` pipeline on the Golden manifest, proves the no-speech VAD gate and
  compares Piper VI against ``VieNeu-TTS v3 Nano`` under the same co-residency.

Nothing here is simulated: every latency, VRAM figure, WER/CER, chrF and audio
level comes from the real run on the RTX 3050 6 GB + i7-13620H workstation.

Usage (project interpreter)::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\bench_joint.py --mode all
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import importlib
import json
import logging
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

import httpx
import numpy as np

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from benchmarks.bench_mt import (  # noqa: E402
    HY_MT_SPEC,
    LlamaServer,
    PairRequest,
    build_request_body,
    compute_chrf,
    find_llama_server_pids,
    measure_baseline_vram_mb,
    wait_for_vram_release,
)
from benchmarks.bench_tts import (  # noqa: E402
    SHERPA_SPECS,
    SherpaSpec,
    analyze_float_audio,
    ensure_sherpa_model,
)
from benchmarks.harness import (  # noqa: E402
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

os.environ.setdefault("HF_HOME", str(_REPO_ROOT / "models" / "hf-cache"))

_LOGGER: Final[logging.Logger] = logging.getLogger("bench_joint")

SCHEMA_VERSION: Final[str] = "p1-t05-joint-v1"
SCRIPT_PATH: Final[Path] = Path(__file__).resolve()
MANIFEST_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "golden_manifest.json"
OUTPUT_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "joint_benchmark.json"
ASR_MODEL_DIR: Final[Path] = _REPO_ROOT / "models" / "asr" / "faster-whisper-large-v3-turbo"
LLAMA_SERVER_PATH: Final[Path] = _REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_GGUF_PATH: Final[Path] = _REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"
MT_PORT: Final[int] = 8081
MT_BASE_URL: Final[str] = f"http://127.0.0.1:{MT_PORT}"
VIENEU_RUNTIME: Final[Path] = _REPO_ROOT / "models" / "tts" / "vieneu" / "runtime"
VIENEU_VOICE: Final[str] = "Minh Quân"
VIENEU_STEPS: Final[int] = 4

SYSTEM_VRAM_BUDGET_MB: Final[float] = 4800.0
ASR_SWEEP_VRAM_BUDGET_MB: Final[float] = 2200.0
VRAM_SAMPLE_INTERVAL_S: Final[float] = 0.05
VRAM_RETURN_TOLERANCE_MB: Final[float] = 24.0
VRAM_RETURN_TIMEOUT_S: Final[float] = 20.0
QUALITY_TOLERANCE: Final[float] = 0.02
TTFA_P50_TARGET_MS: Final[float] = 850.0
TTFA_P95_TARGET_MS: Final[float] = 1000.0
TTS_THREADS: Final[int] = 4
VAD_THRESHOLD: Final[float] = 0.5
VAD_MIN_SPEECH_FRAMES: Final[int] = 8
VAD_FRAME_SAMPLES: Final[int] = 512
HTTP_TIMEOUT_S: Final[float] = 180.0
WORKER_TIMEOUT_S: Final[float] = 3600.0
LOG_TAIL_CHARS: Final[int] = 2_000

COMPUTE_TYPES: Final[tuple[str, ...]] = ("int8", "int8_float16", "float16")
TARGET_ORDER: Final[tuple[str, ...]] = ("en", "zh", "vi")
SHORT_CLAUSE_IDS: Final[tuple[str, ...]] = tuple(
    f"{language}_{index:02d}" for language in ("vi", "en", "zh") for index in range(1, 5)
)
BALANCED_TURNS: Final[tuple[tuple[str, str], ...]] = (
    ("vi_05", "en"),
    ("vi_06", "zh"),
    ("en_05", "vi"),
    ("en_06", "zh"),
    ("zh_05", "vi"),
    ("zh_06", "en"),
)
VIENEU_TURN_IDS: Final[tuple[str, ...]] = (
    "en_01",
    "en_02",
    "en_03",
    "en_04",
    "zh_01",
    "zh_02",
    "zh_03",
    "zh_04",
)
STRESS_GATE_IDS: Final[tuple[str, ...]] = (
    "stress_01_silence",
    "stress_02_hvac_hum",
    "stress_03_keyboard_clicks",
    "stress_04_hold_chime",
    "stress_05_short_transient",
)
REQUIRED_GATED_IDS: Final[tuple[str, ...]] = ("stress_01_silence", "stress_02_hvac_hum")

_ROUNDING_DIGITS: Final[int] = 2
_PUNCT_CHARS: Final[frozenset[str]] = frozenset(".,!?;:，。！？；：")
#: ``(punct_limit, soft_limit)`` per ``(mode, language)``; CJK counts characters,
#: ``vi`` / ``en`` count words.
_CLAUSE_LIMITS: Final[dict[tuple[str, str], tuple[int, int]]] = {
    ("ultra_fast", "vi"): (3, 6),
    ("ultra_fast", "en"): (3, 6),
    ("ultra_fast", "zh"): (5, 10),
    ("balanced", "vi"): (5, 10),
    ("balanced", "en"): (5, 10),
    ("balanced", "zh"): (9, 18),
}
_TURN_STAGE_KEYS: Final[tuple[str, ...]] = (
    "vad_ms",
    "asr_ms",
    "mt_ttft_ms",
    "mt_first_clause_ms",
    "mt_total_ms",
    "tts_first_chunk_ms",
    "processing_ttfa_ms",
    "total_e2e_ms",
    "overlap_saved_ms",
)


class JointBenchmarkError(ValueError):
    """Raised when a payload, result or configuration breaks the P1-T05 contract."""


# --------------------------------------------------------------------------------------
# Pure helpers (unit-tested by tests/test_bench_joint.py)
# --------------------------------------------------------------------------------------


class IncrementalClauseDetector:
    """Emit the first speakable phrase as soon as the streamed MT text allows it.

    ``ultra_fast`` splits after 3 words (5 CJK characters) of punctuation-backed
    text, or at the last whitespace once 6 words (10 CJK characters) are buffered;
    ``balanced`` raises those bounds to 5/10 words (9/18 characters). A soft split
    never cuts inside a Latin/Vietnamese word: it waits for the delta to end on a
    whitespace or punctuation mark. After the first clause, the soft bound doubles so
    the remaining tail stays smooth.
    """

    def __init__(
        self, target_lang: str, mode: Literal["ultra_fast", "balanced"] = "ultra_fast"
    ) -> None:
        language = target_lang.split("-")[0].strip().lower()
        if language not in {"vi", "en", "zh"}:
            raise ValueError(f"Unsupported target language {target_lang!r}")
        if mode not in {"ultra_fast", "balanced"}:
            raise ValueError(f"Unsupported clause mode {mode!r}")
        self.target_lang: Final[str] = language
        self.mode: Final[str] = mode
        self._punct_limit, self._soft_limit = _CLAUSE_LIMITS[(mode, language)]
        self._buffer = ""
        self._first_emitted = False

    @property
    def buffer(self) -> str:
        return self._buffer

    @property
    def first_emitted(self) -> bool:
        return self._first_emitted

    def feed(self, token_delta: str) -> list[str]:
        """Append one streamed delta and return every clause that became ready."""
        if not isinstance(token_delta, str):
            raise TypeError(f"token_delta must be a str, got {type(token_delta).__name__}")
        self._buffer += token_delta
        clauses: list[str] = []
        while (split := self._split_once()) is not None:
            clause, remainder = split
            clauses.append(clause)
            self._buffer = remainder
            self._first_emitted = True
        return clauses

    def flush(self) -> str | None:
        """Return the remaining non-empty stripped tail at end of stream."""
        tail = self._buffer.strip()
        self._buffer = ""
        if not tail:
            return None
        self._first_emitted = True
        return tail

    def _split_once(self) -> tuple[str, str] | None:
        text = self._buffer
        if not text.strip():
            return None
        punct_end = self._punctuation_boundary(text)
        if punct_end is not None:
            clause = text[:punct_end].strip()
            if clause:
                return clause, text[punct_end:].lstrip()
            return None
        soft_limit = self._soft_limit * 2 if self._first_emitted else self._soft_limit
        if self._measure(text) < soft_limit:
            return None
        if self.target_lang == "zh":
            return self._cjk_soft_split(text, soft_limit)
        return self._latin_soft_split(text, soft_limit)

    def _punctuation_boundary(self, text: str) -> int | None:
        for index, char in enumerate(text):
            if char in _PUNCT_CHARS and self._measure(text[:index]) >= self._punct_limit:
                return index + 1
        return None

    def _latin_soft_split(self, text: str, soft_limit: int) -> tuple[str, str] | None:
        stripped = text.rstrip()
        if not stripped or stripped[-1] not in _PUNCT_CHARS and not text[-1].isspace():
            return None
        cut = stripped.rfind(" ")
        if cut <= 0 or self._measure(stripped[:cut]) < soft_limit:
            return None
        return stripped[:cut].strip(), text[cut:].lstrip()

    @staticmethod
    def _cjk_soft_split(text: str, soft_limit: int) -> tuple[str, str] | None:
        seen = 0
        for index, char in enumerate(text):
            if char.isspace():
                continue
            seen += 1
            if seen >= soft_limit:
                clause = text[: index + 1].strip()
                if clause:
                    return clause, text[index + 1 :].lstrip()
                return None
        return None

    def _measure(self, text: str) -> int:
        stripped = text.strip()
        if not stripped:
            return 0
        if self.target_lang == "zh":
            return len("".join(stripped.split()))
        return len(stripped.split())


def pad_to_frame_multiple(
    samples: np.ndarray, frame_samples: int = VAD_FRAME_SAMPLES
) -> np.ndarray:
    """Zero-pad ``float32`` audio to a whole number of Silero frames (32 ms each)."""
    if frame_samples <= 0:
        raise ValueError(f"frame_samples must be greater than 0, got {frame_samples}")
    array = np.asarray(samples, dtype=np.float32)
    if array.ndim != 1:
        raise ValueError(f"Expected mono 1-D audio, got shape {array.shape}")
    remainder = array.size % frame_samples
    if remainder == 0:
        return array
    return np.pad(array, (0, frame_samples - remainder))


def analyze_speech_probabilities(
    probabilities: np.ndarray,
    *,
    threshold: float = VAD_THRESHOLD,
    min_speech_frames: int = VAD_MIN_SPEECH_FRAMES,
) -> dict[str, float | int | bool]:
    """Turn one Silero probability trace into the VAD gate decision.

    Speech is only committed after ``min_speech_frames`` consecutive frames at or
    above ``threshold`` (8 x 32 ms = 256 ms), so a click or a chime can never open
    the ASR gate on its own.
    """
    if not 0.0 <= threshold <= 1.0:
        raise ValueError(f"threshold must be in [0, 1], got {threshold}")
    if min_speech_frames < 1:
        raise ValueError(f"min_speech_frames must be at least 1, got {min_speech_frames}")
    trace = np.asarray(probabilities, dtype=np.float64).reshape(-1)
    if trace.size == 0:
        return {
            "frames": 0,
            "max_probability": 0.0,
            "speech_ratio": 0.0,
            "longest_speech_frames": 0,
            "speech_detected": False,
        }
    if not np.all(np.isfinite(trace)):
        raise ValueError("VAD probabilities contain NaN or infinite values")
    above = trace >= threshold
    longest = run = 0
    for flag in above:
        run = run + 1 if flag else 0
        longest = max(longest, run)
    return {
        "frames": int(trace.size),
        "max_probability": round(float(trace.max()), 4),
        "speech_ratio": round(float(above.mean()), 4),
        "longest_speech_frames": int(longest),
        "speech_detected": bool(longest >= min_speech_frames),
    }


def evaluate_silero_vad(
    audio: np.ndarray,
    vad_model: Any,
    *,
    threshold: float = VAD_THRESHOLD,
    min_speech_frames: int = VAD_MIN_SPEECH_FRAMES,
) -> dict[str, float | int | bool]:
    """Run CPU Silero on 512-sample padded audio and return the gate decision."""
    padded = pad_to_frame_multiple(audio)
    probabilities = vad_model(padded, num_samples=VAD_FRAME_SAMPLES)
    return {
        **analyze_speech_probabilities(
            probabilities, threshold=threshold, min_speech_frames=min_speech_frames
        ),
        "padded_samples": int(padded.size),
        "threshold": threshold,
    }


def candidate_delta_vram_mb(candidate: dict[str, Any]) -> float | None:
    """Delta VRAM of one sweep candidate, read from the row or its ``resources`` block."""
    delta = candidate.get("delta_vram_mb")
    if delta is None:
        resources = candidate.get("resources")
        if isinstance(resources, dict):
            delta = resources.get("delta_vram_mb")
    if delta is None:
        return None
    return float(delta)


def select_winning_compute_type(candidates: Sequence[dict[str, Any]]) -> str:
    """Pick the fastest ASR precision inside the VRAM and quality tolerances.

    ``int8`` defines the quality baseline; a candidate qualifies when it finished
    (``status == "ok"``), stays at or below ``2200 MB`` delta VRAM and does not lose
    more than ``0.02`` absolute error against ``int8``. Ties break on lower ``p95``
    decode time and then on lower VRAM. When nothing besides ``int8`` qualifies, the
    sweep falls back to ``int8``.
    """
    by_type = {str(candidate["compute_type"]): candidate for candidate in candidates}
    if "int8" not in by_type:
        raise JointBenchmarkError("the ASR sweep must contain the int8 baseline")
    baseline_error = float(by_type["int8"]["mean_error_rate"])
    eligible: list[tuple[float, float, float, str]] = []
    for candidate in candidates:
        if candidate.get("status") != "ok":
            continue
        delta_vram_mb = candidate_delta_vram_mb(candidate)
        if delta_vram_mb is None or delta_vram_mb > ASR_SWEEP_VRAM_BUDGET_MB:
            continue
        if float(candidate["mean_error_rate"]) > baseline_error + QUALITY_TOLERANCE:
            continue
        eligible.append(
            (
                float(candidate["p50_ms"]),
                float(candidate["p95_ms"]),
                delta_vram_mb,
                str(candidate["compute_type"]),
            )
        )
    if not eligible:
        return "int8"
    return min(eligible)[3]


@dataclass(frozen=True, slots=True)
class TurnSpec:
    """One directed translation turn over the Golden manifest."""

    clip_id: str
    target_lang: str


def build_short_clause_turns(clips: Sequence[GoldenClip]) -> list[TurnSpec]:
    """24 turns: every ``short_clause`` clip translated into the two other languages."""
    by_id = {clip.clip_id: clip for clip in clips}
    turns: list[TurnSpec] = []
    for clip_id in SHORT_CLAUSE_IDS:
        clip = by_id[clip_id]
        for target_lang in TARGET_ORDER:
            if target_lang == clip.source_lang:
                continue
            turns.append(TurnSpec(clip_id=clip_id, target_lang=target_lang))
    return turns


def build_balanced_turns() -> list[TurnSpec]:
    """The six long single-clause turns used for the balanced overlap check."""
    return [TurnSpec(clip_id=clip_id, target_lang=target) for clip_id, target in BALANCED_TURNS]


def _latency_block(values: Sequence[float]) -> dict[str, float | int]:
    stats = asdict(compute_percentiles([float(value) for value in values]))
    return {
        "count": int(stats["count"]),
        "min_ms": round(float(stats["min_ms"]), 3),
        "mean_ms": round(float(stats["mean_ms"]), 3),
        "p50_ms": round(float(stats["p50_ms"]), 3),
        "p95_ms": round(float(stats["p95_ms"]), 3),
        "max_ms": round(float(stats["max_ms"]), 3),
    }


def aggregate_turns(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate real per-turn traces into stage percentiles and quality rates."""
    if not rows:
        raise ValueError("cannot aggregate an empty turn list")
    summary: dict[str, Any] = {"turns": len(rows)}
    for key in _TURN_STAGE_KEYS:
        summary[key] = _latency_block([float(row[key]) for row in rows])
    ttfa = summary["processing_ttfa_ms"]
    summary["ttfa_p50_target_ms"] = TTFA_P50_TARGET_MS
    summary["ttfa_p95_target_ms"] = TTFA_P95_TARGET_MS
    summary["ttfa_p50_met"] = bool(ttfa["p50_ms"] < TTFA_P50_TARGET_MS)
    summary["ttfa_p95_met"] = bool(ttfa["p95_ms"] < TTFA_P95_TARGET_MS)
    summary["mean_chrf"] = round(statistics.fmean(float(row["chrf_score"]) for row in rows), 4)
    summary["audio_valid_rate"] = round(
        sum(bool(row["audio_valid"]) for row in rows) / len(rows), 4
    )
    summary["prompt_cache_hit_rate"] = round(
        sum(bool(row["prompt_cache_hit"]) for row in rows) / len(rows), 4
    )
    summary["mean_clauses_emitted"] = round(
        statistics.fmean(float(row["clauses_emitted"]) for row in rows), 2
    )
    return summary


def aggregate_by_direction(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """One aggregate block per ``source->target`` direction."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["direction"]), []).append(row)
    return {direction: aggregate_turns(group) for direction, group in sorted(grouped.items())}


def summarize_resources(summary: ResourceSummary) -> dict[str, float | int | bool]:
    return {
        "samples": summary.samples,
        "baseline_vram_mb": round(summary.baseline_vram_mb, _ROUNDING_DIGITS),
        "peak_vram_mb": round(summary.peak_vram_mb, _ROUNDING_DIGITS),
        "delta_vram_mb": round(summary.delta_vram_mb, _ROUNDING_DIGITS),
        "vram_budget_mb": summary.vram_budget_mb,
        "within_budget": summary.within_budget,
        "avg_cpu_percent": round(summary.avg_cpu_percent, _ROUNDING_DIGITS),
        "peak_cpu_percent": summary.peak_cpu_percent,
    }


def validate_joint_payload(payload: dict[str, Any], *, require_joint: bool = True) -> None:
    """Enforce every structural and scientific invariant the Work Order promises."""
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise JointBenchmarkError("unexpected schema_version")
    sweep = payload.get("asr_sweep")
    if not isinstance(sweep, dict):
        raise JointBenchmarkError("asr_sweep block is missing")
    compute_types = {str(candidate["compute_type"]) for candidate in sweep.get("candidates", [])}
    if compute_types != set(COMPUTE_TYPES):
        raise JointBenchmarkError(f"asr_sweep must cover {COMPUTE_TYPES}, got {compute_types}")
    if str(sweep.get("winner")) not in compute_types:
        raise JointBenchmarkError("asr_sweep.winner must name one of the swept compute types")
    if not require_joint:
        return
    joint = payload.get("joint")
    if not isinstance(joint, dict):
        raise JointBenchmarkError("joint block is missing")
    if joint.get("status") != "ok":
        raise JointBenchmarkError(f"joint worker status is {joint.get('status')!r}")
    _validate_gate(joint)
    _validate_turn_block(joint, "short_clause_e2e", expected=24, per_direction=4)
    _validate_turn_block(joint, "balanced_e2e", expected=6, per_direction=1)
    _validate_vieneu(joint)
    resources = joint.get("resources")
    if not isinstance(resources, dict):
        raise JointBenchmarkError("joint.resources block is missing")
    if float(resources["peak_vram_mb"]) > SYSTEM_VRAM_BUDGET_MB:
        raise JointBenchmarkError("system peak VRAM exceeds the 4800 MB ceiling")
    if joint.get("vram_returned_to_baseline") is not True:
        raise JointBenchmarkError("VRAM did not return to the parent baseline")
    teardown = joint.get("teardown")
    if not isinstance(teardown, dict) or teardown.get("residual_llama_server_pids") != []:
        raise JointBenchmarkError("llama-server leaked past teardown")


def _validate_gate(joint: dict[str, Any]) -> None:
    gate = joint.get("vad_stress_gate")
    if not isinstance(gate, list) or len(gate) != len(STRESS_GATE_IDS):
        raise JointBenchmarkError("vad_stress_gate must hold exactly the five stress clips")
    gated = {str(row["clip_id"]): row for row in gate}
    for clip_id in REQUIRED_GATED_IDS:
        row = gated.get(clip_id)
        if row is None or row.get("gated_before_asr") is not True:
            raise JointBenchmarkError(f"{clip_id} was not gated before ASR")
        if str(row.get("phantom_text") or "").strip():
            raise JointBenchmarkError(f"{clip_id} produced phantom text behind the gate")


def _validate_turn_block(
    joint: dict[str, Any], name: str, *, expected: int, per_direction: int
) -> None:
    block = joint.get(name)
    if not isinstance(block, dict) or not isinstance(block.get("turns"), list):
        raise JointBenchmarkError(f"joint.{name}.turns is missing")
    turns = block["turns"]
    if len(turns) != expected:
        raise JointBenchmarkError(f"joint.{name} must hold {expected} turns, got {len(turns)}")
    counts: dict[str, int] = {}
    for turn in turns:
        counts[str(turn["direction"])] = counts.get(str(turn["direction"]), 0) + 1
    if len(counts) != 6 or set(counts.values()) != {per_direction}:
        raise JointBenchmarkError(
            f"joint.{name} must have {per_direction} turn(s) on each of the 6 directions"
        )
    overall = block.get("overall")
    if not isinstance(overall, dict) or overall.get("audio_valid_rate") != 1.0:
        raise JointBenchmarkError(f"joint.{name} audio_valid_rate must be exactly 1.0")


def _validate_vieneu(joint: dict[str, Any]) -> None:
    block = joint.get("vieneu_vi_comparison")
    if not isinstance(block, dict) or not isinstance(block.get("turns"), list):
        raise JointBenchmarkError("joint.vieneu_vi_comparison.turns is missing")
    if len(block["turns"]) != len(VIENEU_TURN_IDS):
        raise JointBenchmarkError(
            f"vieneu_vi_comparison needs {len(VIENEU_TURN_IDS)} VI turns"
        )
    if block["turns"] and any(str(turn["target_lang"]) != "vi" for turn in block["turns"]):
        raise JointBenchmarkError("every VieNeu comparison turn must target vi")


# --------------------------------------------------------------------------------------
# Part A -- isolated ASR compute_type sweep worker
# --------------------------------------------------------------------------------------


def _float_audio(clip: GoldenClip) -> np.ndarray:
    pcm, _ = load_wav_pcm16(clip.wav_path)
    return pcm.astype(np.float32) / 32768.0


def _decode_text(segments: Any) -> str:
    return " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()


def _clip_error_rate(clip: GoldenClip, hypothesis: str) -> float:
    if clip.source_lang == "zh":
        return round(compute_cer(clip.text, hypothesis, "zh"), 6)
    return round(compute_wer(clip.text, hypothesis, clip.source_lang), 6)


def run_asr_sweep_worker(compute_type: str, manifest_path: Path) -> dict[str, Any]:
    """Load one precision on CUDA and decode all 12 short-clause clips under NVML."""
    if compute_type not in COMPUTE_TYPES:
        raise JointBenchmarkError(f"Unsupported compute_type {compute_type!r}")
    import app

    app.register_cuda_dll_dirs()  # before ctranslate2 / faster_whisper load
    import faster_whisper

    clips = load_golden_manifest(manifest_path)
    short_clauses = [
        clip
        for clip in clips
        if clip.category == "speech" and clip.style == "short_clause"
    ]
    if len(short_clauses) != len(SHORT_CLAUSE_IDS):
        raise JointBenchmarkError("golden manifest is missing short-clause clips")
    by_id = {clip.clip_id: clip for clip in short_clauses}

    result: dict[str, Any] = {
        "compute_type": compute_type,
        "status": "error",
        "device": "cuda",
        "model_path": str(ASR_MODEL_DIR),
        "decode_options": {
            "beam_size": 1,
            "temperature": 0.0,
            "without_timestamps": True,
            "condition_on_previous_text": False,
            "vad_filter": False,
        },
    }
    monitor = VramPeakMonitor(
        vram_budget_mb=ASR_SWEEP_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
    )
    try:
        with monitor:
            started = time.perf_counter()
            model = faster_whisper.WhisperModel(
                str(ASR_MODEL_DIR), device="cuda", compute_type=compute_type
            )
            result["load_ms"] = round((time.perf_counter() - started) * 1000.0, _ROUNDING_DIGITS)
            _LOGGER.info("  [%s] model loaded in %.1f ms", compute_type, result["load_ms"])
            try:
                for clip_id in ("en_01", "vi_01"):
                    clip = by_id[clip_id]
                    segments, _info = model.transcribe(
                        _float_audio(clip),
                        language=clip.source_lang,
                        beam_size=1,
                        temperature=0.0,
                        without_timestamps=True,
                        condition_on_previous_text=False,
                        vad_filter=False,
                    )
                    _decode_text(segments)  # untimed warm-up
                rows: list[dict[str, Any]] = []
                for clip_id in SHORT_CLAUSE_IDS:
                    clip = by_id[clip_id]
                    started = time.perf_counter()
                    segments, _info = model.transcribe(
                        _float_audio(clip),
                        language=clip.source_lang,
                        beam_size=1,
                        temperature=0.0,
                        without_timestamps=True,
                        condition_on_previous_text=False,
                        vad_filter=False,
                    )
                    transcript = _decode_text(segments)
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    error_rate = _clip_error_rate(clip, transcript)
                    rows.append(
                        {
                            "clip_id": clip_id,
                            "source_lang": clip.source_lang,
                            "latency_ms": round(latency_ms, _ROUNDING_DIGITS),
                            "transcript": transcript,
                            "error_rate": error_rate,
                        }
                    )
                    _LOGGER.info(
                        "  [%s] %s: %.1f ms, err %.4f",
                        compute_type,
                        clip_id,
                        latency_ms,
                        error_rate,
                    )
                result["per_clip"] = rows
                latencies = [float(row["latency_ms"]) for row in rows]
                stats = asdict(compute_percentiles(latencies))
                result["p50_ms"] = round(float(stats["p50_ms"]), _ROUNDING_DIGITS)
                result["p95_ms"] = round(float(stats["p95_ms"]), _ROUNDING_DIGITS)
                result["mean_ms"] = round(float(stats["mean_ms"]), _ROUNDING_DIGITS)
                result["mean_error_rate"] = round(
                    statistics.fmean(float(row["error_rate"]) for row in rows), 6
                )
                for language, key in (("vi", "vi_wer"), ("en", "en_wer"), ("zh", "zh_cer")):
                    subset = [
                        float(row["error_rate"])
                        for row in rows
                        if row["source_lang"] == language
                    ]
                    result[key] = round(statistics.fmean(subset), 6)
                result["status"] = "ok"
            finally:
                del model
                gc.collect()
    except Exception as exc:  # noqa: BLE001 - every failed precision is recorded verbatim
        result["reason"] = f"{type(exc).__name__}: {exc}"
        _LOGGER.info("  [%s] failed: %s", compute_type, result["reason"])
    try:
        result["resources"] = summarize_resources(monitor.summary())
    except RuntimeError:
        result["resources"] = None
    return result


# --------------------------------------------------------------------------------------
# Part B/C -- joint co-residency worker
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SynthesisOutcome:
    """One CPU TTS clause: waveform, rate, absolute first-audio clock and cost."""

    samples: np.ndarray
    sample_rate_hz: int
    t_first_chunk: float
    synth_ms: float
    chunks: int


def _piper_specs_by_language() -> dict[str, SherpaSpec]:
    specs = {
        spec.language: spec for spec in SHERPA_SPECS if spec.engine == "piper"
    }
    missing = {"vi", "en", "zh"} - set(specs)
    if missing:
        raise JointBenchmarkError(f"Piper specs missing for {sorted(missing)}")
    return specs


def build_piper_router(threads: int) -> dict[str, Any]:
    """Load the three Piper ONNX voices on the CPU-only sherpa-onnx runtime."""
    import sherpa_onnx

    router: dict[str, Any] = {}
    for language, spec in _piper_specs_by_language().items():
        directory = ensure_sherpa_model(spec)
        vits = sherpa_onnx.OfflineTtsVitsModelConfig(
            model=str(directory / spec.model_file),
            tokens=str(directory / "tokens.txt"),
            data_dir=str(directory / "espeak-ng-data"),
        )
        model_config = sherpa_onnx.OfflineTtsModelConfig(
            vits=vits, num_threads=threads, provider="cpu"
        )
        config = sherpa_onnx.OfflineTtsConfig(model=model_config)
        if not config.validate():
            raise JointBenchmarkError(f"Invalid Piper configuration for {spec.key}")
        router[language] = sherpa_onnx.OfflineTts(config)
    return router


def make_piper_synth(tts: Any) -> Callable[[str, str], SynthesisOutcome]:
    """Wrap one Piper voice as a blocking ``(text, lang) -> SynthesisOutcome`` callable."""

    def synth(text: str, target_lang: str) -> SynthesisOutcome:
        started = time.perf_counter()
        chunks = 0
        first_chunk: float | None = None

        def callback(samples: np.ndarray, _progress: float) -> int:
            nonlocal chunks, first_chunk
            if np.asarray(samples).size:
                chunks += 1
                if first_chunk is None:
                    first_chunk = time.perf_counter()
            return 1

        generated = tts.generate(text, sid=0, speed=1.0, callback=callback)
        finished = time.perf_counter()
        return SynthesisOutcome(
            samples=np.asarray(generated.samples, dtype=np.float32),
            sample_rate_hz=int(generated.sample_rate),
            t_first_chunk=first_chunk if first_chunk is not None else finished,
            synth_ms=(finished - started) * 1000.0,
            chunks=chunks,
        )

    return synth


def build_vieneu_engine(threads: int) -> Any:
    """Load the isolated ``VieNeu-TTS v3 Nano`` CPU runtime from its own folder."""
    if str(VIENEU_RUNTIME) not in sys.path:
        sys.path.insert(0, str(VIENEU_RUNTIME))
    module = importlib.import_module("vieneu")
    return module.Vieneu(mode="v3nano", threads=threads, steps=VIENEU_STEPS)


def make_vieneu_synth(engine: Any) -> Callable[[str, str], SynthesisOutcome]:
    """Wrap VieNeu as the same blocking clause synthesis callable as Piper."""

    def synth(text: str, target_lang: str) -> SynthesisOutcome:
        if target_lang != "vi":
            raise ValueError(f"VieNeu-TTS is a Vietnamese voice, got target {target_lang!r}")
        started = time.perf_counter()
        samples = np.asarray(
            engine.infer(text, voice=VIENEU_VOICE, speed=1.0, apply_watermark=False),
            dtype=np.float32,
        )
        finished = time.perf_counter()
        return SynthesisOutcome(
            samples=samples,
            sample_rate_hz=int(engine.sample_rate),
            t_first_chunk=finished,
            synth_ms=(finished - started) * 1000.0,
            chunks=1,
        )

    return synth


def _sse_payload(line: str) -> str | None:
    if not line.startswith("data:"):
        return None
    return line[len("data:") :].strip()


async def run_overlapped_turn(
    *,
    clip: GoldenClip,
    target_lang: str,
    vad_model: Any,
    asr_model: Any,
    client: httpx.AsyncClient,
    tts_executor: ThreadPoolExecutor,
    tts_synth_fn: Callable[[str, str], SynthesisOutcome],
) -> dict[str, Any]:
    """One real VAD -> ASR -> streamed MT -> clause -> CPU TTS turn, fully timed."""
    audio = _float_audio(clip)
    t_start = time.perf_counter()
    vad = evaluate_silero_vad(audio, vad_model)
    t_vad_commit = time.perf_counter()
    vad_ms = (t_vad_commit - t_start) * 1000.0

    t_asr_start = time.perf_counter()
    segments, _info = asr_model.transcribe(
        audio,
        language=clip.source_lang,
        beam_size=1,
        temperature=0.0,
        without_timestamps=True,
        condition_on_previous_text=False,
        vad_filter=False,
    )
    asr_text = _decode_text(segments)
    asr_ms = (time.perf_counter() - t_asr_start) * 1000.0
    asr_fallback = False
    if not asr_text:
        asr_text = clip.text
        asr_fallback = True

    reference = clip.references.get(target_lang)
    if reference is None:
        raise JointBenchmarkError(f"{clip.clip_id} has no {target_lang!r} reference")
    pair = PairRequest(
        pair_id=f"{clip.clip_id}->{target_lang}",
        clip_id=clip.clip_id,
        direction=f"{clip.source_lang}->{target_lang}",
        source_lang=clip.source_lang,
        target_lang=target_lang,
        source_text=asr_text,
        reference=reference,
    )
    payload = build_request_body(HY_MT_SPEC, pair)
    detector = IncrementalClauseDetector(target_lang, mode="ultra_fast")
    loop = asyncio.get_running_loop()
    futures: list[asyncio.Future[SynthesisOutcome]] = []
    parts: list[str] = []
    timings: dict[str, Any] = {}
    t_first_token: float | None = None
    t_first_clause: float | None = None
    t_mt_start = time.perf_counter()

    async with client.stream(
        "POST", f"{MT_BASE_URL}/v1/chat/completions", json=payload
    ) as response:
        if response.status_code != 200:
            detail = (await response.aread()).decode("utf-8", errors="replace")
            raise RuntimeError(
                f"{pair.pair_id}: HTTP {response.status_code} from llama-server: {detail[:500]}"
            )
        async for line in response.aiter_lines():
            raw = _sse_payload(line)
            if raw is None or raw == "[DONE]" or not raw:
                continue
            chunk = json.loads(raw)
            if chunk.get("timings"):
                timings = chunk["timings"]
            for choice in chunk.get("choices", []):
                content = (choice.get("delta") or {}).get("content")
                if not content:
                    continue
                now = time.perf_counter()
                if t_first_token is None:
                    t_first_token = now
                parts.append(content)
                for clause in detector.feed(content):
                    if t_first_clause is None:
                        t_first_clause = now
                    futures.append(
                        loop.run_in_executor(tts_executor, tts_synth_fn, clause, target_lang)
                    )

    tail = detector.flush()
    if tail is not None:
        now = time.perf_counter()
        if t_first_clause is None:
            t_first_clause = now
        futures.append(loop.run_in_executor(tts_executor, tts_synth_fn, tail, target_lang))
    t_mt_done = time.perf_counter()

    outputs = await asyncio.gather(*futures) if futures else []
    t_e2e_done = time.perf_counter()
    if not outputs:
        raise RuntimeError(f"{pair.pair_id}: the MT stream produced no speakable clause")

    first_audio = outputs[0].t_first_chunk
    combined = (
        np.concatenate([output.samples for output in outputs])
        if len(outputs) > 1
        else outputs[0].samples
    )
    audio_metrics = analyze_float_audio(combined, outputs[0].sample_rate_hz)
    mt_text = "".join(parts).strip()
    cache_n = int(timings.get("cache_n") or 0)
    mt_first_clause_ms = (
        (t_first_clause - t_mt_start) * 1000.0 if t_first_clause is not None else 0.0
    )
    overlap_window = max(0.0, min(t_mt_done, first_audio) - (t_first_clause or t_mt_done))

    return {
        "clip_id": clip.clip_id,
        "direction": pair.direction,
        "target_lang": target_lang,
        "vad_speech_detected": bool(vad["speech_detected"]),
        "vad_speech_ratio": vad["speech_ratio"],
        "vad_ms": round(vad_ms, _ROUNDING_DIGITS),
        "asr_ms": round(asr_ms, _ROUNDING_DIGITS),
        "asr_text": asr_text,
        "asr_text_fallback": asr_fallback,
        "mt_ttft_ms": round(
            ((t_first_token - t_mt_start) * 1000.0) if t_first_token is not None else 0.0,
            _ROUNDING_DIGITS,
        ),
        "mt_first_clause_ms": round(mt_first_clause_ms, _ROUNDING_DIGITS),
        "mt_total_ms": round((t_mt_done - t_mt_start) * 1000.0, _ROUNDING_DIGITS),
        "tts_first_chunk_ms": round((first_audio - (t_first_clause or t_mt_start)) * 1000.0, 2),
        "processing_ttfa_ms": round((first_audio - t_vad_commit) * 1000.0, _ROUNDING_DIGITS),
        "total_e2e_ms": round((t_e2e_done - t_start) * 1000.0, _ROUNDING_DIGITS),
        "overlap_saved_ms": round(overlap_window * 1000.0, _ROUNDING_DIGITS),
        "clauses_emitted": len(outputs),
        "mt_text": mt_text,
        "chrf_score": compute_chrf(reference, mt_text),
        "audio_duration_sec": round(float(audio_metrics["duration_sec"]), 4),
        "rms_dbfs": round(float(audio_metrics["rms_dbfs"]), _ROUNDING_DIGITS),
        "clipped_fraction": round(float(audio_metrics["clipped_fraction"]), 6),
        "audio_valid": bool(audio_metrics["is_valid"]),
        "prompt_cache_hit": cache_n > 0,
        "cache_n": cache_n,
        "tts_sample_rate_hz": outputs[0].sample_rate_hz,
        "tts_chunks": sum(output.chunks for output in outputs),
    }


def run_vad_gate(
    clips_by_id: dict[str, GoldenClip], vad_model: Any, asr_model: Any
) -> list[dict[str, Any]]:
    """Prove the CPU VAD gate blocks the no-speech stress clips before ASR."""
    rows: list[dict[str, Any]] = []
    for clip_id in STRESS_GATE_IDS:
        clip = clips_by_id[clip_id]
        started = time.perf_counter()
        decision = evaluate_silero_vad(_float_audio(clip), vad_model)
        vad_ms = (time.perf_counter() - started) * 1000.0
        row: dict[str, Any] = {
            "clip_id": clip_id,
            "speech_detected": bool(decision["speech_detected"]),
            "speech_ratio": decision["speech_ratio"],
            "max_probability": decision["max_probability"],
            "longest_speech_frames": decision["longest_speech_frames"],
            "vad_ms": round(vad_ms, _ROUNDING_DIGITS),
            "asr_called": False,
            "mt_called": False,
            "tts_called": False,
            "phantom_text": "",
            "gated_before_asr": not bool(decision["speech_detected"]),
        }
        if decision["speech_detected"]:
            segments, _info = asr_model.transcribe(
                _float_audio(clip),
                language=None,
                beam_size=1,
                temperature=0.0,
                without_timestamps=True,
                condition_on_previous_text=False,
                vad_filter=False,
            )
            row["asr_called"] = True
            row["phantom_text"] = _decode_text(segments)
            row["gated_before_asr"] = False
        rows.append(row)
    return rows


def _engine_versions() -> dict[str, str]:
    from importlib import metadata

    versions: dict[str, str] = {
        "python": platform.python_version(),
        "vieneu": f"v3nano runtime ({VIENEU_STEPS}-step ONNX CPU)",
    }
    for package in ("faster-whisper", "ctranslate2", "onnxruntime", "sherpa-onnx"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = "not installed"
    return versions


async def _run_joint_async(compute_type: str, manifest_path: Path) -> dict[str, Any]:
    import app

    app.register_cuda_dll_dirs()  # before ctranslate2 / faster_whisper load
    from app.core.telemetry import HardwareTelemetryCollector
    from faster_whisper import WhisperModel
    from faster_whisper.vad import get_vad_model

    clips = load_golden_manifest(manifest_path)
    clips_by_id = {clip.clip_id: clip for clip in clips}
    monitor = VramPeakMonitor(
        vram_budget_mb=SYSTEM_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
    )
    stages_collector = HardwareTelemetryCollector(vram_budget_mb=SYSTEM_VRAM_BUDGET_MB)
    tts_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-clause")
    result: dict[str, Any] = {
        "status": "error",
        "compute_type": compute_type,
        "vram_budget_mb": SYSTEM_VRAM_BUDGET_MB,
        "engine_versions": _engine_versions(),
        "vram_after_stage_mb": {},
        "vad_stress_gate": [],
        "short_clause_e2e": {"turns": [], "overall": {}, "by_direction": {}},
        "balanced_e2e": {"turns": [], "overall": {}, "by_direction": {}},
        "vieneu_vi_comparison": {"turns": [], "overall": {}},
        "teardown": {"stop_method": "not_started", "residual_llama_server_pids": []},
    }
    server: LlamaServer | None = None
    vad_model: Any = None
    asr_model: Any = None
    router: dict[str, Any] = {}
    vieneu_engine: Any = None
    client = httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)
    stages = result["vram_after_stage_mb"]

    def stage_mb() -> float:
        return round(stages_collector.snapshot().vram_used_mb, _ROUNDING_DIGITS)

    try:
        with monitor:
            try:
                stages["baseline"] = stage_mb()
                load_started = time.perf_counter()
                vad_model = get_vad_model()
                providers = list(vad_model.session.get_providers())
                if providers != ["CPUExecutionProvider"]:
                    raise JointBenchmarkError(
                        f"Silero VAD must be CPU-only, got providers {providers}"
                    )
                stages["vad"] = stage_mb()
                _LOGGER.info("  stage VAD ready (CPUExecutionProvider)")

                asr_model = WhisperModel(
                    str(ASR_MODEL_DIR), device="cuda", compute_type=compute_type
                )
                stages["asr"] = stage_mb()
                _LOGGER.info("  stage ASR ready (%s)", compute_type)

                server = LlamaServer(LLAMA_SERVER_PATH, MT_GGUF_PATH, port=MT_PORT)
                await server.start(client)
                stages["mt"] = stage_mb()
                _LOGGER.info("  stage MT ready (llama-server :%d)", MT_PORT)

                router = build_piper_router(TTS_THREADS)
                stages["tts_router"] = stage_mb()
                _LOGGER.info("  stage TTS router ready (3 Piper voices, CPU)")

                piper_ttfa = {
                    language: make_piper_synth(router[language]) for language in ("vi", "en", "zh")
                }

                def piper_synth(text: str, target_lang: str) -> SynthesisOutcome:
                    return piper_ttfa[target_lang](text, target_lang)

                result["engine_load_ms"] = round(
                    (time.perf_counter() - load_started) * 1000.0, _ROUNDING_DIGITS
                )

                for clip_id, target in (("en_01", "vi"), ("vi_01", "en")):
                    await run_overlapped_turn(
                        clip=clips_by_id[clip_id],
                        target_lang=target,
                        vad_model=vad_model,
                        asr_model=asr_model,
                        client=client,
                        tts_executor=tts_executor,
                        tts_synth_fn=piper_synth,
                    )
                _LOGGER.info("  warm-up complete (2 discarded turns)")

                result["vad_stress_gate"] = run_vad_gate(clips_by_id, vad_model, asr_model)
                _LOGGER.info("  VAD gate evaluated on 5 stress clips")

                short_rows: list[dict[str, Any]] = []
                for turn in build_short_clause_turns(clips):
                    row = await run_overlapped_turn(
                        clip=clips_by_id[turn.clip_id],
                        target_lang=turn.target_lang,
                        vad_model=vad_model,
                        asr_model=asr_model,
                        client=client,
                        tts_executor=tts_executor,
                        tts_synth_fn=piper_synth,
                    )
                    short_rows.append(row)
                    _LOGGER.info(
                        "  short %s: TTFA %.1f ms (asr %.1f, first clause %.1f)",
                        row["direction"],
                        row["processing_ttfa_ms"],
                        row["asr_ms"],
                        row["mt_first_clause_ms"],
                    )
                result["short_clause_e2e"] = {
                    "turns": short_rows,
                    "overall": aggregate_turns(short_rows),
                    "by_direction": aggregate_by_direction(short_rows),
                }

                balanced_rows: list[dict[str, Any]] = []
                for turn in build_balanced_turns():
                    row = await run_overlapped_turn(
                        clip=clips_by_id[turn.clip_id],
                        target_lang=turn.target_lang,
                        vad_model=vad_model,
                        asr_model=asr_model,
                        client=client,
                        tts_executor=tts_executor,
                        tts_synth_fn=piper_synth,
                    )
                    balanced_rows.append(row)
                result["balanced_e2e"] = {
                    "turns": balanced_rows,
                    "overall": aggregate_turns(balanced_rows),
                    "by_direction": aggregate_by_direction(balanced_rows),
                }
                _LOGGER.info("  balanced suite complete (6 turns)")

                vieneu_started = time.perf_counter()
                vieneu_engine = build_vieneu_engine(TTS_THREADS)
                result["vieneu_vi_comparison"]["load_ms"] = round(
                    (time.perf_counter() - vieneu_started) * 1000.0, _ROUNDING_DIGITS
                )
                stages["vieneu"] = stage_mb()
                vieneu_synth = make_vieneu_synth(vieneu_engine)
                vieneu_rows: list[dict[str, Any]] = []
                for clip_id in VIENEU_TURN_IDS:
                    row = await run_overlapped_turn(
                        clip=clips_by_id[clip_id],
                        target_lang="vi",
                        vad_model=vad_model,
                        asr_model=asr_model,
                        client=client,
                        tts_executor=tts_executor,
                        tts_synth_fn=vieneu_synth,
                    )
                    vieneu_rows.append(row)
                result["vieneu_vi_comparison"].update(
                    {
                        "turns": vieneu_rows,
                        "overall": aggregate_turns(vieneu_rows),
                        "voice": VIENEU_VOICE,
                        "sample_rate_hz": int(vieneu_engine.sample_rate),
                    }
                )
                _LOGGER.info("  VieNeu comparison complete (8 turns)")
                result["status"] = "ok"
            finally:
                tts_executor.shutdown(wait=True, cancel_futures=False)
                if server is not None:
                    result["teardown"] = await server.stop()
                vieneu_engine = None
                router = {}
                asr_model = None
                vad_model = None
                gc.collect()
                await asyncio.sleep(1.0)
        result["resources"] = summarize_resources(monitor.summary())
    finally:
        await client.aclose()
        stages_collector.close()
    return result


def run_joint_worker(compute_type: str, manifest_path: Path) -> dict[str, Any]:
    """Run the single Part B/C worker to completion and return its payload."""
    return asyncio.run(_run_joint_async(compute_type, manifest_path))


# --------------------------------------------------------------------------------------
# Parent orchestrator: isolated subprocesses, VRAM return gate, result assembly
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkerOutcome:
    payload: dict[str, Any]
    exit_code: int
    timed_out: bool
    wall_ms: float


def _worker_environment() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("HF_HOME", str(_REPO_ROOT / "models" / "hf-cache"))
    return env


def _run_worker(worker_args: Sequence[str], label: str) -> WorkerOutcome:
    """Run one isolated worker subprocess and read back the JSON it produced."""
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="p1t05-") as directory:
        worker_output = Path(directory) / "worker.json"
        command = [
            sys.executable,
            "-u",
            str(SCRIPT_PATH),
            *worker_args,
            "--manifest",
            str(MANIFEST_PATH),
            "--worker-output",
            str(worker_output),
        ]
        process = subprocess.Popen(
            command,
            cwd=str(_REPO_ROOT),
            env=_worker_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        timed_out = False
        try:
            output, _ = process.communicate(timeout=WORKER_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            output, _ = process.communicate()
        for line in output.splitlines():
            _LOGGER.info("[%s] %s", label, line)
        if worker_output.is_file():
            payload = json.loads(worker_output.read_text(encoding="utf-8"))
        else:
            payload = {
                "status": "error",
                "reason": f"worker produced no JSON; last output: {output[-LOG_TAIL_CHARS:]}",
            }
        return WorkerOutcome(
            payload=payload,
            exit_code=process.returncode,
            timed_out=timed_out,
            wall_ms=round((time.perf_counter() - started) * 1000.0, _ROUNDING_DIGITS),
        )


def _host_info() -> dict[str, Any]:
    from app.core.telemetry import HardwareTelemetryCollector

    collector = HardwareTelemetryCollector(vram_budget_mb=SYSTEM_VRAM_BUDGET_MB)
    try:
        snapshot = collector.snapshot()
    finally:
        collector.close()
    return {
        "platform": sys.platform,
        "python": platform.python_version(),
        "gpu_name": snapshot.gpu_name,
        "vram_total_mb": snapshot.vram_total_mb,
        "cpu_count": os.cpu_count(),
    }


def _assert_no_llama_server() -> None:
    pids = find_llama_server_pids()
    if pids:
        raise JointBenchmarkError(
            f"{len(pids)} llama-server.exe process(es) already running: {pids}; "
            "stop them before the joint VRAM proof"
        )


async def run_all(args: argparse.Namespace) -> dict[str, Any]:
    """Part A sweep, winner selection, then the single Part B/C worker."""
    _assert_no_llama_server()
    baseline_vram_mb = measure_baseline_vram_mb()
    _LOGGER.info("parent baseline VRAM: %.2f MB", baseline_vram_mb)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": args.mode,
        "host": _host_info(),
        "parent_baseline_vram_mb": round(baseline_vram_mb, _ROUNDING_DIGITS),
        "quality_tolerance": QUALITY_TOLERANCE,
        "asr_sweep_vram_budget_mb": ASR_SWEEP_VRAM_BUDGET_MB,
        "system_vram_budget_mb": SYSTEM_VRAM_BUDGET_MB,
    }

    sweep_candidates: list[dict[str, Any]] = []
    if args.mode in {"all", "asr-sweep"}:
        for compute_type in COMPUTE_TYPES:
            outcome = _run_worker(["--worker-asr-sweep", compute_type], f"asr:{compute_type}")
            release = await wait_for_vram_release(
                baseline_vram_mb, timeout_s=VRAM_RETURN_TIMEOUT_S
            )
            candidate = {
                **outcome.payload,
                "worker_exit_code": outcome.exit_code,
                "worker_wall_ms": outcome.wall_ms,
                "timed_out": outcome.timed_out,
                "vram_returned_to_baseline": release["released"],
                "vram_return_ms": release["waited_ms"],
                "vram_after_return_mb": release["final_vram_mb"],
            }
            resources = candidate.get("resources")
            if isinstance(resources, dict):
                candidate["delta_vram_mb"] = resources.get("delta_vram_mb")
                candidate["peak_vram_mb"] = resources.get("peak_vram_mb")
            sweep_candidates.append(candidate)
            _LOGGER.info(
                "  sweep %s: status=%s p50=%s p95=%s delta=%s MB returned=%s",
                compute_type,
                candidate.get("status"),
                candidate.get("p50_ms"),
                candidate.get("p95_ms"),
                (candidate.get("resources") or {}).get("delta_vram_mb"),
                release["released"],
            )
        payload["asr_sweep"] = {
            "candidates": sweep_candidates,
            "winner": select_winning_compute_type(sweep_candidates),
            "quality_tolerance": QUALITY_TOLERANCE,
            "vram_budget_mb": ASR_SWEEP_VRAM_BUDGET_MB,
        }
        _LOGGER.info("  winning compute_type: %s", payload["asr_sweep"]["winner"])

    if args.mode in {"all", "joint"}:
        winner = (
            str(payload.get("asr_sweep", {}).get("winner"))
            if args.mode == "all"
            else args.compute_type
        )
        if winner not in COMPUTE_TYPES:
            raise JointBenchmarkError(f"invalid winning compute_type {winner!r}")
        _assert_no_llama_server()
        outcome = _run_worker(["--worker-joint", "--compute-type", winner], "joint")
        release = await wait_for_vram_release(baseline_vram_mb, timeout_s=VRAM_RETURN_TIMEOUT_S)
        joint = dict(outcome.payload)
        joint["worker_exit_code"] = outcome.exit_code
        joint["worker_wall_ms"] = outcome.wall_ms
        joint["timed_out"] = outcome.timed_out
        joint["vram_returned_to_baseline"] = release["released"]
        joint["vram_return_ms"] = release["waited_ms"]
        joint["vram_after_return_mb"] = release["final_vram_mb"]
        payload["joint"] = joint
        _LOGGER.info(
            "  joint: status=%s peak=%s MB returned=%s",
            joint.get("status"),
            (joint.get("resources") or {}).get("peak_vram_mb"),
            release["released"],
        )

    validate_joint_payload(payload, require_joint=args.mode == "all")
    return payload


def _print_summary(payload: dict[str, Any]) -> None:
    sweep = payload["asr_sweep"]
    _LOGGER.info("ASR sweep winner: %s", sweep["winner"])
    for candidate in sweep["candidates"]:
        resources = candidate.get("resources") or {}
        _LOGGER.info(
            "  %-13s status=%-5s p50=%s p95=%s delta_vram=%s MB err=%s",
            candidate["compute_type"],
            candidate.get("status"),
            candidate.get("p50_ms"),
            candidate.get("p95_ms"),
            resources.get("delta_vram_mb"),
            candidate.get("mean_error_rate"),
        )
    joint = payload.get("joint")
    if not joint:
        return
    resources = joint.get("resources") or {}
    _LOGGER.info(
        "Joint peak VRAM %.2f MB (budget %.0f MB, within=%s)",
        resources.get("peak_vram_mb", 0.0),
        resources.get("vram_budget_mb", SYSTEM_VRAM_BUDGET_MB),
        resources.get("within_budget"),
    )
    for name in ("short_clause_e2e", "balanced_e2e", "vieneu_vi_comparison"):
        overall = (joint.get(name) or {}).get("overall") or {}
        ttfa = overall.get("processing_ttfa_ms") or {}
        _LOGGER.info(
            "  %-20s turns=%s ttfa_p50=%s ttfa_p95=%s audio_valid=%s chrf=%s",
            name,
            overall.get("turns"),
            ttfa.get("p50_ms"),
            ttfa.get("p95_ms"),
            overall.get("audio_valid_rate"),
            overall.get("mean_chrf"),
        )


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("all", "asr-sweep", "joint"), default="all")
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--worker-asr-sweep", metavar="COMPUTE_TYPE", default=None)
    parser.add_argument("--worker-joint", action="store_true")
    parser.add_argument("--worker-output", type=Path, default=None)
    return parser


def _run_worker_mode(
    factory: Callable[[str, Path], dict[str, Any]], key: str, args: argparse.Namespace
) -> int:
    if args.worker_output is None:
        raise SystemExit("--worker-output is required inside a worker")
    try:
        payload = factory(key, args.manifest)
        exit_code = 0 if payload.get("status") in {"ok", "skipped"} else 1
    except Exception as exc:  # noqa: BLE001 - the parent must see the real failure reason
        _LOGGER.info(traceback.format_exc())
        payload = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}
        exit_code = 1
    write_benchmark_report(args.worker_output, payload)
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_arg_parser().parse_args(argv)
    if args.worker_asr_sweep:
        return _run_worker_mode(run_asr_sweep_worker, args.worker_asr_sweep, args)
    if args.worker_joint:
        return _run_worker_mode(run_joint_worker, args.compute_type, args)
    payload = asyncio.run(run_all(args))
    write_benchmark_report(args.output, payload)
    _print_summary(payload)
    _LOGGER.info("wrote %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
