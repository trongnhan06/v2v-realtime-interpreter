"""Unit and dataset-integrity tests for the Phase 1 benchmark harness and Golden dataset.

The hardware parts are not simulated: ``VramPeakMonitor`` talks to the real NVML /
psutil collector of this workstation, and every dataset assertion reads the WAV files
under ``benchmarks/golden_audio/``. Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_benchmark_harness.py -v
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import string
import sys
import threading
import time
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks import build_golden_dataset as build  # noqa: E402
from benchmarks import harness as harness_module  # noqa: E402
from benchmarks.harness import (  # noqa: E402
    DEFAULT_VRAM_BUDGET_MB,
    GOLDEN_SAMPLERATE_HZ,
    SILENCE_DBFS,
    GoldenClip,
    GoldenManifestError,
    LatencyStats,
    PcmMeasurements,
    ResourceSummary,
    VramPeakMonitor,
    compute_cer,
    compute_percentiles,
    compute_wer,
    load_golden_manifest,
    load_wav_pcm16,
    measure_pcm16,
    measure_wav,
    normalize_text,
    write_benchmark_report,
    write_wav_pcm16,
)

BENCH_DIR = REPO_ROOT / "benchmarks"
MANIFEST_PATH = BENCH_DIR / "golden_manifest.json"
AUDIO_DIR = BENCH_DIR / "golden_audio"
SPEECH_LANGS = ("vi", "en", "zh")
STYLE_WINDOW_SEC = {"short_clause": (2.0, 4.0), "balanced_sentence": (4.0, 7.0)}
EXPECTED_VOICES = {
    "vi": ("vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"),
    "en": ("en-US-AndrewNeural", "en-US-JennyNeural"),
    "zh": ("zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural"),
}
#: The stricter (decimal) reading of "< 5.0 MB"; the binary reading is checked as well.
MAX_TOTAL_BYTES = 5_000_000
FRAME_SAMPLES = 160  # 10 ms at 16 kHz
ACTIVE_FRAME_PEAK = 32768.0 * 10.0 ** (-50.0 / 20.0)  # same audibility rule as the builder
_CJK_PUNCTUATION = "，。？！；：、“”‘’（）【】《》"


# --------------------------------------------------------------------------------------
# Helpers and fixtures
# --------------------------------------------------------------------------------------


def _tone(duration_sec: float = 0.5, amplitude: int = 8000) -> np.ndarray:
    """A 220 Hz tone as int16 PCM: valid golden-format audio for the helper tests."""
    time_sec = np.arange(int(round(duration_sec * GOLDEN_SAMPLERATE_HZ))) / GOLDEN_SAMPLERATE_HZ
    return (amplitude * np.sin(2.0 * math.pi * 220.0 * time_sec)).round().astype(np.int16)


def _frame_peaks(pcm: np.ndarray) -> np.ndarray:
    """Peak amplitude of every 10 ms frame."""
    padded = np.pad(np.abs(pcm.astype(np.int32)), (0, (-pcm.size) % FRAME_SAMPLES))
    return padded.reshape(-1, FRAME_SAMPLES).max(axis=1)


def _dominant_frequency_hz(pcm: np.ndarray) -> float:
    magnitude = np.abs(np.fft.rfft(pcm.astype(np.float64) * np.hanning(pcm.size)))
    bins = np.fft.rfftfreq(pcm.size, d=1.0 / GOLDEN_SAMPLERATE_HZ)
    return float(bins[int(np.argmax(magnitude))])


def _monitor_threads() -> list[threading.Thread]:
    return [
        thread for thread in threading.enumerate() if thread.name == VramPeakMonitor.THREAD_NAME
    ]


def _valid_speech_entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "clip_id": "vi_01",
        "category": "speech",
        "style": "short_clause",
        "source_lang": "vi",
        "text": "Chào mọi người.",
        "references": {"en": "Hello everyone.", "zh": "大家好。"},
        "wav_path": "golden_audio/vi_01.wav",
        "duration_sec": 0.5,
        "rms_dbfs": -14.3,
    }
    entry.update(overrides)
    return entry


def _valid_stress_entry(**overrides: object) -> dict[str, object]:
    entry = _valid_speech_entry(
        clip_id="stress_01_silence",
        category="stress",
        style="stress",
        source_lang="none",
        text="",
        references={},
        wav_path="golden_audio/stress_01_silence.wav",
    )
    entry.update(overrides)
    return entry


def _write_manifest(manifest_dir: Path, clips: list[object]) -> Path:
    manifest_path = manifest_dir / "golden_manifest.json"
    manifest_path.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    return manifest_path


@pytest.fixture
def manifest_dir(tmp_path: Path) -> Path:
    """A dataset folder holding two valid WAV files and no manifest yet."""
    write_wav_pcm16(tmp_path / "golden_audio" / "vi_01.wav", _tone())
    write_wav_pcm16(
        tmp_path / "golden_audio" / "stress_01_silence.wav", np.zeros(1600, dtype=np.int16)
    )
    return tmp_path


@pytest.fixture(scope="session")
def golden_clips() -> list[GoldenClip]:
    return load_golden_manifest(MANIFEST_PATH)


@pytest.fixture(scope="session")
def golden_by_id(golden_clips: list[GoldenClip]) -> dict[str, GoldenClip]:
    return {clip.clip_id: clip for clip in golden_clips}


@pytest.fixture(scope="session")
def raw_manifest() -> dict[str, object]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def copied_dataset(tmp_path: Path) -> tuple[Path, Path]:
    """A throw-away copy of the committed dataset: ``(audio_dir, manifest_path)``."""
    audio_dir = tmp_path / "golden_audio"
    shutil.copytree(AUDIO_DIR, audio_dir)
    manifest_path = tmp_path / "golden_manifest.json"
    shutil.copy2(MANIFEST_PATH, manifest_path)
    return audio_dir, manifest_path


@pytest.fixture
def no_network_speech(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if the builder asks the speech service for audio it should reuse."""

    def refuse(text: str, voice: str) -> bytes:
        raise AssertionError(f"edge-tts must not be called (voice {voice!r}, text {text!r})")

    monkeypatch.setattr(build, "synthesize_speech_mp3", refuse)


