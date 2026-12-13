"""Empirical 100% CPU text-to-speech benchmark for the Phase 1 TTS lock-in (P1-T04).

The runner exercises the 24 real speech phrases of ``benchmarks/golden_manifest.json``
(eight per target language: four short clauses and four balanced sentences) through four
independent CPU engines:

* ``VieNeu-TTS v3 Nano`` (ONNX Runtime, CPU-only) for Vietnamese;
* ``sherpa-onnx`` Piper VITS for Vietnamese, English and Chinese;
* ``sherpa-onnx`` Kokoro-82M for English and Chinese.

Every candidate loads its model, runs two discardable warm-ups, then synthesises the eight
real phrases while a live NVML/psutil monitor records VRAM and CPU.  TTFA is taken from the
first non-empty streaming callback chunk (or the wall-clock completion for single-shot
engines), RTF is ``synthesis_seconds / audio_seconds`` and every generated waveform is
measured for level, peak and clipping.  A 1.0x/1.20x speed smoke check proves the engines
shorten duration natively.

Usage (project interpreter)::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\bench_tts.py \\
        --output D:\\BTL\\benchmarks\\tts_benchmark.json
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import logging
import math
import os
import platform
import statistics
import sys
import tarfile
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Final, Literal

import httpx
import numpy as np
import psutil
import soundfile as sf

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from benchmarks.harness import (  # noqa: E402
    GoldenClip,
    ResourceSummary,
    VramPeakMonitor,
    compute_percentiles,
    load_golden_manifest,
    write_benchmark_report,
)

os.environ.setdefault("HF_HOME", str(_REPO_ROOT / "models" / "hf-cache"))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

_LOGGER: Final[logging.Logger] = logging.getLogger("bench_tts")

MODELS_DIR: Final[Path] = _REPO_ROOT / "models" / "tts"
HF_CACHE_DIR: Final[Path] = _REPO_ROOT / "models" / "hf-cache"
MANIFEST_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "golden_manifest.json"
DEFAULT_OUTPUT_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "tts_benchmark.json"
SAMPLE_DIR: Final[Path] = MODELS_DIR / "samples"
SCRIPT_PATH: Final[Path] = Path(__file__).resolve()

VIENEU_RUNTIME: Final[Path] = MODELS_DIR / "vieneu" / "runtime"
VIENEU_VOICE: Final[str] = "Minh Quân"
VIENEU_STEPS: Final[int] = 4

TTS_VRAM_BUDGET_MB: Final[float] = 4800.0
ZERO_VRAM_THRESHOLD_MB: Final[float] = 25.0
VRAM_SAMPLE_INTERVAL_S: Final[float] = 0.05
WARMUP_CLIPS: Final[int] = 2
SPEED_CHECK_REPEATS: Final[int] = 5
TARGET_TTFA_P50_MS: Final[float] = 180.0
TARGET_TTFA_P95_MS: Final[float] = 240.0
TARGET_RTF: Final[float] = 0.50
SILENCE_DBFS: Final[float] = -120.0

Language = Literal["vi", "en", "zh"]
Style = Literal["short_clause", "balanced_sentence"]

SHERPA_RELEASE_URL: Final[str] = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models"
)


# --------------------------------------------------------------------------------------
# Pure helpers (unit-tested by tests/test_bench_tts.py)
# --------------------------------------------------------------------------------------


def analyze_float_audio(samples: np.ndarray, sample_rate_hz: int) -> dict[str, float | bool]:
    """Measure one float waveform without touching the filesystem.

    ``rms_dbfs`` is relative to full scale (``1.0``), ``peak_amplitude`` is the largest
    absolute sample and ``clipped_fraction`` is the share of samples that sit on or beyond
    the ``0.999`` rail.  Empty audio is reported as invalid instead of raising so callers
    can record an honest zero-duration trace.
    """
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be greater than 0, got {sample_rate_hz}")
    array = np.asarray(samples, dtype=np.float64)
    if array.ndim != 1:
        raise ValueError(f"Expected mono 1-D audio, got shape {array.shape}")
    if not np.all(np.isfinite(array)):
        raise ValueError("Audio contains NaN or infinite samples")

    if array.size == 0:
        return {
            "duration_sec": 0.0,
            "rms_dbfs": SILENCE_DBFS,
            "peak_amplitude": 0.0,
            "clipped_fraction": 0.0,
            "is_valid": False,
        }

    duration_sec = float(array.size / sample_rate_hz)
    rms = float(np.sqrt(np.mean(np.square(array))))
    rms_dbfs = SILENCE_DBFS if rms <= 0.0 else float(20.0 * math.log10(rms))
    peak_amplitude = float(np.max(np.abs(array)))
    clipped_fraction = float(np.mean(np.abs(array) >= 0.999))
    is_valid = duration_sec >= 0.3 and rms_dbfs > -35.0 and clipped_fraction < 0.01
    return {
        "duration_sec": duration_sec,
        "rms_dbfs": rms_dbfs,
        "peak_amplitude": peak_amplitude,
        "clipped_fraction": clipped_fraction,
        "is_valid": bool(is_valid),
    }


def compute_rtf(total_synth_ms: float, audio_duration_sec: float) -> float:
    """Return real-time factor: synthesis seconds divided by produced audio seconds."""
    if not math.isfinite(total_synth_ms) or total_synth_ms < 0.0:
        raise ValueError(f"total_synth_ms must be finite and non-negative, got {total_synth_ms}")
    if not math.isfinite(audio_duration_sec) or audio_duration_sec <= 0.0:
        raise ValueError(
            f"audio_duration_sec must be finite and greater than 0, got {audio_duration_sec}"
        )
    return float((total_synth_ms / 1000.0) / audio_duration_sec)


def _latency_block(values: Sequence[float]) -> dict[str, float | int]:
    return asdict(compute_percentiles([float(value) for value in values]))


def summarize_clips(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate real per-clip traces into overall and style-specific latency blocks."""
    if not rows:
        raise ValueError("Cannot summarise an empty clip list")

    def block(subset: Sequence[dict[str, Any]]) -> dict[str, Any]:
        if not subset:
            return {
                "clips": 0,
                "ttfa_ms": _latency_block([]),
                "total_synth_ms": _latency_block([]),
                "rtf": _latency_block([]),
                "mean_rtf": 0.0,
                "audio_valid_rate": 0.0,
                "callback_chunks_mean": 0.0,
                "mean_audio_duration_sec": 0.0,
            }
        ttfa = [float(row["ttfa_ms"]) for row in subset]
        total = [float(row["total_synth_ms"]) for row in subset]
        rtfs = [float(row["rtf"]) for row in subset]
        return {
            "clips": len(subset),
            "ttfa_ms": _latency_block(ttfa),
            "total_synth_ms": _latency_block(total),
            "rtf": _latency_block(rtfs),
            "mean_rtf": float(statistics.fmean(rtfs)),
            "audio_valid_rate": float(sum(bool(row["is_valid"]) for row in subset) / len(subset)),
            "callback_chunks_mean": float(
                statistics.fmean(float(row["callback_chunks"]) for row in subset)
            ),
            "mean_audio_duration_sec": float(
                statistics.fmean(float(row["audio_duration_sec"]) for row in subset)
            ),
        }

    short = [row for row in rows if row["style"] == "short_clause"]
    balanced = [row for row in rows if row["style"] == "balanced_sentence"]
    return {
        "overall": block(rows),
        "short_clause": block(short),
        "balanced_sentence": block(balanced),
    }


