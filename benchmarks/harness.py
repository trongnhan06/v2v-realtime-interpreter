"""Evaluation and hardware-profiling harness for the Phase 1 model benchmarks.

Nothing here is simulated: WER / CER come from real Levenshtein alignments,
latency percentiles from the samples a benchmark feeds in, and VRAM / CPU figures
from the live NVML + psutil collector the Sidecar itself uses. The module also owns
the Golden Benchmark manifest and the strict ``16 kHz / mono / PCM_16`` WAV helpers
shared by every Phase 1 benchmark.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import sys
import threading
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from types import TracebackType
from typing import Final, Literal, Self, cast

import numpy as np
import soundfile as sf

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_BACKEND_DIR: Final[Path] = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.telemetry import HardwareTelemetryCollector  # noqa: E402

GOLDEN_SAMPLERATE_HZ: Final[int] = 16_000
GOLDEN_CHANNELS: Final[int] = 1
GOLDEN_SUBTYPE: Final[str] = "PCM_16"
#: Reported RMS level of digital silence (0 linear RMS has no finite dBFS value).
SILENCE_DBFS: Final[float] = -120.0
#: Constitution ceiling for every AI process of the app: 4.80 GB of the 6 GB card.
DEFAULT_VRAM_BUDGET_MB: Final[float] = 4800.0
DEFAULT_SAMPLE_INTERVAL_S: Final[float] = 0.05
THREAD_JOIN_TIMEOUT_S: Final[float] = 2.0

_ROUNDING_DIGITS: Final[int] = 2
_INT16_FULL_SCALE: Final[float] = 32768.0
_SUPPORTED_LANGS: Final[frozenset[str]] = frozenset({"vi", "en", "zh", "none"})

_logger: Final[logging.Logger] = logging.getLogger(__name__)

ClipCategory = Literal["speech", "stress"]
ClipStyle = Literal["short_clause", "balanced_sentence", "stress"]
SourceLang = Literal["vi", "en", "zh", "none"]
ReferenceLang = Literal["vi", "en", "zh"]


# --------------------------------------------------------------------------------------
# Golden Benchmark manifest
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GoldenClip:
    """One entry of ``benchmarks/golden_manifest.json``.

    ``references`` carries the human translation in every language other than
    ``source_lang`` (empty for stress clips, whose ``source_lang`` is ``none``).
    """

    clip_id: str
    category: ClipCategory
    style: ClipStyle
    source_lang: SourceLang
    text: str
    references: dict[str, str]
    wav_path: Path
    duration_sec: float
    rms_dbfs: float


class GoldenManifestError(ValueError):
    """Raised when ``golden_manifest.json`` is malformed or internally inconsistent."""


_CLIP_REQUIRED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "clip_id",
        "category",
        "style",
        "source_lang",
        "text",
        "references",
        "wav_path",
        "duration_sec",
        "rms_dbfs",
    }
)
_CLIP_OPTIONAL_KEYS: Final[frozenset[str]] = frozenset({"voice", "description", "source_hash"})
_REFERENCE_LANGS: Final[frozenset[str]] = frozenset({"vi", "en", "zh"})
_SPEECH_STYLES: Final[frozenset[str]] = frozenset({"short_clause", "balanced_sentence"})
_CATEGORIES: Final[frozenset[str]] = frozenset({"speech", "stress"})


def _clip_error(position: int, problem: str) -> GoldenManifestError:
    return GoldenManifestError(f"Golden manifest clips[{position}]: {problem}.")


def _expect_string(value: object, key: str, position: int) -> str:
    if not isinstance(value, str):
        raise _clip_error(position, f"'{key}' must be a string")
    return value


def _expect_number(value: object, key: str, position: int) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _clip_error(position, f"'{key}' must be a number")
    if not math.isfinite(value):
        raise _clip_error(position, f"'{key}' must be a finite number")
    return float(value)


def _parse_clip(raw_clip: object, position: int, dataset_dir: Path) -> GoldenClip:
    if not isinstance(raw_clip, dict):
        raise _clip_error(position, "entry must be a JSON object")
    keys = set(raw_clip)
    if missing := _CLIP_REQUIRED_KEYS - keys:
        raise _clip_error(position, f"missing key(s) {sorted(missing)}")
    if unknown := keys - _CLIP_REQUIRED_KEYS - _CLIP_OPTIONAL_KEYS:
        raise _clip_error(position, f"unknown key(s) {sorted(unknown)}")

    clip_id = _expect_string(raw_clip["clip_id"], "clip_id", position)
    category = _expect_string(raw_clip["category"], "category", position)
    style = _expect_string(raw_clip["style"], "style", position)
    source_lang = _expect_string(raw_clip["source_lang"], "source_lang", position)
    text = _expect_string(raw_clip["text"], "text", position)
    duration_sec = _expect_number(raw_clip["duration_sec"], "duration_sec", position)
    rms_dbfs = _expect_number(raw_clip["rms_dbfs"], "rms_dbfs", position)
    wav_path_value = _expect_string(raw_clip["wav_path"], "wav_path", position)
    if not clip_id.strip():
        raise _clip_error(position, "'clip_id' must not be empty")
    if category not in _CATEGORIES:
        raise _clip_error(
            position, f"'category' must be one of {sorted(_CATEGORIES)}, got {category!r}"
        )
    if category == "speech" and style not in _SPEECH_STYLES:
        raise _clip_error(
            position, f"speech clip 'style' must be one of {sorted(_SPEECH_STYLES)}, got {style!r}"
        )
    if category == "stress" and style != "stress":
        raise _clip_error(position, f"stress clip 'style' must be 'stress', got {style!r}")
    if source_lang not in _SUPPORTED_LANGS:
        raise _clip_error(
            position,
            f"'source_lang' must be one of {sorted(_SUPPORTED_LANGS)}, got {source_lang!r}",
        )
    if duration_sec <= 0.0:
        raise _clip_error(position, f"'duration_sec' must be greater than 0, got {duration_sec}")
    if rms_dbfs > 0.0:
        raise _clip_error(position, f"'rms_dbfs' must not exceed 0 dBFS, got {rms_dbfs}")

    if source_lang == "none":
        if text.strip():
            raise _clip_error(position, "'text' must be empty when 'source_lang' is 'none'")
        expected_reference_langs: frozenset[str] = frozenset()
    else:
        if not text.strip():
            raise _clip_error(position, "'text' must not be empty for a spoken clip")
        expected_reference_langs = _REFERENCE_LANGS - {source_lang}

    raw_references = raw_clip["references"]
    if not isinstance(raw_references, dict):
        raise _clip_error(position, "'references' must be a JSON object")
    references: dict[str, str] = {}
    for lang, translation in raw_references.items():
        if not isinstance(lang, str) or not isinstance(translation, str) or not translation.strip():
            raise _clip_error(position, "'references' must map each language to a non-empty string")
        references[lang] = translation
    if set(references) != expected_reference_langs:
        raise _clip_error(
            position,
            f"'references' must cover exactly {sorted(expected_reference_langs)}, "
            f"got {sorted(references)}",
        )

    wav_path = (dataset_dir / wav_path_value).resolve()
    if not wav_path.is_relative_to(dataset_dir):
        raise _clip_error(
            position, f"'wav_path' must stay inside {dataset_dir}, got {wav_path_value!r}"
        )
    if not wav_path.is_file():
        raise _clip_error(position, f"WAV file not found: {wav_path}")

    voice = raw_clip.get("voice")
    if voice is not None and not isinstance(voice, str):
        raise _clip_error(position, "optional 'voice' must be a string or null")
    description = raw_clip.get("description")
    if description is not None and not isinstance(description, str):
        raise _clip_error(position, "optional 'description' must be a string")
    source_hash = raw_clip.get("source_hash")
    if source_hash is not None and not isinstance(source_hash, str):
        raise _clip_error(position, "optional 'source_hash' must be a string")

    return GoldenClip(
        clip_id=clip_id,
        category=cast(ClipCategory, category),
        style=cast(ClipStyle, style),
        source_lang=cast(SourceLang, source_lang),
        text=text,
        references=references,
        wav_path=wav_path,
        duration_sec=duration_sec,
        rms_dbfs=rms_dbfs,
    )


def load_golden_manifest(manifest_path: Path) -> list[GoldenClip]:
    """Load and validate ``golden_manifest.json``; WAV paths resolve next to the manifest.

    Raises :class:`FileNotFoundError` when the manifest is absent and
    :class:`GoldenManifestError` for any structural or consistency problem.
    """
    path = Path(manifest_path)
    if not path.is_file():
        raise FileNotFoundError(f"Golden manifest not found: {path}")
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            payload: object = json.load(handle)
    except json.JSONDecodeError as exc:
        raise GoldenManifestError(f"{path} is not valid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise GoldenManifestError("Golden manifest root must be a JSON object")
    raw_clips = payload.get("clips")
    if not isinstance(raw_clips, list) or not raw_clips:
        raise GoldenManifestError("Golden manifest must contain a non-empty 'clips' list")

    dataset_dir = path.resolve().parent
    clips: list[GoldenClip] = []
    seen_ids: set[str] = set()
    for position, raw_clip in enumerate(raw_clips):
        clip = _parse_clip(raw_clip, position, dataset_dir)
        if clip.clip_id in seen_ids:
            raise GoldenManifestError(
                f"Golden manifest contains duplicate clip_id {clip.clip_id!r}"
            )
        seen_ids.add(clip.clip_id)
        clips.append(clip)
    return clips


# --------------------------------------------------------------------------------------
# Text normalisation and accuracy metrics
# --------------------------------------------------------------------------------------


def _check_lang(lang: str) -> None:
    """Accept ``vi`` / ``en`` / ``zh`` / ``none`` with an optional region tag (``zh-CN``)."""
    if lang.split("-")[0].strip().lower() not in _SUPPORTED_LANGS:
        raise ValueError(f"Unsupported lang {lang!r}; expected one of {sorted(_SUPPORTED_LANGS)}")


def normalize_text(text: str, lang: str) -> str:
    """NFKC + lower-case + strip punctuation and symbols + collapse whitespace.

    Lowercasing applies to every language: it is a no-op for Han characters and keeps
    Latin terms embedded in Chinese (``API``, ``Kubernetes``) case-insensitive. Every
    Unicode punctuation mark (``P*``) and symbol (``S*``) becomes a space, which covers
    ASCII punctuation and the CJK set ``，。？！；：、“”‘’（）【】《》``. Runs of whitespace
    collapse to single spaces; ``lang`` accepts ``vi`` / ``en`` / ``zh`` / ``none``.
    """
    _check_lang(lang)
    lowered = unicodedata.normalize("NFKC", text).lower()
    kept: list[str] = []
    for char in lowered:
        is_removable = unicodedata.category(char).startswith(("P", "S"))
        kept.append(" " if is_removable else char)
    return " ".join("".join(kept).split())


def _levenshtein(reference: Sequence[object], hypothesis: Sequence[object]) -> int:
    """Edit distance where substitution, deletion and insertion each cost 1 (two rows)."""
    if not reference:
        return len(hypothesis)
    if not hypothesis:
        return len(reference)
    previous_row = list(range(len(hypothesis) + 1))
    for ref_index, ref_item in enumerate(reference, start=1):
        current_row = [ref_index]
        for hyp_index, hyp_item in enumerate(hypothesis, start=1):
            substitution_cost = 0 if ref_item == hyp_item else 1
            current_row.append(
                min(
                    previous_row[hyp_index] + 1,  # deletion
                    current_row[hyp_index - 1] + 1,  # insertion
                    previous_row[hyp_index - 1] + substitution_cost,  # substitution / match
                )
            )
        previous_row = current_row
    return previous_row[-1]


def compute_wer(reference: str, hypothesis: str, lang: str = "en") -> float:
    """Word error rate of a normalised hypothesis against a normalised reference.

    Both strings go through :func:`normalize_text` first, so punctuation and
    letter case never count as errors. The result may exceed ``1.0`` when the
    hypothesis inserts more words than the reference holds. An empty reference
    yields ``0.0`` for an empty hypothesis and ``1.0`` otherwise.
    """
    ref_words = normalize_text(reference, lang).split()
    hyp_words = normalize_text(hypothesis, lang).split()
    if not ref_words:
        return 0.0 if not hyp_words else 1.0
    return _levenshtein(ref_words, hyp_words) / len(ref_words)


def compute_cer(reference: str, hypothesis: str, lang: str = "zh") -> float:
    """Character error rate (whitespace removed) of a normalised hypothesis.

    Same normalisation and empty-reference rule as :func:`compute_wer`; dropping the
    spaces makes the score independent of where a recogniser places word breaks.
    """
    ref_chars = "".join(normalize_text(reference, lang).split())
    hyp_chars = "".join(normalize_text(hypothesis, lang).split())
    if not ref_chars:
        return 0.0 if not hyp_chars else 1.0
    return _levenshtein(ref_chars, hyp_chars) / len(ref_chars)


# --------------------------------------------------------------------------------------
# Latency percentiles
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LatencyStats:
    """Percentile summary of a batch of latency samples, all expressed in milliseconds."""

    count: int
    min_ms: float
    mean_ms: float
    p50_ms: float
    p95_ms: float
    max_ms: float


def _percentile(ordered: Sequence[float], percent: float) -> float:
    """Linear interpolation between closest ranks (NumPy's default, Hyndman & Fan type 7)."""
    rank = (len(ordered) - 1) * percent / 100.0
    lower_index = math.floor(rank)
    upper_index = min(lower_index + 1, len(ordered) - 1)
    weight = rank - lower_index
    return ordered[lower_index] + (ordered[upper_index] - ordered[lower_index]) * weight


def compute_percentiles(samples_ms: Sequence[float]) -> LatencyStats:
    """Summarise latency samples; raises ``ValueError`` when the input is empty or invalid."""
    values = [float(sample) for sample in samples_ms]
    if not values:
        raise ValueError("samples_ms must contain at least one latency sample")
    if any(not math.isfinite(sample) or sample < 0.0 for sample in values):
        raise ValueError("every latency sample must be a finite number greater than or equal to 0")

    ordered = sorted(values)
    return LatencyStats(
        count=len(ordered),
        min_ms=ordered[0],
        mean_ms=statistics.fmean(ordered),
        p50_ms=_percentile(ordered, 50.0),
        p95_ms=_percentile(ordered, 95.0),
        max_ms=ordered[-1],
    )


# --------------------------------------------------------------------------------------
# Peak VRAM / CPU monitoring
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResourceSummary:
    """Peak VRAM and CPU figures sampled while a monitored block was running."""

    samples: int
    baseline_vram_mb: float
    peak_vram_mb: float
    delta_vram_mb: float
    vram_budget_mb: float
    within_budget: bool
    avg_cpu_percent: float
    peak_cpu_percent: float


class VramPeakMonitor:
    """Samples live VRAM / CPU every ``interval_s`` while a ``with`` block runs.

    The monitor wraps :class:`~app.core.telemetry.HardwareTelemetryCollector`
    (NVML + psutil, nothing simulated) with one daemon thread:

    * ``__enter__`` creates the collector, records the baseline snapshot and starts
      polling;
    * ``__exit__`` signals the thread, joins it (``2.0 s`` timeout) and closes the
      collector in ``finally`` -- also when the body raises;
    * :meth:`summary` is lock-protected and may be called from any thread.

    One instance measures one block (single-use). Run one monitor at a time per
    process: ``psutil.cpu_percent`` keeps process-global state, so concurrent
    monitors would split each other's measurement windows.
    """

    THREAD_NAME: Final[str] = "vram-peak-monitor"

    def __init__(
        self,
        vram_budget_mb: float = DEFAULT_VRAM_BUDGET_MB,
        interval_s: float = DEFAULT_SAMPLE_INTERVAL_S,
        device_index: int = 0,
    ) -> None:
        if not vram_budget_mb > 0.0:
            raise ValueError(f"vram_budget_mb must be greater than 0, got {vram_budget_mb!r}")
        if not interval_s > 0.0:
            raise ValueError(f"interval_s must be greater than 0, got {interval_s!r}")
        if device_index < 0:
            raise ValueError(f"device_index must not be negative, got {device_index}")
        self._vram_budget_mb = float(vram_budget_mb)
        self._interval_s = float(interval_s)
        self._device_index = device_index
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._entered = False
        self._vram_samples_mb: list[float] = []
        self._cpu_samples_percent: list[float] = []
        self._sample_errors: list[str] = []
        self._gpu_name = "Unavailable"
        self._collector: HardwareTelemetryCollector | None = None
        self._thread: threading.Thread | None = None

    @property
    def vram_budget_mb(self) -> float:
        return self._vram_budget_mb

    @property
    def interval_s(self) -> float:
        return self._interval_s

    @property
    def gpu_name(self) -> str:
        """GPU name reported by NVML in the baseline snapshot (``"Unavailable"`` if degraded)."""
        with self._lock:
            return self._gpu_name

    @property
    def sample_errors(self) -> tuple[str, ...]:
        """Telemetry samples that failed and were skipped, oldest first."""
        with self._lock:
            return tuple(self._sample_errors)

    def __enter__(self) -> Self:
        with self._lock:
            if self._entered:
                raise RuntimeError(
                    "VramPeakMonitor is single-use; create a new monitor per measurement."
                )
            self._entered = True
        self._collector = HardwareTelemetryCollector(
            vram_budget_mb=self._vram_budget_mb, device_index=self._device_index
        )
        try:
            baseline = self._collector.snapshot()
            self._record(baseline.vram_used_mb, baseline.cpu_percent, baseline.gpu_name)
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._poll_loop, name=self.THREAD_NAME, daemon=True
            )
            self._thread.start()
        except BaseException:
            self._collector.close()
            self._collector = None
            self._thread = None
            with self._lock:
                self._entered = False
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self._stop_event.set()
            thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=THREAD_JOIN_TIMEOUT_S)
                if thread.is_alive():
                    _logger.error(
                        "VramPeakMonitor sampler thread is still alive %.1f s after the stop "
                        "signal; it is a daemon thread and will not block interpreter exit.",
                        THREAD_JOIN_TIMEOUT_S,
                    )
        finally:
            self._thread = None
            collector = self._collector
            self._collector = None
            if collector is not None:
                collector.close()

    def _record(self, vram_used_mb: float, cpu_percent: float, gpu_name: str) -> None:
        with self._lock:
            self._gpu_name = gpu_name
            self._vram_samples_mb.append(vram_used_mb)
            self._cpu_samples_percent.append(cpu_percent)

    def _poll_loop(self) -> None:
        next_deadline = time.monotonic() + self._interval_s
        while not self._stop_event.wait(timeout=max(0.0, next_deadline - time.monotonic())):
            self._sample_once()
            next_deadline = max(next_deadline + self._interval_s, time.monotonic())

    def _sample_once(self) -> None:
        collector = self._collector
        if collector is None:
            self._stop_event.set()
            return
        try:
            snapshot = collector.snapshot()
        except Exception as exc:
            with self._lock:
                self._sample_errors.append(f"{type(exc).__name__}: {exc}")
            _logger.warning("Telemetry sample failed and was skipped: %s", exc)
            if isinstance(exc, RuntimeError):
                self._stop_event.set()
            return
        self._record(snapshot.vram_used_mb, snapshot.cpu_percent, snapshot.gpu_name)

    def summary(self) -> ResourceSummary:
        """Summarise the samples recorded so far; needs the monitor to have been entered."""
        with self._lock:
            if not self._entered:
                raise RuntimeError(
                    "VramPeakMonitor.summary() called before entering the 'with' block."
                )
            vram_samples = list(self._vram_samples_mb)
            cpu_samples = list(self._cpu_samples_percent)
        baseline_mb = vram_samples[0]
        peak_mb = max(vram_samples)
        return ResourceSummary(
            samples=len(vram_samples),
            baseline_vram_mb=baseline_mb,
            peak_vram_mb=peak_mb,
            delta_vram_mb=round(peak_mb - baseline_mb, _ROUNDING_DIGITS),
            vram_budget_mb=self._vram_budget_mb,
            within_budget=peak_mb <= self._vram_budget_mb,
            avg_cpu_percent=round(statistics.fmean(cpu_samples), _ROUNDING_DIGITS),
            peak_cpu_percent=max(cpu_samples),
        )