# --------------------------------------------------------------------------------------
# normalize_text
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "lang", "expected"),
    [
        ("Hello, World!", "en", "hello world"),
        ("Kubernetes   cluster:\n\tready.", "en", "kubernetes cluster ready"),
        ("SLA: 99.9%!", "en", "sla 99 9"),
        ("ＡＰＩ　Gateway", "en", "api gateway"),  # full-width Latin + ideographic space
        ("Chào   mọi người!", "vi", "chào mọi người"),
        ("\u0110A\u0303 HOA\u0300", "vi", "đã hoà"),  # decomposed Vietnamese diacritics
        ("ĐÂU SỐ", "vi", "đâu số"),
        ("Kubernetes 集群，API 网关。", "zh", "kubernetes 集群 api 网关"),
        ("Hello", "en-US", "hello"),  # region tags are accepted
        ("Hello!", "none", "hello"),  # the language-less code used by stress clips
        ("", "en", ""),
        ("..., !?;", "en", ""),
        ("… — ·", "en", ""),
    ],
)
def test_normalize_text_normalises_case_punctuation_and_whitespace(
    raw: str, lang: str, expected: str
) -> None:
    assert normalize_text(raw, lang) == expected


@pytest.mark.parametrize(
    "mark", list(_CJK_PUNCTUATION), ids=[f"U+{ord(mark):04X}" for mark in _CJK_PUNCTUATION]
)
def test_normalize_text_strips_every_cjk_punctuation_mark(mark: str) -> None:
    assert normalize_text(f"我{mark}们", "zh") == "我 们"


def test_normalize_text_strips_every_ascii_punctuation_character() -> None:
    for mark in string.punctuation:
        assert normalize_text(f"a{mark}b", "en") == "a b"


@pytest.mark.parametrize("lang", ["vn", "", "english", "pt"])
def test_normalize_text_rejects_unsupported_languages(lang: str) -> None:
    with pytest.raises(ValueError, match="Unsupported lang"):
        normalize_text("xin chào", lang)


# --------------------------------------------------------------------------------------
# compute_wer / compute_cer
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reference", "hypothesis", "lang", "expected"),
    [
        ("Chào mọi người, chúng ta bắt đầu!", "Chào mọi người, chúng ta bắt đầu.", "vi", 0.0),
        ("Good morning, everyone.", "good morning everyone", "en", 0.0),
        ("the quick brown fox jumps", "the quick brown box jumps", "en", 0.2),  # 1 substitution
        ("a b c", "a b c d", "en", 1 / 3),  # 1 insertion over 3 reference words
        ("a b c d", "a b c", "en", 0.25),  # 1 deletion over 4 reference words
        ("đi học", "đi hok", "vi", 0.5),
        ("a", "a b c d e f", "en", 5.0),  # insertions may push WER above 1.0
        ("", "", "en", 0.0),
        ("", "x", "en", 1.0),
        ("", "!!! ...", "en", 0.0),  # punctuation-only hypothesis is empty once normalised
        ("xin chào", "", "vi", 1.0),
    ],
)
def test_compute_wer_counts_word_edits(
    reference: str, hypothesis: str, lang: str, expected: float
) -> None:
    assert compute_wer(reference, hypothesis, lang) == expected


def test_compute_wer_ignores_punctuation_case_and_whitespace() -> None:
    assert compute_wer("SLA: 99.9%", "sla 99 9", "en") == 0.0
    assert compute_wer("Hello,   WORLD!", "hello world", "en") == 0.0
    assert compute_wer("ＡＰＩ　Ｇａｔｅｗａｙ", "api gateway", "en") == 0.0


@pytest.mark.parametrize(
    ("reference", "hypothesis", "lang", "expected"),
    [
        ("大家好，我们开始开会。", "大家好，我们开始开会。", "zh", 0.0),
        ("我们现在开始开会", "我们现在开式开会", "zh", 0.125),  # 1 substitution / 8 chars
        ("你好", "你好吗", "zh", 0.5),  # 1 insertion / 2 chars
        ("你好吗", "你好", "zh", 1 / 3),  # 1 deletion / 3 chars
        ("大家好！我们开始。", "大家好 我们开始", "zh", 0.0),  # punctuation never counts
        ("xin chào", "xinchào", "vi", 0.0),  # word breaks never count
        ("hello world", "helloworld", "en", 0.0),
        ("tien", "tiền", "vi", 0.25),  # a tone mark is one character edit
        ("", "", "zh", 0.0),
        ("", "你好", "zh", 1.0),
        ("", "。", "zh", 0.0),
    ],
)
def test_compute_cer_counts_character_edits(
    reference: str, hypothesis: str, lang: str, expected: float
) -> None:
    assert compute_cer(reference, hypothesis, lang) == expected


# --------------------------------------------------------------------------------------
# compute_percentiles
# --------------------------------------------------------------------------------------


def test_compute_percentiles_matches_numpy_linear_interpolation() -> None:
    samples = [812.5, 640.0, 990.0, 701.25, 855.0, 1234.0, 699.0, 480.0, 830.0, 905.5]
    stats = compute_percentiles(samples)
    expected_p50, expected_p95 = np.percentile(samples, [50, 95])  # NumPy default: linear
    assert stats.count == len(samples)
    assert stats.p50_ms == pytest.approx(float(expected_p50))
    assert stats.p95_ms == pytest.approx(float(expected_p95))
    assert stats.min_ms == 480.0
    assert stats.max_ms == 1234.0
    assert stats.mean_ms == pytest.approx(sum(samples) / len(samples))
    assert stats.min_ms <= stats.p50_ms <= stats.p95_ms <= stats.max_ms