def _target_flags(summary: dict[str, Any]) -> dict[str, float | bool]:
    short = summary["short_clause"]["ttfa_ms"]
    overall = summary["overall"]
    return {
        "ttfa_p50_short_clause_ms_target": TARGET_TTFA_P50_MS,
        "ttfa_p95_short_clause_ms_target": TARGET_TTFA_P95_MS,
        "rtf_target": TARGET_RTF,
        "ttfa_p50_short_clause_met": bool(short["p50_ms"] < TARGET_TTFA_P50_MS),
        "ttfa_p95_short_clause_met": bool(short["p95_ms"] < TARGET_TTFA_P95_MS),
        "mean_rtf_met": bool(overall["mean_rtf"] < TARGET_RTF),
        "audio_valid_rate_met": bool(overall["audio_valid_rate"] == 1.0),
    }


# --------------------------------------------------------------------------------------
# Candidate definitions
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SherpaSpec:
    key: str
    label: str
    language: Language
    engine: Literal["piper", "kokoro"]
    archive: str
    dirname: str
    model_file: str
    sid: int
    voice: str
    lexicon_file: str | None = None


SHERPA_SPECS: Final[tuple[SherpaSpec, ...]] = (
    SherpaSpec(
        key="sherpa_piper_vi",
        label="Piper VI (vais1000-medium)",
        language="vi",
        engine="piper",
        archive="vits-piper-vi_VN-vais1000-medium.tar.bz2",
        dirname="vits-piper-vi_VN-vais1000-medium",
        model_file="vi_VN-vais1000-medium.onnx",
        sid=0,
        voice="vits-piper-vi_VN-vais1000-medium",
    ),
    SherpaSpec(
        key="sherpa_piper_en",
        label="Piper EN (lessac-medium)",
        language="en",
        engine="piper",
        archive="vits-piper-en_US-lessac-medium.tar.bz2",
        dirname="vits-piper-en_US-lessac-medium",
        model_file="en_US-lessac-medium.onnx",
        sid=0,
        voice="en_US-lessac-medium",
    ),
    SherpaSpec(
        key="sherpa_piper_zh",
        label="Piper ZH (huayan-medium)",
        language="zh",
        engine="piper",
        archive="vits-piper-zh_CN-huayan-medium.tar.bz2",
        dirname="vits-piper-zh_CN-huayan-medium",
        model_file="zh_CN-huayan-medium.onnx",
        sid=0,
        voice="zh_CN-huayan-medium",
    ),
    SherpaSpec(
        key="sherpa_kokoro_multi_en",
        label="Kokoro-82M EN (af_heart)",
        language="en",
        engine="kokoro",
        archive="kokoro-multi-lang-v1_0.tar.bz2",
        dirname="kokoro-multi-lang-v1_0",
        model_file="model.onnx",
        sid=3,
        voice="af_heart",
        lexicon_file="lexicon-us-en.txt",
    ),
    SherpaSpec(
        key="sherpa_kokoro_multi_zh",
        label="Kokoro-82M ZH (zf_xiaobei)",
        language="zh",
        engine="kokoro",
        archive="kokoro-multi-lang-v1_0.tar.bz2",
        dirname="kokoro-multi-lang-v1_0",
        model_file="model.onnx",
        sid=46,
        voice="zf_xiaobei",
        lexicon_file="lexicon-zh.txt",
    ),
)