# --------------------------------------------------------------------------------------
# Golden-format WAV helpers
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PcmMeasurements:
    """Level and timing facts of one mono PCM_16 clip, measured on its real samples."""

    duration_sec: float
    rms_dbfs: float
    #: Peak absolute amplitude as a fraction of full scale; exactly ``0.0`` for digital silence.
    peak_amplitude: float
    #: Share of samples sitting on the int16 rails (+32767 / -32768); ``0.0`` when nothing clips.
    clipped_fraction: float


def measure_pcm16(samples: np.ndarray, samplerate_hz: int) -> PcmMeasurements:
    """Measure duration, RMS level (dBFS), peak amplitude and clipping of mono ``int16`` PCM."""
    if samples.dtype != np.int16:
        raise ValueError(f"Expected int16 PCM, got dtype {samples.dtype!r}")
    if samples.ndim != 1:
        raise ValueError(f"Expected mono 1-D PCM, got shape {samples.shape}")
    if samplerate_hz <= 0:
        raise ValueError(f"samplerate_hz must be greater than 0, got {samplerate_hz}")
    if samples.size == 0:
        return PcmMeasurements(
            duration_sec=0.0, rms_dbfs=SILENCE_DBFS, peak_amplitude=0.0, clipped_fraction=0.0
        )
    scaled = samples.astype(np.float64) / _INT16_FULL_SCALE
    rms = float(np.sqrt(np.mean(np.square(scaled))))
    return PcmMeasurements(
        duration_sec=round(samples.size / samplerate_hz, 3),
        rms_dbfs=round(20.0 * math.log10(rms), _ROUNDING_DIGITS) if rms > 0.0 else SILENCE_DBFS,
        peak_amplitude=float(np.max(np.abs(scaled))),
        clipped_fraction=float(np.mean((samples == 32767) | (samples == -32768))),
    )