@pytest.mark.parametrize(
    ("samples", "p50", "p95"),
    [
        ([10.0, 20.0], 15.0, 19.5),
        ([1.0, 2.0, 3.0, 4.0], 2.5, 3.85),
        ([42.0], 42.0, 42.0),
    ],
)
def test_compute_percentiles_interpolates_between_closest_ranks(
    samples: list[float], p50: float, p95: float
) -> None:
    stats = compute_percentiles(samples)
    assert stats.p50_ms == pytest.approx(p50)
    assert stats.p95_ms == pytest.approx(p95)


def test_compute_percentiles_single_sample_repeats_in_every_statistic() -> None:
    stats = compute_percentiles([712.3456])
    assert stats == LatencyStats(
        count=1,
        min_ms=712.3456,
        mean_ms=712.3456,
        p50_ms=712.3456,
        p95_ms=712.3456,
        max_ms=712.3456,
    )


def test_compute_percentiles_does_not_depend_on_input_order() -> None:
    samples = [905.5, 480.0, 830.0, 699.0, 1234.0, 855.0, 701.25, 990.0, 640.0, 812.5]
    assert compute_percentiles(samples) == compute_percentiles(list(reversed(samples)))


def test_compute_percentiles_rejects_empty_input() -> None:
    with pytest.raises(ValueError, match="at least one latency sample"):
        compute_percentiles([])


@pytest.mark.parametrize(
    "bad_samples",
    [[-0.1], [120.0, float("nan")], [float("inf")]],
    ids=["negative", "nan", "infinite"],
)
def test_compute_percentiles_rejects_invalid_samples(bad_samples: list[float]) -> None:
    with pytest.raises(ValueError, match="finite number"):
        compute_percentiles(bad_samples)


# --------------------------------------------------------------------------------------
# VramPeakMonitor (live NVML / psutil on this workstation)
# --------------------------------------------------------------------------------------


def test_vram_peak_monitor_samples_live_telemetry_while_the_body_runs() -> None:
    with VramPeakMonitor() as monitor:
        assert monitor.interval_s == 0.05  # 50 ms polling
        deadline = time.perf_counter() + 0.25
        while time.perf_counter() < deadline:  # keep the body busy like a real benchmark
            sum(i * i for i in range(2000))
        samples_mid_run = monitor.summary().samples
    summary = monitor.summary()

    assert summary.samples >= 3
    assert samples_mid_run <= summary.samples
    assert summary.baseline_vram_mb >= 0.0
    assert summary.peak_vram_mb >= 0.0
    assert summary.delta_vram_mb == pytest.approx(
        summary.peak_vram_mb - summary.baseline_vram_mb, abs=0.01
    )
    assert summary.vram_budget_mb == DEFAULT_VRAM_BUDGET_MB == 4800.0
    assert summary.within_budget is True
    assert 0.0 <= summary.avg_cpu_percent <= summary.peak_cpu_percent <= 100.0
    assert monitor.gpu_name
    assert monitor.sample_errors == ()
    assert _monitor_threads() == []  # the daemon thread was joined before __exit__ returned


def test_vram_peak_monitor_stops_the_thread_and_closes_the_collector_when_the_body_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[str] = []
    original_close = harness_module.HardwareTelemetryCollector.close

    def tracking_close(self: harness_module.HardwareTelemetryCollector) -> None:
        original_close(self)
        closed.append(self.__class__.__name__)

    monkeypatch.setattr(harness_module.HardwareTelemetryCollector, "close", tracking_close)
    with pytest.raises(KeyError, match="body failed"), VramPeakMonitor(interval_s=0.02) as monitor:
        time.sleep(0.12)
        raise KeyError("body failed")

    assert closed == ["HardwareTelemetryCollector"]  # close() ran from the finally block
    assert monitor.sample_errors == ()
    assert monitor.summary().samples >= 2
    assert _monitor_threads() == []


def test_vram_peak_monitor_summary_is_safe_to_read_from_other_threads() -> None:
    summaries: list[ResourceSummary] = []

    def read_repeatedly(monitor: VramPeakMonitor) -> None:
        deadline = time.perf_counter() + 0.08
        while time.perf_counter() < deadline:
            summaries.append(monitor.summary())

    with VramPeakMonitor(interval_s=0.01) as monitor:
        readers = [
            threading.Thread(target=read_repeatedly, args=(monitor,)) for _ in range(4)
        ]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join(timeout=5.0)
        assert not any(reader.is_alive() for reader in readers)
    assert len(summaries) >= 4  # every reader kept a valid snapshot of the shared state
    assert all(summary.samples >= 1 and summary.within_budget is True for summary in summaries)
    assert _monitor_threads() == []


def test_vram_peak_monitor_validates_arguments_and_is_single_use() -> None:
    with pytest.raises(ValueError, match="interval_s"):
        VramPeakMonitor(interval_s=0.0)
    with pytest.raises(ValueError, match="vram_budget_mb"):
        VramPeakMonitor(vram_budget_mb=-1.0)
    with pytest.raises(ValueError, match="device_index"):
        VramPeakMonitor(device_index=-1)

    monitor = VramPeakMonitor(interval_s=5.0)  # slow enough that no poll races the assertions
    with pytest.raises(RuntimeError, match="before entering"):
        monitor.summary()
    with monitor:
        assert monitor.summary().samples == 1  # the baseline snapshot taken by __enter__
    with pytest.raises(RuntimeError, match="single-use"):
        monitor.__enter__()
    assert _monitor_threads() == []


def test_vram_peak_monitor_applies_the_configured_budget() -> None:
    with VramPeakMonitor(vram_budget_mb=1.0, interval_s=5.0) as monitor:
        tight = monitor.summary()
    with VramPeakMonitor(vram_budget_mb=4800.0, interval_s=5.0) as monitor:
        wide = monitor.summary()
    assert (tight.vram_budget_mb, wide.vram_budget_mb) == (1.0, 4800.0)
    assert tight.within_budget is (tight.peak_vram_mb <= 1.0)
    assert wide.within_budget is True
    assert _monitor_threads() == []


# --------------------------------------------------------------------------------------
# Golden-format WAV helpers
# --------------------------------------------------------------------------------------