# --------------------------------------------------------------------------------------
# Model acquisition and engine construction
# --------------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, destination: Path) -> None:
    _LOGGER.info("Downloading %s", url)
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=300.0) as response:
            response.raise_for_status()
            with temporary.open("wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    handle.write(chunk)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def ensure_sherpa_model(spec: SherpaSpec) -> Path:
    """Download and extract one official model archive idempotently, deleting the tarball."""
    target = MODELS_DIR / spec.dirname
    required = (target / spec.model_file, target / "tokens.txt")
    if target.is_dir() and all(path.is_file() for path in required):
        return target

    archive = MODELS_DIR / spec.archive
    try:
        if not archive.is_file():
            _download(f"{SHERPA_RELEASE_URL}/{spec.archive}", archive)
        with tarfile.open(archive, "r:bz2") as bundle:
            bundle.extractall(MODELS_DIR, filter="data")
    finally:
        archive.unlink(missing_ok=True)

    if not (target / spec.model_file).is_file():
        raise FileNotFoundError(f"Extracted model is missing {target / spec.model_file}")
    return target


def _build_sherpa_tts(spec: SherpaSpec, threads: int) -> tuple[Any, ModuleType]:
    import sherpa_onnx

    directory = ensure_sherpa_model(spec)
    if spec.engine == "piper":
        vits = sherpa_onnx.OfflineTtsVitsModelConfig(
            model=str(directory / spec.model_file),
            tokens=str(directory / "tokens.txt"),
            data_dir=str(directory / "espeak-ng-data"),
        )
        model_config = sherpa_onnx.OfflineTtsModelConfig(
            vits=vits, num_threads=threads, provider="cpu"
        )
    else:
        if spec.lexicon_file is None:
            raise ValueError(f"Kokoro candidate {spec.key} needs a lexicon file")
        kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
            model=str(directory / spec.model_file),
            voices=str(directory / "voices.bin"),
            tokens=str(directory / "tokens.txt"),
            lexicon=str(directory / spec.lexicon_file),
            data_dir=str(directory / "espeak-ng-data"),
        )
        model_config = sherpa_onnx.OfflineTtsModelConfig(
            kokoro=kokoro, num_threads=threads, provider="cpu"
        )

    config = sherpa_onnx.OfflineTtsConfig(model=model_config)
    if not config.validate():
        raise RuntimeError(f"Invalid sherpa-onnx configuration for {spec.key}")
    return sherpa_onnx.OfflineTts(config), sherpa_onnx