def load_wav_pcm16(wav_path: Path) -> tuple[np.ndarray, int]:
    """Return ``(samples int16, samplerate_hz)`` of a golden-format WAV.

    Raises :class:`FileNotFoundError` when the file is absent and ``ValueError`` when
    it is unreadable or not ``WAV`` / ``16 000 Hz`` / ``mono`` / ``PCM_16``.
    """
    path = Path(wav_path)
    if not path.is_file():
        raise FileNotFoundError(f"WAV file not found: {path}")
    try:
        info = sf.info(path)
    except RuntimeError as exc:  # libsndfile rejects corrupt or non-audio files
        raise ValueError(f"{path} is not a readable audio file: {exc}") from exc
    observed = (info.format.upper(), info.samplerate, info.channels, info.subtype)
    expected = ("WAV", GOLDEN_SAMPLERATE_HZ, GOLDEN_CHANNELS, GOLDEN_SUBTYPE)
    if observed != expected:
        raise ValueError(
            f"{path.name} must be {' / '.join(str(item) for item in expected)}, "
            f"got {' / '.join(str(item) for item in observed)}"
        )
    samples, samplerate = sf.read(path, dtype="int16", always_2d=False)
    return samples, int(samplerate)


def write_wav_pcm16(wav_path: Path, samples: np.ndarray) -> None:
    """Write mono ``int16`` PCM as a ``16 000 Hz`` ``PCM_16`` WAV, creating parent folders."""
    if samples.dtype != np.int16:
        raise ValueError(f"Expected int16 PCM, got dtype {samples.dtype!r}")
    path = Path(wav_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, samples, GOLDEN_SAMPLERATE_HZ, format="WAV", subtype=GOLDEN_SUBTYPE)


def measure_wav(wav_path: Path) -> PcmMeasurements:
    """Measure a golden-format WAV file without keeping its samples in memory."""
    samples, samplerate = load_wav_pcm16(wav_path)
    return measure_pcm16(samples, samplerate)


# --------------------------------------------------------------------------------------
# Benchmark report writer
# --------------------------------------------------------------------------------------


def _to_json_value(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Path):
        return value.as_posix()
    to_python_scalar = getattr(value, "item", None)  # NumPy scalars and 0-d arrays
    if callable(to_python_scalar):
        return to_python_scalar()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serialisable")


def write_benchmark_report(output_path: Path, payload: dict[str, object]) -> None:
    """Write ``payload`` as ASCII-escaped, 2-space indented UTF-8 JSON with LF newlines.

    Parent folders are created on demand. Dataclasses are flattened field by field,
    ``Path`` objects become POSIX strings and NumPy scalars become plain numbers.
    ``NaN`` / ``Infinity`` are rejected because they are not valid JSON.
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False, default=_to_json_value)
        + "\n"
    )
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