def test_write_and_load_wav_pcm16_round_trip(tmp_path: Path) -> None:
    pcm = _tone()
    target = tmp_path / "nested" / "clip.wav"
    write_wav_pcm16(target, pcm)
    loaded, samplerate = load_wav_pcm16(target)
    info = sf.info(target)
    assert np.array_equal(loaded, pcm)
    assert samplerate == GOLDEN_SAMPLERATE_HZ == 16000
    assert (info.format, info.samplerate, info.channels, info.subtype) == (
        "WAV",
        16000,
        1,
        "PCM_16",
    )


@pytest.mark.parametrize(
    ("samplerate", "channels", "subtype", "container"),
    [
        (8000, 1, "PCM_16", "WAV"),
        (16000, 2, "PCM_16", "WAV"),
        (16000, 1, "FLOAT", "WAV"),
        (16000, 1, "PCM_24", "WAV"),
        (16000, 1, "PCM_16", "FLAC"),
    ],
    ids=["8kHz", "stereo", "float", "pcm24", "not-wav-container"],
)
def test_load_wav_pcm16_rejects_every_non_golden_format(
    tmp_path: Path, samplerate: int, channels: int, subtype: str, container: str
) -> None:
    samples = _tone() if channels == 1 else np.column_stack([_tone(), _tone()])
    target = tmp_path / "clip.wav"
    sf.write(target, samples, samplerate, format=container, subtype=subtype)
    with pytest.raises(ValueError, match="must be WAV / 16000 / 1 / PCM_16"):
        load_wav_pcm16(target)


def test_load_wav_pcm16_reports_missing_and_unreadable_files(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_wav_pcm16(tmp_path / "missing.wav")
    broken = tmp_path / "broken.wav"
    broken.write_text("this file is not audio", encoding="utf-8")
    with pytest.raises(ValueError, match="not a readable audio file"):
        load_wav_pcm16(broken)


def test_measure_pcm16_reports_digital_silence() -> None:
    measured = measure_pcm16(np.zeros(16000, dtype=np.int16), GOLDEN_SAMPLERATE_HZ)
    assert measured == PcmMeasurements(
        duration_sec=1.0, rms_dbfs=SILENCE_DBFS, peak_amplitude=0.0, clipped_fraction=0.0
    )


def test_measure_pcm16_computes_level_and_clipping_on_real_samples() -> None:
    square = np.tile(np.array([16384, -16384], dtype=np.int16), 8000)  # RMS = 0.5
    measured = measure_pcm16(square, GOLDEN_SAMPLERATE_HZ)
    assert measured.duration_sec == 1.0
    assert measured.rms_dbfs == -6.02  # 20 * log10(0.5)
    assert measured.peak_amplitude == 0.5
    assert measured.clipped_fraction == 0.0

    rails = measure_pcm16(np.array([32767, -32768, 5, -5], dtype=np.int16), GOLDEN_SAMPLERATE_HZ)
    assert rails.peak_amplitude == 1.0  # the int16 minimum must not overflow
    assert rails.clipped_fraction == 0.5


@pytest.mark.parametrize(
    ("samples", "samplerate", "message"),
    [
        (np.zeros(16, dtype=np.float32), 16000, "int16"),
        (np.zeros((16, 2), dtype=np.int16), 16000, "mono"),
        (np.zeros(16, dtype=np.int16), 0, "samplerate_hz"),
    ],
    ids=["float-dtype", "two-dimensions", "bad-samplerate"],
)
def test_measure_pcm16_rejects_invalid_input(
    samples: np.ndarray, samplerate: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        measure_pcm16(samples, samplerate)


def test_write_wav_pcm16_rejects_non_int16_samples(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="int16"):
        write_wav_pcm16(tmp_path / "clip.wav", np.zeros(16, dtype=np.float32))


def test_measure_wav_reads_a_file_without_keeping_its_samples(tmp_path: Path) -> None:
    target = tmp_path / "clip.wav"
    write_wav_pcm16(target, _tone())
    assert measure_wav(target) == measure_pcm16(_tone(), GOLDEN_SAMPLERATE_HZ)


# --------------------------------------------------------------------------------------
# write_benchmark_report
# --------------------------------------------------------------------------------------


def test_write_benchmark_report_writes_ascii_lf_json_and_creates_parents(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "reports" / "run.json"
    clip = GoldenClip(
        clip_id="vi_01",
        category="speech",
        style="short_clause",
        source_lang="vi",
        text="Chào mọi người",
        references={"en": "Hello everyone"},
        wav_path=Path("golden_audio") / "vi_01.wav",
        duration_sec=2.9,
        rms_dbfs=-18.4,
    )
    payload: dict[str, object] = {
        "wer": compute_wer("Hello, world", "hello world"),
        "latency": LatencyStats(4, 1.0, 2.5, 2.5, 3.85, 4.0),
        "clip": clip,
        "count": np.int64(30),
        "ratio": np.float32(0.5),
        "note": "Tiếng Việt 中文",
    }
    write_benchmark_report(target, payload)

    raw = target.read_bytes()
    assert b"\r" not in raw  # LF only
    assert raw.endswith(b"\n")
    assert raw.isascii()  # every non-ASCII character is \uXXXX-escaped
    text = raw.decode("ascii")
    assert '"note": "Ti\\u1ebfng Vi\\u1ec7t \\u4e2d\\u6587"' in text
    assert json.loads(text) == {
        "wer": 0.0,
        "latency": {
            "count": 4,
            "min_ms": 1.0,
            "mean_ms": 2.5,
            "p50_ms": 2.5,
            "p95_ms": 3.85,
            "max_ms": 4.0,
        },
        "clip": {
            "clip_id": "vi_01",
            "category": "speech",
            "style": "short_clause",
            "source_lang": "vi",
            "text": "Chào mọi người",
            "references": {"en": "Hello everyone"},
            "wav_path": "golden_audio/vi_01.wav",
            "duration_sec": 2.9,
            "rms_dbfs": -18.4,
        },
        "count": 30,
        "ratio": 0.5,
        "note": "Tiếng Việt 中文",
    }


def test_write_benchmark_report_rejects_nan_and_unknown_objects(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_benchmark_report(tmp_path / "nan.json", {"value": float("nan")})
    with pytest.raises(TypeError):
        write_benchmark_report(tmp_path / "object.json", {"value": object()})


# --------------------------------------------------------------------------------------
# load_golden_manifest
# --------------------------------------------------------------------------------------


def test_load_golden_manifest_validates_entries_and_resolves_paths(manifest_dir: Path) -> None:
    manifest_path = _write_manifest(
        manifest_dir,
        [
            _valid_speech_entry(voice="vi-VN-HoaiMyNeural", source_hash="abc123"),
            _valid_stress_entry(description="pure silence", voice=None),
        ],
    )
    speech, stress = load_golden_manifest(manifest_path)

    assert speech.wav_path == (manifest_dir / "golden_audio" / "vi_01.wav").resolve()
    assert (speech.clip_id, speech.category, speech.style, speech.source_lang) == (
        "vi_01",
        "speech",
        "short_clause",
        "vi",
    )
    assert speech.text == "Chào mọi người."
    assert speech.references == {"en": "Hello everyone.", "zh": "大家好。"}
    assert (speech.duration_sec, speech.rms_dbfs) == (0.5, -14.3)
    assert (stress.category, stress.style, stress.source_lang) == ("stress", "stress", "none")
    assert stress.text == ""
    assert stress.references == {}
    assert stress.wav_path.name == "stress_01_silence.wav"


@pytest.mark.parametrize(
    ("overrides", "remove_key", "message"),
    [
        ({}, "rms_dbfs", "missing key"),
        ({"typo": 1}, None, "unknown key"),
        ({"category": "noise"}, None, "'category' must be one of"),
        ({"style": "stress"}, None, "speech clip 'style'"),
        ({"source_lang": "fr"}, None, "'source_lang' must be one of"),
        ({"text": "   "}, None, "'text' must not be empty"),
        ({"references": {"en": "Hello everyone."}}, None, "'references' must cover exactly"),
        (
            {"references": {"vi": "Chào", "en": "Hello", "zh": "你好"}},
            None,
            "'references' must cover",
        ),
        ({"references": {"en": "  ", "zh": "你好"}}, None, "non-empty string"),
        ({"references": ["en", "zh"]}, None, "'references' must be a JSON object"),
        ({"duration_sec": 0}, None, "'duration_sec' must be greater than 0"),
        ({"duration_sec": True}, None, "'duration_sec' must be a number"),
        ({"rms_dbfs": 3.0}, None, "'rms_dbfs' must not exceed 0"),
        ({"wav_path": "golden_audio/missing.wav"}, None, "WAV file not found"),
        ({"wav_path": "../outside.wav"}, None, "must stay inside"),
        ({"voice": 7}, None, "optional 'voice'"),
        ({"description": 5}, None, "optional 'description'"),
        ({"source_hash": 42}, None, "optional 'source_hash'"),
        ({"clip_id": ""}, None, "'clip_id' must not be empty"),
        ({"rms_dbfs": "loud"}, None, "'rms_dbfs' must be a number"),
    ],
)
def test_load_golden_manifest_rejects_inconsistent_entries(
    manifest_dir: Path, overrides: dict[str, object], remove_key: str | None, message: str
) -> None:
    entry = _valid_speech_entry(**overrides)
    if remove_key is not None:
        del entry[remove_key]
    manifest_path = _write_manifest(manifest_dir, [entry])
    with pytest.raises(GoldenManifestError, match=message):
        load_golden_manifest(manifest_path)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"style": "short_clause"}, "stress clip 'style'"),
        ({"text": "xin chào"}, "'text' must be empty"),
        ({"references": {"en": "Hello"}}, "'references' must cover exactly"),
        ({"source_lang": "vi"}, "'text' must not be empty"),
    ],
)
def test_load_golden_manifest_rejects_stress_entries_with_speech_content(
    manifest_dir: Path, overrides: dict[str, object], message: str
) -> None:
    manifest_path = _write_manifest(manifest_dir, [_valid_stress_entry(**overrides)])
    with pytest.raises(GoldenManifestError, match=message):
        load_golden_manifest(manifest_path)