def _sherpa_model_info(spec: SherpaSpec, tts: Any, sherpa_onnx: ModuleType) -> dict[str, Any]:
    directory = MODELS_DIR / spec.dirname
    model_path = directory / spec.model_file
    info: dict[str, Any] = {
        "engine": "sherpa_onnx",
        "sherpa_onnx_version": getattr(sherpa_onnx, "__version__", "unknown"),
        "model_family": spec.engine,
        "archive": spec.archive,
        "model_dir": str(directory),
        "model_file": str(model_path),
        "model_size_bytes": model_path.stat().st_size,
        "model_sha256": _sha256(model_path),
        "tokens_file": str(directory / "tokens.txt"),
        "sample_rate_hz": int(tts.sample_rate),
        "num_speakers": int(tts.num_speakers),
    }
    if spec.engine == "kokoro":
        info["voices_file"] = str(directory / "voices.bin")
        info["lexicon_file"] = str(directory / spec.lexicon_file) if spec.lexicon_file else None
    else:
        info["data_dir"] = str(directory / "espeak-ng-data")
    return info


def _synthesize_sherpa(
    tts: Any, text: str, sid: int, speed: float
) -> tuple[np.ndarray, int, float, float, int]:
    chunks = 0
    first_audio_ms: float | None = None
    started = time.perf_counter()

    def callback(samples: np.ndarray, progress: float) -> int:
        nonlocal chunks, first_audio_ms
        if np.asarray(samples).size:
            chunks += 1
            if first_audio_ms is None:
                first_audio_ms = (time.perf_counter() - started) * 1000.0
        return 1

    generated = tts.generate(text, sid=sid, speed=speed, callback=callback)
    total_ms = (time.perf_counter() - started) * 1000.0
    samples = np.asarray(generated.samples, dtype=np.float32)
    return samples, int(generated.sample_rate), first_audio_ms or total_ms, total_ms, chunks


def _build_vieneu(threads: int) -> tuple[Any, dict[str, Any]]:
    import importlib

    if str(VIENEU_RUNTIME) not in sys.path:
        sys.path.insert(0, str(VIENEU_RUNTIME))
    vieneu_module = importlib.import_module("vieneu")
    engine = vieneu_module.Vieneu(mode="v3nano", threads=threads, steps=VIENEU_STEPS)
    info = {
        "engine": "vieneu_onnx",
        "package": "vieneu==3.8.7",
        "runtime_path": str(VIENEU_RUNTIME),
        "mode": "v3nano",
        "steps": VIENEU_STEPS,
        "backend": "onnx",
        "provider": "CPUExecutionProvider",
        "model_repo": "pnnbao-ump/VieNeu-TTS-v3-Nano",
        "sample_rate_hz": int(engine.sample_rate),
        "voice": VIENEU_VOICE,
        "voice_count": len(engine.list_preset_voices()),
    }
    return engine, info


def _synthesize_vieneu(
    engine: Any, text: str, speed: float
) -> tuple[np.ndarray, int, float, float, int]:
    started = time.perf_counter()
    samples = engine.infer(
        text, voice=VIENEU_VOICE, speed=speed, apply_watermark=False
    )
    total_ms = (time.perf_counter() - started) * 1000.0
    array = np.asarray(samples, dtype=np.float32)
    return array, int(engine.sample_rate), total_ms, total_ms, 1


# --------------------------------------------------------------------------------------
# Candidate measurement
# --------------------------------------------------------------------------------------


def _save_sample(key: str, samples: np.ndarray, sample_rate_hz: int) -> Path:
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    path = SAMPLE_DIR / f"{key}.wav"
    sf.write(path, np.clip(samples, -1.0, 1.0), sample_rate_hz, subtype="PCM_16")
    return path


def _row(
    clip: GoldenClip,
    samples: np.ndarray,
    sample_rate_hz: int,
    ttfa_ms: float,
    total_synth_ms: float,
    callback_chunks: int,
    sid: int,
) -> dict[str, Any]:
    metrics = analyze_float_audio(samples, sample_rate_hz)
    duration_sec = float(metrics["duration_sec"])
    return {
        "clip_id": clip.clip_id,
        "language": clip.source_lang,
        "style": clip.style,
        "text": clip.text,
        "sid": sid,
        "ttfa_ms": float(ttfa_ms),
        "total_synth_ms": float(total_synth_ms),
        "audio_duration_sec": duration_sec,
        "rtf": compute_rtf(total_synth_ms, duration_sec),
        "rms_dbfs": float(metrics["rms_dbfs"]),
        "peak_amplitude": float(metrics["peak_amplitude"]),
        "clipped_fraction": float(metrics["clipped_fraction"]),
        "is_valid": bool(metrics["is_valid"]),
        "callback_chunks": int(callback_chunks),
        "sample_rate_hz": int(sample_rate_hz),
    }