def test_load_golden_manifest_rejects_duplicate_clip_ids(manifest_dir: Path) -> None:
    manifest_path = _write_manifest(
        manifest_dir,
        [
            _valid_speech_entry(),
            _valid_stress_entry(clip_id="vi_01", wav_path="golden_audio/vi_01.wav"),
        ],
    )
    with pytest.raises(GoldenManifestError, match="duplicate clip_id"):
        load_golden_manifest(manifest_path)


@pytest.mark.parametrize(
    "raw_text",
    ["{not json", "[]", '{"clips": []}', '{"clips": [42]}', '{"clips": {}}'],
    ids=["broken-json", "root-list", "no-clips", "entry-not-object", "clips-not-list"],
)
def test_load_golden_manifest_rejects_broken_documents(
    manifest_dir: Path, raw_text: str
) -> None:
    manifest_path = manifest_dir / "golden_manifest.json"
    manifest_path.write_text(raw_text, encoding="utf-8")
    with pytest.raises(GoldenManifestError):
        load_golden_manifest(manifest_path)


def test_load_golden_manifest_reports_a_missing_manifest(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_golden_manifest(tmp_path / "golden_manifest.json")


def test_load_golden_manifest_tolerates_a_utf8_bom(manifest_dir: Path) -> None:
    manifest_path = manifest_dir / "golden_manifest.json"
    body = json.dumps({"clips": [_valid_speech_entry()]}).encode("utf-8")
    manifest_path.write_bytes(b"\xef\xbb\xbf" + body)
    assert [clip.clip_id for clip in load_golden_manifest(manifest_path)] == ["vi_01"]


# --------------------------------------------------------------------------------------
# Golden dataset: every assertion below reads the committed WAV files
# --------------------------------------------------------------------------------------


def test_golden_dataset_has_exactly_30_distinct_clips_in_the_required_mix(
    golden_clips: list[GoldenClip],
) -> None:
    assert len(golden_clips) == 30
    assert Counter(clip.category for clip in golden_clips) == {"speech": 24, "stress": 6}
    speech_langs = Counter(
        clip.source_lang for clip in golden_clips if clip.category == "speech"
    )
    assert speech_langs == {"vi": 8, "en": 8, "zh": 8}
    assert Counter(clip.style for clip in golden_clips) == {
        "short_clause": 12,
        "balanced_sentence": 12,
        "stress": 6,
    }
    assert {clip.source_lang for clip in golden_clips if clip.category == "stress"} == {"none"}
    assert sorted(path.name for path in AUDIO_DIR.glob("*.wav")) == sorted(
        f"{clip.clip_id}.wav" for clip in golden_clips
    )
    digests = {
        hashlib.sha256(clip.wav_path.read_bytes()).hexdigest() for clip in golden_clips
    }
    assert len(digests) == 30  # no two clips carry the same audio


def test_every_golden_wav_is_16khz_mono_pcm16(golden_clips: list[GoldenClip]) -> None:
    for clip in golden_clips:
        info = sf.info(clip.wav_path)
        assert (info.format, info.samplerate, info.channels, info.subtype) == (
            "WAV",
            16000,
            1,
            "PCM_16",
        ), clip.clip_id
        pcm, samplerate = load_wav_pcm16(clip.wav_path)  # raises ValueError on any drift
        assert samplerate == 16000, clip.clip_id
        assert pcm.dtype == np.int16 and pcm.ndim == 1 and pcm.size > 0, clip.clip_id


def test_speech_clips_are_audible_continuous_speech_with_reference_translations(
    golden_clips: list[GoldenClip],
) -> None:
    speech_clips = [clip for clip in golden_clips if clip.category == "speech"]
    assert len(speech_clips) == 24
    for clip in speech_clips:
        assert 1.0 <= clip.duration_sec <= 12.0, clip.clip_id
        assert clip.rms_dbfs > -35.0, clip.clip_id  # real audible speech, not silence
        pcm, _ = load_wav_pcm16(clip.wav_path)
        # Real speech fills the clip: at least half of the 10 ms frames are audible.
        assert float(np.mean(_frame_peaks(pcm) >= ACTIVE_FRAME_PEAK)) >= 0.5, clip.clip_id
        assert clip.text.strip(), clip.clip_id
        assert set(clip.references) == set(SPEECH_LANGS) - {clip.source_lang}, clip.clip_id
        assert all(value.strip() for value in clip.references.values()), clip.clip_id
        assert clip.source_lang in SPEECH_LANGS


def test_speech_clip_durations_match_their_style_window(golden_clips: list[GoldenClip]) -> None:
    for clip in (clip for clip in golden_clips if clip.category == "speech"):
        low, high = STYLE_WINDOW_SEC[clip.style]
        assert low <= clip.duration_sec <= high, f"{clip.clip_id} {clip.duration_sec} s"


def test_each_language_has_four_short_clauses_and_four_balanced_sentences(
    golden_clips: list[GoldenClip],
) -> None:
    for lang in SPEECH_LANGS:
        styles = Counter(
            clip.style
            for clip in golden_clips
            if clip.category == "speech" and clip.source_lang == lang
        )
        assert styles == {"short_clause": 4, "balanced_sentence": 4}, lang


def test_speech_clips_alternate_between_the_two_neural_voices_of_their_language(
    raw_manifest: dict[str, object],
) -> None:
    entries: list[dict[str, object]] = raw_manifest["clips"]
    for lang, voices in EXPECTED_VOICES.items():
        clip_voices = [
            entry["voice"]
            for entry in entries
            if entry["category"] == "speech" and entry["source_lang"] == lang
        ]
        assert clip_voices == [voices[index % 2] for index in range(8)], lang


def test_source_texts_are_written_in_the_script_of_their_language(
    golden_clips: list[GoldenClip],
) -> None:
    for clip in (clip for clip in golden_clips if clip.category == "speech"):
        if clip.source_lang == "zh":
            assert any("\u4e00" <= char <= "\u9fff" for char in clip.text), clip.clip_id
        elif clip.source_lang == "vi":
            decomposed = unicodedata.normalize("NFD", clip.text)
            assert any("\u0300" <= char <= "\u036f" for char in decomposed), clip.clip_id
        else:
            assert clip.text.isascii(), clip.clip_id


def test_speech_texts_carry_realistic_business_and_engineering_vocabulary(
    golden_clips: list[GoldenClip],
) -> None:
    speech_clips = [clip for clip in golden_clips if clip.category == "speech"]
    corpus = " ".join(
        f"{clip.text} {' '.join(clip.references.values())}" for clip in speech_clips
    ).lower()
    for term in ("kubernetes", "api", "sla"):
        assert term in corpus
    for pattern in (r"quý 4", "fourth-quarter", "第四季度", r"triển khai|deployment|部署"):
        assert re.search(pattern, corpus), pattern


def test_pure_silence_clip_is_digital_silence(golden_by_id: dict[str, GoldenClip]) -> None:
    clip = golden_by_id["stress_01_silence"]
    pcm, _ = load_wav_pcm16(clip.wav_path)
    measured = measure_pcm16(pcm, GOLDEN_SAMPLERATE_HZ)
    assert measured.peak_amplitude == 0.0
    assert not pcm.any()
    assert clip.rms_dbfs == SILENCE_DBFS
    assert (clip.category, clip.style, clip.source_lang) == ("stress", "stress", "none")


def test_synthetic_stress_clips_match_their_documented_character(
    golden_by_id: dict[str, GoldenClip],
) -> None:
    hum, _ = load_wav_pcm16(golden_by_id["stress_02_hvac_hum"].wav_path)
    assert _dominant_frequency_hz(hum) == pytest.approx(50.0, abs=5.0)  # mains fundamental
    assert np.all(_frame_peaks(hum) > 0)  # continuous tone + airflow, never silent

    clicks, _ = load_wav_pcm16(golden_by_id["stress_03_keyboard_clicks"].wav_path)
    click_peaks = _frame_peaks(clicks)
    assert click_peaks.max() / 32768.0 > 0.3  # clear impulses
    assert float(np.mean(click_peaks >= ACTIVE_FRAME_PEAK)) < 0.35  # separated by quiet gaps

    chime, _ = load_wav_pcm16(golden_by_id["stress_04_hold_chime"].wav_path)
    dominant_hz = _dominant_frequency_hz(chime)
    note_distance_hz = min(
        abs(dominant_hz - note) for note in (1046.5, 1318.5, 1568.0)  # C6, E6, G6
    )
    assert note_distance_hz < 20.0

    breath, _ = load_wav_pcm16(golden_by_id["stress_05_short_transient"].wav_path)
    active_frames = np.flatnonzero(_frame_peaks(breath) >= ACTIVE_FRAME_PEAK)
    assert 90 <= active_frames[0] <= 105  # the transient sits around the 1.0 s mark
    assert 20 <= active_frames[-1] - active_frames[0] + 1 <= 30  # and lasts about 260 ms


def test_speech_gap_clip_has_exactly_one_1_2s_silent_gap_between_two_speakers(
    golden_by_id: dict[str, GoldenClip],
) -> None:
    pcm, _ = load_wav_pcm16(golden_by_id["stress_06_speech_pause_gap"].wav_path)
    active_frames = np.flatnonzero(_frame_peaks(pcm) >= ACTIVE_FRAME_PEAK)
    quiet_runs = np.diff(active_frames) - 1
    assert (quiet_runs >= 20).sum() == 1  # one long pause only, everything else is speech
    longest_run = int(quiet_runs.max())
    assert longest_run * FRAME_SAMPLES == int(1.2 * GOLDEN_SAMPLERATE_HZ)  # exactly 1.2 s
    gap_start = int(np.argmax(quiet_runs))
    speech_before = int(np.sum(active_frames < active_frames[gap_start + 1]))
    speech_after = int(np.sum(active_frames > active_frames[gap_start]))
    assert speech_before >= 100 and speech_after >= 100  # >= 1 s of speech on each side
    assert (
        golden_by_id["stress_06_speech_pause_gap"].category == "stress"
        and golden_by_id["stress_06_speech_pause_gap"].style == "stress"
    )


@pytest.mark.parametrize(
    "spec", build.STRESS_SPECS[:5], ids=lambda spec: spec.clip_id
)
def test_synthetic_stress_clips_are_reproducible_from_seed_42(
    spec: build.StressSpec,
) -> None:
    first = build.to_pcm16(spec.synthesize(GOLDEN_SAMPLERATE_HZ, {}))
    second = build.to_pcm16(spec.synthesize(GOLDEN_SAMPLERATE_HZ, {}))
    on_disk, _ = load_wav_pcm16(AUDIO_DIR / f"{spec.clip_id}.wav")
    assert np.array_equal(first, second)  # deterministic for the fixed seed
    assert np.array_equal(first, on_disk)  # and identical to the committed clip


def test_speech_gap_clip_is_rebuilt_identically_from_its_two_source_clips(
    golden_by_id: dict[str, GoldenClip],
) -> None:
    speech_cores: dict[str, np.ndarray] = {}
    for clip_id in build.SPEECH_GAP_SEGMENTS:
        pcm, _ = load_wav_pcm16(golden_by_id[clip_id].wav_path)
        start, end = build.locate_speech(pcm, GOLDEN_SAMPLERATE_HZ)
        speech_cores[clip_id] = pcm[start:end]
    rebuilt = build.to_pcm16(build.synthesize_speech_gap(GOLDEN_SAMPLERATE_HZ, speech_cores))
    on_disk, _ = load_wav_pcm16(golden_by_id["stress_06_speech_pause_gap"].wav_path)
    assert np.array_equal(rebuilt, on_disk)


def test_golden_audio_total_size_stays_below_5_mb(golden_clips: list[GoldenClip]) -> None:
    total_bytes = sum(clip.wav_path.stat().st_size for clip in golden_clips)
    assert total_bytes < MAX_TOTAL_BYTES  # decimal reading
    assert total_bytes < 5 * 1024 * 1024  # PowerShell reading (Measure-Object / 1MB)


def test_manifest_measurements_match_the_wav_files_on_disk(
    golden_clips: list[GoldenClip],
) -> None:
    for clip in golden_clips:
        measured = measure_wav(clip.wav_path)
        assert measured.duration_sec == clip.duration_sec, clip.clip_id
        assert measured.rms_dbfs == clip.rms_dbfs, clip.clip_id
        assert measured.clipped_fraction <= 0.001, clip.clip_id


def test_manifest_wav_paths_are_relative_and_live_in_golden_audio(
    golden_clips: list[GoldenClip], raw_manifest: dict[str, object]
) -> None:
    entries: list[dict[str, object]] = raw_manifest["clips"]
    for entry in entries:
        relative = Path(str(entry["wav_path"]))
        assert not relative.is_absolute(), entry["clip_id"]
        assert relative.parts[0] == "golden_audio", entry["clip_id"]
    for clip in golden_clips:
        assert clip.wav_path.parent == AUDIO_DIR.resolve(), clip.clip_id


# --------------------------------------------------------------------------------------
# build_golden_dataset: reuse, regeneration and the pure helpers
# --------------------------------------------------------------------------------------


@pytest.mark.usefixtures("no_network_speech")
def test_build_dataset_is_idempotent_without_force(
    copied_dataset: tuple[Path, Path],
) -> None:
    """Every valid clip is reused: no network call, identical audio, a freshly written manifest."""
    audio_dir, manifest_path = copied_dataset
    wav_bytes_before = {path.name: path.read_bytes() for path in audio_dir.glob("*.wav")}
    assert len(wav_bytes_before) == 30

    result = build.build_dataset(
        audio_dir, manifest_path, generated_at=datetime(2026, 12, 12, tzinfo=UTC)
    )

    assert {row.status for row in result.rows} == {"reused"}
    assert not any(row.within_window is False for row in result.rows)
    assert {row.clip_id for row in result.rows} == set(build.ALL_CLIP_IDS)
    assert {path.name: path.read_bytes() for path in audio_dir.glob("*.wav")} == wav_bytes_before
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["generated_at"] == "2026-12-12T00:00:00+00:00"  # always rewritten
    assert manifest["stress_seed"] == 42
    assert manifest["audio_format"] == {
        "format": "WAV",
        "samplerate_hz": 16000,
        "channels": 1,
        "subtype": "PCM_16",
    }


@pytest.mark.usefixtures("no_network_speech")
def test_build_dataset_regenerates_only_missing_or_changed_clips(
    copied_dataset: tuple[Path, Path],
) -> None:
    audio_dir, manifest_path = copied_dataset
    (audio_dir / "stress_02_hvac_hum.wav").unlink()  # missing on disk
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    stale = next(
        clip for clip in manifest["clips"] if clip["clip_id"] == "stress_03_keyboard_clicks"
    )
    stale["source_hash"] = "no-longer-matches-the-recipe"  # recipe changed since it was built
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = build.build_dataset(audio_dir, manifest_path)

    generated = {row.clip_id for row in result.rows if row.status == "generated"}
    assert generated == {"stress_02_hvac_hum", "stress_03_keyboard_clicks"}
    assert sum(1 for row in result.rows if row.status == "reused") == 28
    for clip_id in generated:
        rebuilt, _ = load_wav_pcm16(audio_dir / f"{clip_id}.wav")
        committed, _ = load_wav_pcm16(AUDIO_DIR / f"{clip_id}.wav")
        assert np.array_equal(rebuilt, committed), clip_id  # deterministic regeneration
    refreshed = json.loads(manifest_path.read_text(encoding="utf-8"))
    stress_entries = [
        clip for clip in refreshed["clips"] if clip["category"] == "stress"
    ]
    stress_hashes = {clip["clip_id"]: clip["source_hash"] for clip in stress_entries}
    assert stress_hashes["stress_03_keyboard_clicks"] == build.STRESS_SPECS[2].source_hash


def test_build_dataset_rejects_a_layout_it_cannot_describe(tmp_path: Path) -> None:
    misplaced_audio_dir = tmp_path / "elsewhere" / "golden_audio"
    with pytest.raises(build.GoldenDatasetError, match="direct sub-folder"):
        build.build_dataset(misplaced_audio_dir, tmp_path / "golden_manifest.json")


def test_locate_speech_bounds_the_audible_samples() -> None:
    lead, tone, tail = (
        np.zeros(4800, dtype=np.int16),
        _tone(1.0),
        np.zeros(8000, dtype=np.int16),
    )
    pcm = np.concatenate((lead, tone, tail))
    start, end = build.locate_speech(pcm, GOLDEN_SAMPLERATE_HZ)
    assert (start, end) == (4800, 4800 + tone.size)
    assert build.locate_speech(np.zeros(3200, dtype=np.int16), GOLDEN_SAMPLERATE_HZ) == (0, 3200)
    assert build.locate_speech(np.zeros(0, dtype=np.int16), GOLDEN_SAMPLERATE_HZ) == (0, 0)


def test_to_pcm16_quantises_with_rounding_and_rejects_non_finite_samples() -> None:
    quantised = build.to_pcm16(np.array([0.5, -1.0, 2.0, 0.0]))
    assert quantised.dtype == np.int16
    assert quantised.tolist() == [16384, -32767, 32767, 0]
    with pytest.raises(build.GoldenDatasetError, match="non-finite"):
        build.to_pcm16(np.array([0.1, float("nan")]))
    with pytest.raises(build.GoldenDatasetError, match="non-finite"):
        build.to_pcm16(np.zeros(0))


def test_synthesize_speech_gap_places_exactly_1_2s_of_silence_between_the_segments() -> None:
    first = np.full(16000, 1000, dtype=np.int16)
    second = np.full(24000, 2000, dtype=np.int16)
    pcm = build.to_pcm16(
        build.synthesize_speech_gap(GOLDEN_SAMPLERATE_HZ, {"en_03": first, "en_04": second})
    )
    gap_samples = int(1.2 * GOLDEN_SAMPLERATE_HZ)
    assert pcm.size == 2400 + first.size + gap_samples + second.size + 3200
    assert np.array_equal(pcm[2400 : 2400 + first.size], first)
    assert not pcm[2400 + first.size : 2400 + first.size + gap_samples].any()
    assert np.array_equal(pcm[-3200 - second.size : -3200], second)


def test_decode_mp3_to_pcm16_rejects_bytes_that_are_not_audio() -> None:
    for payload in (b"", b"this is not an mp3 stream"):
        with pytest.raises(build.SpeechSynthesisError):
            build.decode_mp3_to_pcm16(payload)


def test_speech_specs_are_complete_and_consistently_hashed() -> None:
    assert len(build.SPEECH_SPECS) == 24
    assert len(build.STRESS_SPECS) == 6
    assert len(set(build.ALL_CLIP_IDS)) == 30
    assert build.SPEECH_GAP_SEGMENTS == ("en_03", "en_04")
    assert build.STRESS_SEED == 42
    for spec in build.SPEECH_SPECS:
        assert spec.clip_id.startswith(f"{spec.source_lang}_"), spec.clip_id
        assert set(spec.references) == set(SPEECH_LANGS) - {spec.source_lang}, spec.clip_id
        assert spec.voice in EXPECTED_VOICES[spec.source_lang], spec.clip_id
        assert re.fullmatch(r"[0-9a-f]{16}", spec.source_hash), spec.clip_id
        recipe = {"kind": "edge-tts", "recipe_version": 1, "voice": spec.voice, "text": spec.text}
        assert build.recipe_hash(recipe) == spec.source_hash, spec.clip_id


def test_builder_never_imports_subprocess_to_shell_out_for_audio() -> None:
    """The Work Order forbids calling ``ffmpeg.exe``: PyAV decodes every MP3 in-process."""
    assert "subprocess" not in vars(build)