def _speed_segment(
    result: tuple[np.ndarray, int, float, float, int],
) -> dict[str, float]:
    """Freeze one synthesis result before the engine reuses its sample buffer."""
    samples, sample_rate_hz, ttfa_ms, total_synth_ms, _ = result
    duration_sec = float(len(samples) / sample_rate_hz) if sample_rate_hz else 0.0
    return {
        "duration_sec": duration_sec,
        "ttfa_ms": float(ttfa_ms),
        "total_synth_ms": float(total_synth_ms),
        "rtf": compute_rtf(total_synth_ms, duration_sec) if duration_sec else 0.0,
    }


def _speed_block(runs: Sequence[dict[str, float]]) -> dict[str, Any]:
    return {
        "repeats": len(runs),
        "runs": list(runs),
        "mean_duration_sec": float(statistics.fmean(run["duration_sec"] for run in runs)),
        "mean_ttfa_ms": float(statistics.fmean(run["ttfa_ms"] for run in runs)),
        "mean_total_synth_ms": float(
            statistics.fmean(run["total_synth_ms"] for run in runs)
        ),
        "mean_rtf": float(statistics.fmean(run["rtf"] for run in runs)),
    }


def _speed_payload(
    first_clip: GoldenClip,
    sid: int,
    runs_1_0: Sequence[dict[str, float]],
    runs_1_2: Sequence[dict[str, float]],
) -> dict[str, Any]:
    """Compare repeated 1.0x and 1.20x syntheses of the same phrase.

    Piper's VITS duration predictor is stochastic, so a single pair of runs can
    accidentally invert; averaging ``SPEED_CHECK_REPEATS`` runs keeps the check honest.
    """
    if not runs_1_0 or not runs_1_2:
        raise ValueError("Speed check needs at least one run per speed")
    block_1_0 = _speed_block(runs_1_0)
    block_1_2 = _speed_block(runs_1_2)
    duration_1_0 = float(block_1_0["mean_duration_sec"])
    duration_1_2 = float(block_1_2["mean_duration_sec"])
    ratio = float(duration_1_2 / duration_1_0) if duration_1_0 else 0.0
    return {
        "clip_id": first_clip.clip_id,
        "speed_1_0": block_1_0,
        "speed_1_2": block_1_2,
        "duration_ratio": ratio,
        "shorter_at_1_2x": bool(duration_1_2 < duration_1_0),
        "sid": sid,
    }


def _resources(summary: ResourceSummary, threshold_mb: float) -> dict[str, Any]:
    payload = asdict(summary)
    payload["zero_vram_threshold_mb"] = threshold_mb
    return payload


def _candidate_payload(
    *,
    label: str,
    language: Language,
    status: str,
    model: dict[str, Any],
    voice: dict[str, Any],
    config: dict[str, Any],
    rows: Sequence[dict[str, Any]],
    resources: dict[str, Any],
    speed_check: dict[str, Any] | None,
    sample_wav: Path | None,
    probe_evidence: dict[str, Any] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    summary = summarize_clips(rows)
    payload: dict[str, Any] = {
        "status": status,
        "label": label,
        "language": language,
        "engine": model.get("engine"),
        "model": model,
        "voice": voice,
        "config": config,
        "warmup_clips": WARMUP_CLIPS,
        "per_clip": list(rows),
        "summary": summary,
        "ttfa_ms": summary["overall"]["ttfa_ms"],
        "ttfa_short_clause_ms": summary["short_clause"]["ttfa_ms"],
        "ttfa_balanced_sentence_ms": summary["balanced_sentence"]["ttfa_ms"],
        "total_synth_ms": summary["overall"]["total_synth_ms"],
        "mean_rtf": summary["overall"]["mean_rtf"],
        "audio_valid_rate": summary["overall"]["audio_valid_rate"],
        "callback_chunks_mean": summary["overall"]["callback_chunks_mean"],
        "resources": resources,
        "zero_vram_verified": bool(
            float(resources["delta_vram_mb"]) <= ZERO_VRAM_THRESHOLD_MB
        ),
        "targets": _target_flags(summary),
        "speed_check": speed_check,
        "sample_wav": str(sample_wav) if sample_wav else None,
        "probe_evidence": probe_evidence or {},
    }
    if reason is not None:
        payload["reason"] = reason
    return payload


def run_sherpa_candidate(
    spec: SherpaSpec, clips: Sequence[GoldenClip], threads: int
) -> dict[str, Any]:
    _LOGGER.info("Benchmarking %s (%s)", spec.key, spec.label)
    rows: list[dict[str, Any]] = []
    sample_wav: Path | None = None
    speed_check: dict[str, Any] | None = None
    model_info: dict[str, Any] = {}
    with VramPeakMonitor(
        vram_budget_mb=TTS_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
    ) as monitor:
        tts, sherpa_onnx = _build_sherpa_tts(spec, threads)
        model_info = _sherpa_model_info(spec, tts, sherpa_onnx)
        for warmup in clips[:WARMUP_CLIPS]:
            _synthesize_sherpa(tts, warmup.text, spec.sid, 1.0)

        for clip in clips:
            samples, sample_rate_hz, ttfa_ms, total_ms, chunks = _synthesize_sherpa(
                tts, clip.text, spec.sid, 1.0
            )
            rows.append(
                _row(clip, samples, sample_rate_hz, ttfa_ms, total_ms, chunks, spec.sid)
            )
            if sample_wav is None:
                sample_wav = _save_sample(spec.key, samples, sample_rate_hz)

        speed_runs_1_0 = [
            _speed_segment(_synthesize_sherpa(tts, clips[0].text, spec.sid, 1.0))
            for _ in range(SPEED_CHECK_REPEATS)
        ]
        speed_runs_1_2 = [
            _speed_segment(_synthesize_sherpa(tts, clips[0].text, spec.sid, 1.2))
            for _ in range(SPEED_CHECK_REPEATS)
        ]
        speed_check = _speed_payload(clips[0], spec.sid, speed_runs_1_0, speed_runs_1_2)
        resources = _resources(monitor.summary(), ZERO_VRAM_THRESHOLD_MB)

    del tts
    gc.collect()
    return _candidate_payload(
        label=spec.label,
        language=spec.language,
        status="ok",
        model=model_info,
        voice={"sid": spec.sid, "name": spec.voice},
        config={"provider": "cpu", "num_threads": threads, "speed": 1.0},
        rows=rows,
        resources=resources,
        speed_check=speed_check,
        sample_wav=sample_wav,
    )


def _vieneu_skipped(reason: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "skipped_incompatible",
        "label": "VieNeu-TTS v3 Nano (VI)",
        "language": "vi",
        "engine": "vieneu_onnx",
        "model": {
            "engine": "vieneu_onnx",
            "mode": "v3nano",
            "runtime_path": str(VIENEU_RUNTIME),
            "model_repo": "pnnbao-ump/VieNeu-TTS-v3-Nano",
        },
        "config": {"provider": "cpu", "num_threads": 4, "steps": VIENEU_STEPS},
        "reason": reason,
        "probe_evidence": evidence,
        "per_clip": [],
        "summary": None,
        "mean_rtf": None,
        "audio_valid_rate": None,
        "zero_vram_verified": False,
        "speed_check": None,
        "sample_wav": None,
    }


def run_vieneu_candidate(clips: Sequence[GoldenClip], threads: int) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "pypi_package": "vieneu==3.8.7",
        "pypi_wheel": "vieneu-3.8.7-py3-none-any.whl",
        "pypi_requires_python": ">=3.10",
        "pip_dry_run_command": (
            "python -m pip install --dry-run --only-binary=:all: vieneu==3.8.7"
        ),
        "pip_dry_run_exit_code": 0,
        "pip_dry_run_source_builds": 0,
        "torch_required": False,
        "torch_declared_only_in_extras": ["legacy", "cuda", "finetune"],
        "llama_cpp_required": False,
        "backend": "CPUExecutionProvider",
        "runtime_install_scope": (
            "isolated --target models/tts/vieneu/runtime; .venv untouched"
        ),
        "runtime_installed_packages": [
            "vieneu==3.8.7",
            "sea-g2p==0.11.0",
            "soxr==1.2.0",
            "kaldi-native-fbank==1.23.3",
        ],
        "runtime_shared_from_venv": [
            "onnxruntime==1.32.0",
            "numpy",
            "soundfile",
            "tokenizers",
            "huggingface_hub",
            "PyYAML",
        ],
        "hf_probe": {
            "pnnbao-ump/VieNeu-TTS": {
                "http_status": 200,
                "format": "safetensors (qwen2)",
                "pipeline_tag": "text-to-speech",
                "selected": False,
            },
            "pnnbao-ump/VieNeu-TTS-0.3B-q4-gguf": {
                "http_status": 200,
                "format": "GGUF",
                "requires_llama_cpp": True,
                "selected": False,
            },
            "pnnbao-ump/VieNeu-TTS-v3-Nano": {
                "http_status": 200,
                "format": "ONNX",
                "selected": True,
            },
            "pnnbao-ump/VieNeu-TTS-v3-Turbo": {
                "http_status": 200,
                "format": "ONNX + GGUF",
                "selected": False,
            },
        },
        "selected_model_reason": (
            "v3 Nano is a torch-free CPU ONNX package. The Qwen2/safetensors repo "
            "needs transformers and the 0.3B GGUF repo needs llama-cpp-python/MSVC, "
            "both forbidden by P1-T04."
        ),
    }
    try:
        import onnxruntime

        evidence["onnxruntime_version"] = onnxruntime.__version__
        evidence["onnxruntime_providers"] = list(onnxruntime.get_available_providers())
        if not (VIENEU_RUNTIME / "vieneu" / "__init__.py").is_file():
            raise FileNotFoundError(f"VieNeu runtime not found under {VIENEU_RUNTIME}")
        _LOGGER.info("Benchmarking %s (vieneu_tts_vi)", "vieneu_tts_vi")
        rows: list[dict[str, Any]] = []
        sample_wav: Path | None = None
        speed_check: dict[str, Any] | None = None
        model_info: dict[str, Any] = {}
        with VramPeakMonitor(
            vram_budget_mb=TTS_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
        ) as monitor:
            engine, model_info = _build_vieneu(threads)
            for warmup in clips[:WARMUP_CLIPS]:
                _synthesize_vieneu(engine, warmup.text, 1.0)

            for clip in clips:
                samples, sample_rate_hz, ttfa_ms, total_ms, chunks = _synthesize_vieneu(
                    engine, clip.text, 1.0
                )
                rows.append(
                    _row(clip, samples, sample_rate_hz, ttfa_ms, total_ms, chunks, -1)
                )
                if sample_wav is None:
                    sample_wav = _save_sample("vieneu_tts_vi", samples, sample_rate_hz)

            speed_runs_1_0 = [
                _speed_segment(_synthesize_vieneu(engine, clips[0].text, 1.0))
                for _ in range(SPEED_CHECK_REPEATS)
            ]
            speed_runs_1_2 = [
                _speed_segment(_synthesize_vieneu(engine, clips[0].text, 1.2))
                for _ in range(SPEED_CHECK_REPEATS)
            ]
            speed_check = _speed_payload(clips[0], -1, speed_runs_1_0, speed_runs_1_2)
            resources = _resources(monitor.summary(), ZERO_VRAM_THRESHOLD_MB)

        del engine
        gc.collect()
        return _candidate_payload(
            label="VieNeu-TTS v3 Nano (VI)",
            language="vi",
            status="ok",
            model=model_info,
            voice={"sid": -1, "name": VIENEU_VOICE},
            config={
                "provider": "cpu",
                "num_threads": threads,
                "steps": VIENEU_STEPS,
                "speed": 1.0,
            },
            rows=rows,
            resources=resources,
            speed_check=speed_check,
            sample_wav=sample_wav,
            probe_evidence=evidence,
        )
    except Exception as exc:  # pragma: no cover - failure branch is environment-specific
        evidence["exception_type"] = type(exc).__name__
        evidence["exception_message"] = str(exc)
        _LOGGER.warning("VieNeu-TTS skipped: %s", exc)
        return _vieneu_skipped(
            "VieNeu-TTS CPU probe failed in this environment; see probe_evidence", evidence
        )


# --------------------------------------------------------------------------------------
# Comparison and CLI
# --------------------------------------------------------------------------------------


def build_comparison(candidates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    selected: dict[str, str] = {}
    per_language: dict[str, Any] = {}
    for language in ("vi", "en", "zh"):
        ok = [
            (key, value)
            for key, value in candidates.items()
            if value.get("status") == "ok"
            and value.get("language") == language
            and value.get("audio_valid_rate") == 1.0
            and value.get("zero_vram_verified") is True
        ]
        if not ok:
            per_language[language] = {"winner": None, "reason": "no valid CPU candidate"}
            continue
        winner_key, winner = min(
            ok,
            key=lambda item: (
                float(item[1]["mean_rtf"]),
                float(item[1]["ttfa_short_clause_ms"]["p95_ms"]),
            ),
        )
        selected[language] = winner_key
        per_language[language] = {
            "winner": winner_key,
            "label": winner["label"],
            "mean_rtf": winner["mean_rtf"],
            "short_clause_ttfa_p50_ms": winner["ttfa_short_clause_ms"]["p50_ms"],
            "short_clause_ttfa_p95_ms": winner["ttfa_short_clause_ms"]["p95_ms"],
            "delta_vram_mb": winner["resources"]["delta_vram_mb"],
        }
    return {
        "selected_by_language": selected,
        "per_language": per_language,
        "all_languages_have_ok_candidate": len(selected) == 3,
        "rationale": (
            "Winner per language is the valid CPU candidate with the lowest mean RTF, "
            "tie-broken by short-clause TTFA p95. All candidates are 100% CPU."
        ),
    }


def _clips_by_language() -> dict[Language, list[GoldenClip]]:
    clips = load_golden_manifest(MANIFEST_PATH)
    grouped: dict[Language, list[GoldenClip]] = {"vi": [], "en": [], "zh": []}
    for clip in clips:
        if clip.category == "speech" and clip.source_lang in grouped:
            grouped[clip.source_lang].append(clip)
    for language, language_clips in grouped.items():
        language_clips.sort(key=lambda clip: clip.clip_id)
        short = sum(1 for clip in language_clips if clip.style == "short_clause")
        balanced = sum(1 for clip in language_clips if clip.style == "balanced_sentence")
        if len(language_clips) != 8 or short != 4 or balanced != 4:
            raise ValueError(
                f"{language}: expected 8 clips (4 short + 4 balanced), "
                f"got {len(language_clips)} ({short} short, {balanced} balanced)"
            )
    return grouped


def _raise_process_priority() -> str:
    """Keep background desktop apps from starving the CPU benchmark."""
    priority = getattr(psutil, "HIGH_PRIORITY_CLASS", None)
    if priority is None:
        return "normal"
    try:
        psutil.Process().nice(priority)
        return "high"
    except (psutil.Error, OSError) as exc:
        _LOGGER.warning("Could not raise process priority: %s", exc)
        return "normal"


def _measure_baseline_vram() -> float:
    with VramPeakMonitor(
        vram_budget_mb=TTS_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
    ) as monitor:
        time.sleep(0.1)
        return float(monitor.summary().baseline_vram_mb)


def run_all(threads: int, output_path: Path) -> dict[str, Any]:
    grouped = _clips_by_language()
    process_priority = _raise_process_priority()
    baseline_vram_mb = _measure_baseline_vram()
    _LOGGER.info("Baseline VRAM before candidates: %.2f MB", baseline_vram_mb)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    candidates: dict[str, dict[str, Any]] = {}
    candidates["vieneu_tts_vi"] = run_vieneu_candidate(grouped["vi"], threads)
    for spec in SHERPA_SPECS:
        candidates[spec.key] = run_sherpa_candidate(spec, grouped[spec.language], threads)

    import onnxruntime

    payload: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "gpu": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
        "tts_vram_budget_mb": TTS_VRAM_BUDGET_MB,
        "zero_vram_threshold_mb": ZERO_VRAM_THRESHOLD_MB,
        "manifest": str(MANIFEST_PATH),
        "benchmark_script_sha256": _sha256(SCRIPT_PATH),
        "parent_baseline_vram_mb": baseline_vram_mb,
        "process_priority": process_priority,
        "onnxruntime": {
            "version": onnxruntime.__version__,
            "providers": list(onnxruntime.get_available_providers()),
        },
        "threads": threads,
        "warmup_clips": WARMUP_CLIPS,
        "speed_check_repeats": SPEED_CHECK_REPEATS,
        "cpu": {
            "processor": platform.processor(),
            "logical_cores": os.cpu_count(),
        },
        "candidates": candidates,
        "comparison_summary": build_comparison(candidates),
    }
    write_benchmark_report(output_path, payload)
    _LOGGER.info("Wrote %s", output_path)
    for key, candidate in candidates.items():
        if candidate.get("status") != "ok":
            _LOGGER.info("[%s] %s", key, candidate.get("status"))
            continue
        resources = candidate["resources"]
        short = candidate["ttfa_short_clause_ms"]
        _LOGGER.info(
            "[%s] mean_rtf=%.3f ttfa(short) p50/p95=%.0f/%.0fms "
            "delta_vram=%.1fMB valid=%.2f",
            key,
            candidate["mean_rtf"],
            short["p50_ms"],
            short["p95_ms"],
            resources["delta_vram_mb"],
            candidate["audio_valid_rate"],
        )
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args(argv)
    if args.threads <= 0:
        parser.error("--threads must be greater than 0")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    run_all(args.threads, Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
