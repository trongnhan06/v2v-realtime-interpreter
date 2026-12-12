"""Build the 30-clip Golden Benchmark Audio Dataset (VI / EN / ZH + stress).

24 clips are real speech synthesised with Microsoft Edge neural voices through
``edge-tts`` -- a build-time tool only, never a runtime dependency of the app. The
6 stress clips are synthesised offline and deterministically from
``numpy.random.default_rng(42)``. Every clip is written as strict ``16 000 Hz`` /
``mono`` / ``PCM_16`` WAV below 5.0 MB in total, and ``golden_manifest.json`` is
always rewritten from measurements taken on the final samples.

Usage (Windows PowerShell)::

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\build_golden_dataset.py [--force]

Without ``--force`` an existing WAV is reused when it passes the golden format check
and its recorded ``source_hash`` still matches its recipe, so no clip is fetched
twice. MP3 bytes are decoded in-process with PyAV; no ``ffmpeg.exe`` is involved.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import logging
import math
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from importlib import metadata
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Final, Literal, cast

import av
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.harness import (  # noqa: E402
    GOLDEN_SAMPLERATE_HZ,
    PcmMeasurements,
    load_wav_pcm16,
    measure_pcm16,
    write_wav_pcm16,
)

BENCH_DIR: Final[Path] = Path(__file__).resolve().parent
AUDIO_DIR_NAME: Final[str] = "golden_audio"
MANIFEST_FILE_NAME: Final[str] = "golden_manifest.json"
MANIFEST_SCHEMA_VERSION: Final[int] = 1
#: Bump when a recipe keeps its text but its rendering must change.
RECIPE_VERSION: Final[int] = 1
STRESS_SEED: Final[int] = 42
#: "< 5.0 MB" read the decimal way (5,000,000 B) and the PowerShell way (5 x 1MB).
MAX_TOTAL_BYTES: Final[int] = 5_000_000
MIN_SPEECH_DURATION_SEC: Final[float] = 1.0
MAX_SPEECH_DURATION_SEC: Final[float] = 12.0
MIN_SPEECH_RMS_DBFS: Final[float] = -35.0
MAX_CLIPPED_FRACTION: Final[float] = 0.001
_STYLE_WINDOW_SEC: Final[dict[str, tuple[float, float]]] = {
    "short_clause": (2.0, 4.0),
    "balanced_sentence": (4.0, 7.0),
}
_TTS_MAX_ATTEMPTS: Final[int] = 6
_TTS_RETRY_DELAY_S: Final[float] = 3.0
_TTS_REQUEST_SPACING_S: Final[float] = 0.5
_INT16_FULL_SCALE: Final[int] = 32767
_WAV_HEADER_BYTES: Final[int] = 44
_SPEECH_FRAME_SEC: Final[float] = 0.010
_SPEECH_ACTIVE_THRESHOLD_DBFS: Final[float] = -50.0
_SPEECH_LEAD_PAD_SEC: Final[float] = 0.15
_SPEECH_TAIL_PAD_SEC: Final[float] = 0.20
#: ``stress_06`` = first segment + silence + second segment (two different speakers).
SPEECH_GAP_SEGMENTS: Final[tuple[str, str]] = ("en_03", "en_04")
_GAP_FIRST_ID: Final[str] = SPEECH_GAP_SEGMENTS[0]
_GAP_SECOND_ID: Final[str] = SPEECH_GAP_SEGMENTS[1]
SPEECH_GAP_SEC: Final[float] = 1.2
_EDGE_FADE_SEC: Final[float] = 0.005
_CHIME_NOTES_HZ: Final[tuple[float, float, float]] = (1046.50, 1318.51, 1567.98)  # C6, E6, G6
_CHIME_STARTS_SEC: Final[tuple[float, float, float]] = (0.20, 1.45, 2.70)
_TWO_PI: Final[float] = 2.0 * math.pi

_logger: Final[logging.Logger] = logging.getLogger(__name__)

SpeechStyle = Literal["short_clause", "balanced_sentence"]
SpeechLang = Literal["vi", "en", "zh"]
ClipStatus = Literal["generated", "reused"]
ReferenceRow = tuple[str, str, str, str, str]
SpeechCoreMap = Mapping[str, np.ndarray]
StressSynthesizer = Callable[[int, SpeechCoreMap], np.ndarray]


class SpeechSynthesisError(RuntimeError):
    """edge-tts (or the in-process MP3 decode) delivered no usable audio for a clip."""


class GoldenDatasetError(ValueError):
    """The dataset violates a hard requirement of the Work Order."""


# --------------------------------------------------------------------------------------
# Clip recipes
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SpeechSpec:
    """One real-speech clip: the sentence spoken by ``voice`` and its reference translations."""

    clip_id: str
    style: SpeechStyle
    source_lang: SpeechLang
    text: str
    references: dict[str, str]
    voice: str
    source_hash: str


@dataclass(frozen=True, slots=True)
class StressSpec:
    """One offline, deterministic stress clip (no network, no speech service)."""

    clip_id: str
    description: str
    synthesize: StressSynthesizer
    source_hash: str


def recipe_hash(recipe: dict[str, object]) -> str:
    canonical = json.dumps(recipe, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:16]


def _speech_specs(
    rows: tuple[ReferenceRow, ...], source_lang: SpeechLang, voices: tuple[str, str]
) -> tuple[SpeechSpec, ...]:
    """Turn ``(clip_id, style, text, reference, reference)`` rows into fully-hashed specs."""
    other_langs = tuple(lang for lang in ("vi", "en", "zh") if lang != source_lang)
    specs: list[SpeechSpec] = []
    for index, (clip_id, style, text, first, second) in enumerate(rows):
        if style not in _STYLE_WINDOW_SEC:
            raise GoldenDatasetError(f"{clip_id}: unknown clip style {style!r}")
        voice = voices[index % 2]
        specs.append(
            SpeechSpec(
                clip_id=clip_id,
                style=cast(SpeechStyle, style),
                source_lang=source_lang,
                text=text,
                references=dict(zip(other_langs, (first, second), strict=True)),
                voice=voice,
                source_hash=recipe_hash(
                    {
                        "kind": "edge-tts",
                        "recipe_version": RECIPE_VERSION,
                        "voice": voice,
                        "text": text,
                    }
                ),
            )
        )
    return tuple(specs)


# clip_id, style, spoken text, then the reference translation in each other language.
_VI_ROWS: Final[tuple[ReferenceRow, ...]] = (
    (
        "vi_01",
        "short_clause",
        "Chào mọi người, chúng ta bắt đầu cuộc họp nhé.",
        "Hello everyone, let's get started with the meeting.",
        "大家好，我们现在开始开会吧。",
    ),
    (
        "vi_02",
        "short_clause",
        "Mọi người nhìn thấy màn hình chia sẻ của tôi chứ?",
        "Can everyone see my shared screen?",
        "大家能看到我共享的屏幕吗？",
    ),
    (
        "vi_03",
        "short_clause",
        "Bản phát hành này lên production vào thứ Sáu.",
        "This release goes to production on Friday.",
        "这个版本周五上线生产环境。",
    ),
    (
        "vi_04",
        "short_clause",
        "SLA của khách hàng là 99 phần trăm.",
        "Our SLA with the customer is 99 percent.",
        "我们对客户的服务等级协议是 99%。",
    ),
    (
        "vi_05",
        "balanced_sentence",
        "Chúng ta cần cập nhật API gateway trước khi triển khai cluster Kubernetes "
        "lên production.",
        "We need to update the API gateway before deploying the Kubernetes cluster to "
        "production.",
        "在把 Kubernetes 集群部署到生产环境之前，我们需要先更新 API 网关。",
    ),
    (
        "vi_06",
        "balanced_sentence",
        "Doanh thu quý 4 tăng 20 phần trăm so với cùng kỳ, chủ yếu nhờ thị trường châu Á.",
        "Fourth-quarter revenue rose 20 percent year over year, driven mainly by the "
        "Asian market.",
        "第四季度营收同比增长 20%，主要得益于亚洲市场。",
    ),
    (
        "vi_07",
        "balanced_sentence",
        "Mình đề xuất chia nhỏ công việc này thành ba phần để giảm rủi ro về tiến độ "
        "tháng tới.",
        "I suggest splitting this work into three parts to reduce schedule risk next "
        "month.",
        "我建议把这项工作拆分成三个部分，以降低下个月的进度风险。",
    ),
    (
        "vi_08",
        "balanced_sentence",
        "Nếu độ trễ của API vẫn cao, chúng ta sẽ thêm bộ nhớ đệm cho các truy vấn đọc "
        "nhiều.",
        "If API response times stay high, we will add a cache for the most frequent "
        "read queries.",
        "如果 API 的响应时间仍然很高，我们会为高频读取查询添加缓存。",
    ),
)

_EN_ROWS: Final[tuple[ReferenceRow, ...]] = (
    (
        "en_01",
        "short_clause",
        "Good morning, everyone. Thanks for joining.",
        "Chào buổi sáng mọi người. Cảm ơn mọi người đã tham gia.",
        "大家早上好，感谢各位参加。",
    ),
    (
        "en_02",
        "short_clause",
        "Sorry, your audio is breaking up a little.",
        "Xin lỗi, âm thanh của bạn đang bị đứt quãng một chút.",
        "不好意思，你的声音有点断断续续。",
    ),
    (
        "en_03",
        "short_clause",
        "Let's park that for now and take it offline.",
        "Chúng ta hãy tạm gác vấn đề đó lại và bàn riêng sau.",
        "这个问题我们先放一放，会后单独讨论。",
    ),
    (
        "en_04",
        "short_clause",
        "Can you go back to the previous slide, please?",
        "Bạn có thể quay lại slide trước được không?",
        "能请你回到上一张幻灯片吗？",
    ),
    (
        "en_05",
        "balanced_sentence",
        "Last night's production deployment failed because the Kubernetes cluster ran out "
        "of memory.",
        "Buổi tối qua bản triển khai lên production đã thất bại vì cụm Kubernetes bị hết "
        "bộ nhớ.",
        "昨晚的生产环境部署失败，因为 Kubernetes 集群的内存用完了。",
    ),
    (
        "en_06",
        "balanced_sentence",
        "We are on track to hit the SLA, with latency under one second for most requests.",
        "Chúng ta đang đúng tiến độ để đạt SLA, độ trễ dưới một giây cho hầu hết các "
        "yêu cầu.",
        "我们有望达成服务等级协议，大多数请求的延迟都在一秒以内。",
    ),
    (
        "en_07",
        "balanced_sentence",
        "I will share the updated API documentation with the QA team right after this "
        "call.",
        "Ngay sau cuộc gọi này, tôi sẽ gửi tài liệu API đã cập nhật cho đội QA.",
        "这次会议结束后，我会把更新后的 API 文档发给测试团队。",
    ),
    (
        "en_08",
        "balanced_sentence",
        "Fourth-quarter revenue grew twenty percent year over year, led by enterprise "
        "customers.",
        "Doanh thu quý bốn tăng hai mươi phần trăm so với cùng kỳ, chủ yếu nhờ khách "
        "hàng doanh nghiệp.",
        "第四季度营收同比增长 20%，主要来自企业客户的推动。",
    ),
)

_ZH_ROWS: Final[tuple[ReferenceRow, ...]] = (
    (
        "zh_01",
        "short_clause",
        "各位好，请先看一下今天的议程。",
        "Chào mọi người, mời mọi người xem chương trình hôm nay trước.",
        "Hi everyone, please take a look at today's agenda first.",
    ),
    (
        "zh_02",
        "short_clause",
        "不好意思，我的麦克风刚才静音了。",
        "Xin lỗi, micro của tôi vừa bị tắt tiếng.",
        "Sorry, my microphone was muted just now.",
    ),
    (
        "zh_03",
        "short_clause",
        "这个数据能不能再确认一下？",
        "Dữ liệu này có thể xác nhận lại một lần nữa không?",
        "Could we double-check this data one more time?",
    ),
    (
        "zh_04",
        "short_clause",
        "测试环境今天下午会更新到最新版本。",
        "Môi trường thử nghiệm sẽ được cập nhật lên phiên bản mới nhất vào chiều nay.",
        "The test environment will be updated to the latest version this afternoon.",
    ),
    (
        "zh_05",
        "balanced_sentence",
        "我们需要在本周五之前完成 API 网关的升级，并通知所有客户。",
        "Cần hoàn tất nâng cấp API gateway trước thứ Sáu và thông báo cho tất cả khách "
        "hàng.",
        "We need to finish the API gateway upgrade before Friday and notify all "
        "customers.",
    ),
    (
        "zh_06",
        "balanced_sentence",
        "生产环境的响应时间超标，请运维团队立刻排查。",
        "Độ trễ của môi trường production đang vượt ngưỡng, đề nghị đội vận hành kiểm "
        "tra ngay.",
        "Response times in production exceed the limit; the ops team must investigate "
        "right away.",
    ),
    (
        "zh_07",
        "balanced_sentence",
        "这个季度的目标是把客户流失率降低百分之十五，请大家多多配合。",
        "Mục tiêu quý này là giảm 15% tỷ lệ khách hàng rời bỏ, mong mọi người cùng "
        "phối hợp.",
        "Our goal this quarter is to cut customer churn by fifteen percent, so please "
        "support it.",
    ),
    (
        "zh_08",
        "balanced_sentence",
        "我建议把数据库迁移放到周末做，这样对用户影响最小。",
        "Đề nghị di chuyển cơ sở dữ liệu vào cuối tuần để ảnh hưởng tới người dùng là "
        "nhỏ nhất.",
        "I suggest doing the database migration on the weekend to minimize impact on "
        "users.",
    ),
)

SPEECH_SPECS: Final[tuple[SpeechSpec, ...]] = (
    *_speech_specs(_VI_ROWS, "vi", ("vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural")),
    *_speech_specs(_EN_ROWS, "en", ("en-US-AndrewNeural", "en-US-JennyNeural")),
    *_speech_specs(_ZH_ROWS, "zh", ("zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural")),
)
_SPEECH_HASH_BY_ID: Final[dict[str, str]] = {
    spec.clip_id: spec.source_hash for spec in SPEECH_SPECS
}


# --------------------------------------------------------------------------------------
# Offline stress synthesis (deterministic: numpy.random.default_rng(42))
# Every synthesizer returns float64 samples in [-1, 1]; `to_pcm16` quantises them once.
# --------------------------------------------------------------------------------------


def _time_axis(duration_sec: float, samplerate_hz: int) -> tuple[np.ndarray, int]:
    sample_count = int(round(duration_sec * samplerate_hz))
    return np.arange(sample_count, dtype=np.float64) / samplerate_hz, sample_count


def _band_shape(
    noise: np.ndarray, samplerate_hz: int, band_hz: tuple[float, float], order: int = 4
) -> np.ndarray:
    """Colour white noise with a zero-phase Butterworth band response (magnitude only)."""
    low_hz, high_hz = band_hz
    frequencies = np.fft.rfftfreq(noise.size, d=1.0 / samplerate_hz)
    response = 1.0 / np.sqrt(1.0 + (frequencies / high_hz) ** (2 * order))
    if low_hz > 0.0:
        high_pass = 1.0 / np.sqrt(
            1.0 + (low_hz / np.maximum(frequencies, 1e-6)) ** (2 * order)
        )
        response = response * high_pass
    return np.fft.irfft(np.fft.rfft(noise) * response, n=noise.size)


def _scale_to_peak(signal: np.ndarray, peak: float) -> np.ndarray:
    return signal * (peak / float(np.max(np.abs(signal))))


def _scale_to_rms(signal: np.ndarray, rms_dbfs: float) -> np.ndarray:
    rms = float(np.sqrt(np.mean(np.square(signal))))
    return signal * (10.0 ** (rms_dbfs / 20.0) / rms)


def _apply_edge_fades(signal: np.ndarray, samplerate_hz: int, fade_sec: float) -> np.ndarray:
    """Linear fade-in / fade-out so a continuous signal starts and ends at exactly zero."""
    faded = signal.copy()
    fade_samples = min(int(round(fade_sec * samplerate_hz)), faded.size // 2)
    if fade_samples > 0:
        ramp = np.linspace(0.0, 1.0, fade_samples, endpoint=False)
        faded[:fade_samples] *= ramp
        faded[-fade_samples:] *= ramp[::-1]
    return faded


def _add_burst(
    track: np.ndarray, start_sec: float, burst: np.ndarray, samplerate_hz: int
) -> None:
    """Add ``burst`` into ``track`` at ``start_sec``, clipped to the end of the track."""
    start = int(round(start_sec * samplerate_hz))
    end = min(track.size, start + burst.size)
    if start < end:
        track[start:end] += burst[: end - start]


def _noise_burst(
    rng: np.random.Generator,
    samplerate_hz: int,
    *,
    band_hz: tuple[float, float],
    decay_ms: float,
    length_ms: float,
) -> np.ndarray:
    sample_count = max(8, int(round(length_ms / 1000.0 * samplerate_hz)))
    envelope = np.exp(-np.arange(sample_count) / (decay_ms / 1000.0 * samplerate_hz))
    return _band_shape(rng.standard_normal(sample_count), samplerate_hz, band_hz) * envelope


def synthesize_silence(samplerate_hz: int, _speech_cores: SpeechCoreMap) -> np.ndarray:
    """Pure digital silence: every sample is exactly zero."""
    return np.zeros(int(round(3.0 * samplerate_hz)), dtype=np.float64)


def synthesize_hvac_hum(samplerate_hz: int, _speech_cores: SpeechCoreMap) -> np.ndarray:
    """Low HVAC hum: 50 Hz mains fundamental with harmonics, a slow fan beat and airflow."""
    rng = np.random.default_rng(STRESS_SEED)
    time_sec, sample_count = _time_axis(5.0, samplerate_hz)
    hum = (
        0.50 * np.sin(_TWO_PI * 50.0 * time_sec)
        + 0.28 * np.sin(_TWO_PI * 100.0 * time_sec + 0.6)
        + 0.14 * np.sin(_TWO_PI * 150.0 * time_sec + 1.3)
        + 0.07 * np.sin(_TWO_PI * 200.0 * time_sec + 2.1)
        + 0.035 * np.sin(_TWO_PI * 300.0 * time_sec + 0.2)
    )
    hum *= 1.0 + 0.08 * np.sin(_TWO_PI * 0.35 * time_sec + 0.4)
    airflow = _band_shape(rng.standard_normal(sample_count), samplerate_hz, (80.0, 700.0))
    mix = _scale_to_peak(hum, 0.75) + _scale_to_peak(airflow, 0.25)
    return _apply_edge_fades(_scale_to_rms(mix, -38.0), samplerate_hz, _EDGE_FADE_SEC)


def synthesize_keyboard_clicks(samplerate_hz: int, _speech_cores: SpeechCoreMap) -> np.ndarray:
    """Mechanical typing in bursts: bright key-down clicks plus softer key-up thocks."""
    rng = np.random.default_rng(STRESS_SEED)
    _, sample_count = _time_axis(5.0, samplerate_hz)
    track = np.zeros(sample_count, dtype=np.float64)
    last_possible_press = 5.0 - 0.02  # keeps every burst inside the clip
    cursor = 0.35
    while cursor < last_possible_press:
        burst_end = min(cursor + float(rng.uniform(1.2, 2.6)), last_possible_press)
        while cursor < burst_end:
            press = _noise_burst(
                rng, samplerate_hz, band_hz=(1800.0, 5200.0), decay_ms=1.2, length_ms=5.0
            )
            _add_burst(track, cursor, press * rng.uniform(0.55, 1.0), samplerate_hz)
            release_at = cursor + float(rng.uniform(0.055, 0.115))
            if release_at < last_possible_press:
                release = _noise_burst(
                    rng, samplerate_hz, band_hz=(300.0, 1500.0), decay_ms=2.5, length_ms=9.0
                )
                _add_burst(
                    track, release_at, release * rng.uniform(0.25, 0.45), samplerate_hz
                )
            cursor += float(rng.lognormal(mean=math.log(0.14), sigma=0.45))
        cursor += float(rng.uniform(0.35, 1.1))
    return _scale_to_peak(track, 10.0 ** (-9.0 / 20.0))


def _bell_tone(
    frequency_hz: float, samplerate_hz: int, length_sec: float = 0.9
) -> np.ndarray:
    time_sec, sample_count = _time_axis(length_sec, samplerate_hz)
    tone = np.zeros(sample_count, dtype=np.float64)
    for partial_index, amplitude in enumerate((1.0, 0.35, 0.12, 0.05)):
        decay_sec = 0.22 / (1.0 + 0.6 * partial_index)  # higher partials die out sooner
        tone += (
            amplitude
            * np.exp(-time_sec / decay_sec)
            * np.sin(_TWO_PI * frequency_hz * (partial_index + 1) * time_sec)
        )
    attack = min(sample_count, int(round(0.008 * samplerate_hz)))
    tone[:attack] *= 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, attack))
    return tone


def synthesize_hold_chime(samplerate_hz: int, _speech_cores: SpeechCoreMap) -> np.ndarray:
    """Three ascending C6-E6-G6 ``please hold`` chimes with decaying partials."""
    _, sample_count = _time_axis(4.0, samplerate_hz)
    track = np.zeros(sample_count, dtype=np.float64)
    for chime_start in _CHIME_STARTS_SEC:
        for note_index, frequency in enumerate(_CHIME_NOTES_HZ):
            note = _bell_tone(frequency, samplerate_hz)
            _add_burst(track, chime_start + 0.16 * note_index, note, samplerate_hz)
    loud = _scale_to_peak(track, 10.0 ** (-6.0 / 20.0))
    return _apply_edge_fades(loud, samplerate_hz, _EDGE_FADE_SEC)


def synthesize_short_transient(samplerate_hz: int, _speech_cores: SpeechCoreMap) -> np.ndarray:
    """One short breath (band-limited noise, smooth envelope) in otherwise empty audio."""
    rng = np.random.default_rng(STRESS_SEED)
    _, sample_count = _time_axis(2.5, samplerate_hz)
    track = np.zeros(sample_count, dtype=np.float64)
    breath_length = int(round(0.26 * samplerate_hz))
    breath = _band_shape(
        rng.standard_normal(breath_length), samplerate_hz, (350.0, 3800.0)
    )
    attack = int(round(0.06 * samplerate_hz))
    release = int(round(0.09 * samplerate_hz))
    envelope = np.ones(breath_length)
    envelope[:attack] = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, attack))
    envelope[breath_length - release :] = 0.5 + 0.5 * np.cos(
        np.linspace(0.0, math.pi, release)
    )
    _add_burst(track, 1.00, breath * envelope, samplerate_hz)
    return _scale_to_peak(track, 10.0 ** (-20.0 / 20.0))


def synthesize_speech_gap(samplerate_hz: int, speech_cores: SpeechCoreMap) -> np.ndarray:
    """Two real speech segments around exactly 1.2 s of silence (speaker change)."""
    lead = np.zeros(int(round(_SPEECH_LEAD_PAD_SEC * samplerate_hz)))
    gap = np.zeros(int(round(SPEECH_GAP_SEC * samplerate_hz)))
    tail = np.zeros(int(round(_SPEECH_TAIL_PAD_SEC * samplerate_hz)))
    first = speech_cores[_GAP_FIRST_ID].astype(np.float64) / _INT16_FULL_SCALE
    second = speech_cores[_GAP_SECOND_ID].astype(np.float64) / _INT16_FULL_SCALE
    return np.concatenate((lead, first, gap, second, tail))


def _stress_recipe_hash(synthesizer: str, extra: dict[str, object] | None = None) -> str:
    recipe: dict[str, object] = {
        "kind": "stress",
        "recipe_version": RECIPE_VERSION,
        "synthesizer": synthesizer,
        "seed": STRESS_SEED,
    }
    if extra is not None:
        recipe.update(extra)
    return recipe_hash(recipe)


STRESS_SPECS: Final[tuple[StressSpec, ...]] = (
    StressSpec(
        clip_id="stress_01_silence",
        description="Pure digital silence: every sample is exactly zero.",
        synthesize=synthesize_silence,
        source_hash=_stress_recipe_hash("synthesize_silence"),
    ),
    StressSpec(
        clip_id="stress_02_hvac_hum",
        description="Low HVAC hum at about -38 dBFS: 50 Hz mains fundamental, harmonics, "
        "slow fan beat and airflow noise.",
        synthesize=synthesize_hvac_hum,
        source_hash=_stress_recipe_hash("synthesize_hvac_hum"),
    ),
    StressSpec(
        clip_id="stress_03_keyboard_clicks",
        description="Mechanical keyboard impulses in typing bursts (log-normal inter-key "
        "timing), no speech.",
        synthesize=synthesize_keyboard_clicks,
        source_hash=_stress_recipe_hash("synthesize_keyboard_clicks"),
    ),
    StressSpec(
        clip_id="stress_04_hold_chime",
        description="Three ascending C6-E6-G6 'please hold' chimes with decaying partials.",
        synthesize=synthesize_hold_chime,
        source_hash=_stress_recipe_hash("synthesize_hold_chime"),
    ),
    StressSpec(
        clip_id="stress_05_short_transient",
        description="A single 260 ms breath transient at 1.0 s inside otherwise empty audio.",
        synthesize=synthesize_short_transient,
        source_hash=_stress_recipe_hash("synthesize_short_transient"),
    ),
    StressSpec(
        clip_id="stress_06_speech_pause_gap",
        description=f"{_GAP_FIRST_ID} speech + 1.2 s digital silence + {_GAP_SECOND_ID} "
        "speech: two speakers with a pause in between, for VAD offset/onset tests.",
        synthesize=synthesize_speech_gap,
        source_hash=_stress_recipe_hash(
            "synthesize_speech_gap",
            {
                "gap_sec": SPEECH_GAP_SEC,
                "segments": [
                    _SPEECH_HASH_BY_ID[_GAP_FIRST_ID],
                    _SPEECH_HASH_BY_ID[_GAP_SECOND_ID],
                ],
            },
        ),
    ),
)

ALL_CLIP_IDS: Final[tuple[str, ...]] = tuple(
    spec.clip_id for spec in (*SPEECH_SPECS, *STRESS_SPECS)
)


# --------------------------------------------------------------------------------------
# Real speech: edge-tts over the network + in-process PyAV decode
# --------------------------------------------------------------------------------------


def _load_edge_tts() -> tuple[ModuleType, tuple[type[Exception], ...]]:
    """Import edge-tts lazily and report the exception types that are worth retrying."""
    try:
        import aiohttp
        import edge_tts
        from edge_tts.exceptions import EdgeTTSException
    except ImportError as exc:
        raise SpeechSynthesisError(
            "edge-tts is not installed in .venv; install the build-time tool with: "
            "D:\\BTL\\.venv\\Scripts\\python.exe -m pip install --only-binary=:all: edge-tts"
        ) from exc
    return edge_tts, (EdgeTTSException, aiohttp.ClientError, TimeoutError, OSError)


async def _stream_mp3(edge_tts: ModuleType, text: str, voice: str) -> bytes:
    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, voice).stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


def synthesize_speech_mp3(text: str, voice: str) -> bytes:
    """Fetch real neural speech as MP3 bytes, retrying transient service failures."""
    edge_tts, transient_errors = _load_edge_tts()
    last_error: Exception | None = None
    for attempt in range(1, _TTS_MAX_ATTEMPTS + 1):
        delay_s = _TTS_REQUEST_SPACING_S if attempt == 1 else _TTS_RETRY_DELAY_S * (attempt - 1)
        time.sleep(delay_s)  # space requests out; back off linearly on retries
        try:
            mp3_bytes = asyncio.run(_stream_mp3(edge_tts, text, voice))
        except transient_errors as exc:
            last_error = exc
            _logger.warning(
                "edge-tts attempt %d/%d failed for voice %s: %s",
                attempt,
                _TTS_MAX_ATTEMPTS,
                voice,
                exc,
            )
            continue
        if not mp3_bytes:
            last_error = SpeechSynthesisError(f"edge-tts returned no audio for voice {voice!r}")
            _logger.warning(
                "edge-tts attempt %d/%d returned no audio for voice %s",
                attempt,
                _TTS_MAX_ATTEMPTS,
                voice,
            )
            continue
        return mp3_bytes
    raise SpeechSynthesisError(
        f"edge-tts could not synthesise {len(text)} characters with voice {voice!r} after "
        f"{_TTS_MAX_ATTEMPTS} attempts; last error: {last_error}"
    ) from last_error


def decode_mp3_to_pcm16(mp3_bytes: bytes) -> np.ndarray:
    """Decode an MP3 byte stream to mono int16 PCM at 16 kHz entirely in-process (PyAV)."""
    av.logging.set_level(av.logging.ERROR)
    chunks: list[np.ndarray] = []
    try:
        with av.open(io.BytesIO(mp3_bytes)) as container:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=GOLDEN_SAMPLERATE_HZ)
            for frame in container.decode(audio=0):
                for resampled in resampler.resample(frame):
                    chunks.append(resampled.to_ndarray().reshape(-1))
            for resampled in resampler.resample(None):  # flush the resampler tail
                chunks.append(resampled.to_ndarray().reshape(-1))
    except av.FFmpegError as exc:
        raise SpeechSynthesisError(
            f"PyAV could not decode the edge-tts MP3 stream: {exc}"
        ) from exc
    if not chunks:
        raise SpeechSynthesisError(
            "PyAV decoded no audio frames from the edge-tts MP3 stream."
        )
    return np.ascontiguousarray(np.concatenate(chunks), dtype=np.int16)


def locate_speech(samples: np.ndarray, samplerate_hz: int) -> tuple[int, int]:
    """Return the ``[start, end)`` sample range of audible speech in an int16 clip.

    A 10 ms frame is active when its peak reaches ``-50 dBFS``. When nothing is audible
    the whole clip is returned, so the loudness check reports it instead of hiding it.
    """
    if samples.size == 0:
        return 0, 0
    frame_samples = max(1, int(round(_SPEECH_FRAME_SEC * samplerate_hz)))
    padded = np.pad(samples.astype(np.int32), (0, (-samples.size) % frame_samples))
    frame_peak = np.max(np.abs(padded.reshape(-1, frame_samples)), axis=1)
    threshold = 32768.0 * 10.0 ** (_SPEECH_ACTIVE_THRESHOLD_DBFS / 20.0)
    active_frames = np.flatnonzero(frame_peak >= threshold)
    if active_frames.size == 0:
        return 0, samples.size
    return (
        int(active_frames[0]) * frame_samples,
        int(active_frames[-1] + 1) * frame_samples,
    )


def render_speech_clip(mp3_bytes: bytes) -> np.ndarray:
    """Decode edge-tts MP3, trim the service's lead/tail silence and pad to a tidy clip."""
    samplerate_hz = GOLDEN_SAMPLERATE_HZ
    decoded = decode_mp3_to_pcm16(mp3_bytes)
    speech_start, speech_end = locate_speech(decoded, samplerate_hz)
    lead = int(round(_SPEECH_LEAD_PAD_SEC * samplerate_hz))
    tail = int(round(_SPEECH_TAIL_PAD_SEC * samplerate_hz))
    clip_start = max(0, speech_start - lead)
    clip_end = min(decoded.size, speech_end + tail)
    clip = decoded[clip_start:clip_end]
    _logger.info(
        "Trimmed %.3f s of lead and %.3f s of tail silence; clip is %.3f s long.",
        clip_start / samplerate_hz,
        (decoded.size - clip_end) / samplerate_hz,
        clip.size / samplerate_hz,
    )
    return clip


def to_pcm16(signal: np.ndarray) -> np.ndarray:
    """Quantise a float signal in [-1, 1] to int16 with plain rounding (deterministic)."""
    if signal.size == 0 or not bool(np.all(np.isfinite(signal))):
        raise GoldenDatasetError("A stress generator produced empty or non-finite samples.")
    scaled = np.clip(np.round(signal * _INT16_FULL_SCALE), -32768, _INT16_FULL_SCALE)
    return scaled.astype(np.int16)


# --------------------------------------------------------------------------------------
# Dataset assembly
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BuildRow:
    """Console-facing outcome for one clip."""

    clip_id: str
    category: str
    source_lang: str
    status: ClipStatus
    duration_sec: float
    rms_dbfs: float
    within_window: bool | None  # None for stress clips, which have no style window


@dataclass(frozen=True, slots=True)
class BuildResult:
    rows: tuple[BuildRow, ...]
    total_bytes: int
    audio_dir: Path
    manifest_path: Path


def _load_source_hashes(manifest_path: Path) -> dict[str, str]:
    """Read ``clip_id -> source_hash`` from a previous manifest (empty when unusable)."""
    if not manifest_path.is_file():
        return {}
    try:
        payload: object = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict) or not isinstance(payload.get("clips"), list):
            return {}
        return {
            str(clip["clip_id"]): str(clip["source_hash"])
            for clip in payload["clips"]
            if isinstance(clip, dict) and isinstance(clip.get("source_hash"), str)
        }
    except (ValueError, KeyError, TypeError):
        _logger.warning("%s is unreadable; every clip will be regenerated.", manifest_path)
        return {}


def _reuse_existing_wav(
    target: Path, recorded_hash: str | None, expected_hash: str
) -> np.ndarray | None:
    """Return the samples of an existing clip, or ``None`` when it must be regenerated."""
    if recorded_hash != expected_hash:
        return None
    try:
        return load_wav_pcm16(target)[0]
    except (FileNotFoundError, ValueError) as exc:
        _logger.info("Regenerating %s: %s", target.name, exc)
        return None


def _render_speech(spec: SpeechSpec) -> np.ndarray:
    _logger.info("Synthesising %s with %s", spec.clip_id, spec.voice)
    return render_speech_clip(synthesize_speech_mp3(spec.text, spec.voice))


def _render_stress(spec: StressSpec, speech_cores: SpeechCoreMap) -> np.ndarray:
    _logger.info("Synthesising %s (offline, seed %d)", spec.clip_id, STRESS_SEED)
    return to_pcm16(spec.synthesize(GOLDEN_SAMPLERATE_HZ, speech_cores))


def _collect_clip(
    target: Path,
    recorded_hash: str | None,
    expected_hash: str,
    force: bool,
    generate: Callable[[], np.ndarray],
    pending_writes: dict[Path, np.ndarray],
) -> tuple[np.ndarray, ClipStatus]:
    """Reuse the WAV on disk when it is valid and current, otherwise generate and queue it."""
    if not force:
        samples = _reuse_existing_wav(target, recorded_hash, expected_hash)
        if samples is not None:
            return samples, "reused"
    samples = generate()
    pending_writes[target] = samples
    return samples, "generated"


def _validate_dataset(pcm_by_clip_id: Mapping[str, np.ndarray]) -> dict[str, PcmMeasurements]:
    """Measure every clip and enforce the hard Work Order limits before anything is written."""
    measurements = {
        clip_id: measure_pcm16(pcm, GOLDEN_SAMPLERATE_HZ)
        for clip_id, pcm in pcm_by_clip_id.items()
    }
    for spec in SPEECH_SPECS:
        clip_measurements = measurements[spec.clip_id]
        duration_sec = clip_measurements.duration_sec
        if not MIN_SPEECH_DURATION_SEC <= duration_sec <= MAX_SPEECH_DURATION_SEC:
            raise GoldenDatasetError(
                f"{spec.clip_id} lasts {duration_sec:.3f} s; every speech clip must be "
                f"{MIN_SPEECH_DURATION_SEC:.1f}-{MAX_SPEECH_DURATION_SEC:.1f} s."
            )
        low, high = _STYLE_WINDOW_SEC[spec.style]
        if not low <= duration_sec <= high:  # the style window is a target: warn, not fail
            _logger.warning(
                "%s lasts %.3f s, outside its %s window of %.1f-%.1f s.",
                spec.clip_id,
                duration_sec,
                spec.style,
                low,
                high,
            )
        if clip_measurements.rms_dbfs <= MIN_SPEECH_RMS_DBFS:
            raise GoldenDatasetError(
                f"{spec.clip_id} measures {clip_measurements.rms_dbfs:.2f} dBFS; every "
                f"speech clip must be louder than {MIN_SPEECH_RMS_DBFS:.1f} dBFS."
            )
    if measurements["stress_01_silence"].peak_amplitude != 0.0:
        raise GoldenDatasetError("stress_01_silence must be pure digital silence (peak 0.0).")
    for clip_id, clip_measurements in measurements.items():
        if clip_measurements.clipped_fraction > MAX_CLIPPED_FRACTION:
            raise GoldenDatasetError(
                f"{clip_id} has {clip_measurements.clipped_fraction:.3%} of its samples on the "
                "int16 rails; golden clips must not clip."
            )
    estimated_total = sum(pcm.size * 2 + _WAV_HEADER_BYTES for pcm in pcm_by_clip_id.values())
    if estimated_total >= MAX_TOTAL_BYTES:
        raise GoldenDatasetError(
            f"The {len(pcm_by_clip_id)} clips would take about {estimated_total / 1e6:.2f} MB; "
            f"the dataset must stay below {MAX_TOTAL_BYTES / 1e6:.1f} MB."
        )
    return measurements


def _speech_entry(
    spec: SpeechSpec, wav_path: PurePosixPath, measured: PcmMeasurements
) -> dict[str, object]:
    return {
        "clip_id": spec.clip_id,
        "category": "speech",
        "style": spec.style,
        "source_lang": spec.source_lang,
        "text": spec.text,
        "references": dict(spec.references),
        "wav_path": wav_path.as_posix(),
        "duration_sec": measured.duration_sec,
        "rms_dbfs": measured.rms_dbfs,
        "voice": spec.voice,
        "source_hash": spec.source_hash,
    }


def _stress_entry(
    spec: StressSpec, wav_path: PurePosixPath, measured: PcmMeasurements
) -> dict[str, object]:
    return {
        "clip_id": spec.clip_id,
        "category": "stress",
        "style": "stress",
        "source_lang": "none",
        "text": "",
        "references": {},
        "wav_path": wav_path.as_posix(),
        "duration_sec": measured.duration_sec,
        "rms_dbfs": measured.rms_dbfs,
        "voice": None,
        "description": spec.description,
        "source_hash": spec.source_hash,
    }


def _speech_synthesizer_label() -> str:
    try:
        version = metadata.version("edge-tts")
    except metadata.PackageNotFoundError:
        version = "not installed"
    return (
        f"edge-tts {version} (Microsoft Edge neural voices); build-time tool, "
        "not a runtime dependency of the app"
    )


def write_golden_manifest(
    manifest_path: Path, measurements: Mapping[str, PcmMeasurements], generated_at: datetime
) -> None:
    """Rewrite ``golden_manifest.json`` from scratch using measurements of the final PCM."""
    folder = PurePosixPath(AUDIO_DIR_NAME)
    clips: list[dict[str, object]] = [
        _speech_entry(spec, folder / f"{spec.clip_id}.wav", measurements[spec.clip_id])
        for spec in SPEECH_SPECS
    ]
    clips.extend(
        _stress_entry(spec, folder / f"{spec.clip_id}.wav", measurements[spec.clip_id])
        for spec in STRESS_SPECS
    )
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "generator": "benchmarks/build_golden_dataset.py",
        "speech_synthesizer": _speech_synthesizer_label(),
        "stress_seed": STRESS_SEED,
        "audio_format": {
            "format": "WAV",
            "samplerate_hz": GOLDEN_SAMPLERATE_HZ,
            "channels": 1,
            "subtype": "PCM_16",
        },
        "clips": clips,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def build_dataset(
    audio_dir: Path,
    manifest_path: Path,
    force: bool = False,
    generated_at: datetime | None = None,
) -> BuildResult:
    """Collect all 30 clips (network only for missing speech), validate, then write all."""
    audio_dir = Path(audio_dir)
    manifest_path = Path(manifest_path)
    if audio_dir.resolve().parent != manifest_path.resolve().parent:
        raise GoldenDatasetError(
            f"{audio_dir} must be a direct sub-folder of the manifest folder "
            f"{manifest_path.parent}."
        )
    recorded_hashes = _load_source_hashes(manifest_path)

    pending_writes: dict[Path, np.ndarray] = {}
    pcm_by_clip_id: dict[str, np.ndarray] = {}
    status_by_clip_id: dict[str, ClipStatus] = {}
    speech_cores: dict[str, np.ndarray] = {}

    for spec in SPEECH_SPECS:
        target = audio_dir / f"{spec.clip_id}.wav"
        samples, status = _collect_clip(
            target,
            recorded_hashes.get(spec.clip_id),
            spec.source_hash,
            force,
            partial(_render_speech, spec),
            pending_writes,
        )
        status_by_clip_id[spec.clip_id] = status
        pcm_by_clip_id[spec.clip_id] = samples
        core_start, core_end = locate_speech(samples, GOLDEN_SAMPLERATE_HZ)
        speech_cores[spec.clip_id] = samples[core_start:core_end]

    for spec in STRESS_SPECS:
        target = audio_dir / f"{spec.clip_id}.wav"
        samples, status = _collect_clip(
            target,
            recorded_hashes.get(spec.clip_id),
            spec.source_hash,
            force,
            partial(_render_stress, spec, speech_cores),
            pending_writes,
        )
        status_by_clip_id[spec.clip_id] = status
        pcm_by_clip_id[spec.clip_id] = samples

    measurements = _validate_dataset(pcm_by_clip_id)
    audio_dir.mkdir(parents=True, exist_ok=True)
    for target, samples in pending_writes.items():
        write_wav_pcm16(target, samples)
    total_bytes = sum(
        (audio_dir / f"{clip_id}.wav").stat().st_size for clip_id in ALL_CLIP_IDS
    )
    if total_bytes >= MAX_TOTAL_BYTES:
        raise GoldenDatasetError(
            f"The 30 WAV files take {total_bytes / 1e6:.2f} MB; the dataset must stay "
            f"below {MAX_TOTAL_BYTES / 1e6:.1f} MB."
        )
    stamp = generated_at if generated_at is not None else datetime.now(UTC)
    write_golden_manifest(manifest_path, measurements, stamp)

    rows: list[BuildRow] = []
    for spec in SPEECH_SPECS:
        measured = measurements[spec.clip_id]
        low, high = _STYLE_WINDOW_SEC[spec.style]
        rows.append(
            BuildRow(
                clip_id=spec.clip_id,
                category="speech",
                source_lang=spec.source_lang,
                status=status_by_clip_id[spec.clip_id],
                duration_sec=measured.duration_sec,
                rms_dbfs=measured.rms_dbfs,
                within_window=low <= measured.duration_sec <= high,
            )
        )
    for spec in STRESS_SPECS:
        measured = measurements[spec.clip_id]
        rows.append(
            BuildRow(
                clip_id=spec.clip_id,
                category="stress",
                source_lang="none",
                status=status_by_clip_id[spec.clip_id],
                duration_sec=measured.duration_sec,
                rms_dbfs=measured.rms_dbfs,
                within_window=None,
            )
        )
    return BuildResult(
        rows=tuple(rows),
        total_bytes=total_bytes,
        audio_dir=audio_dir,
        manifest_path=manifest_path,
    )


def _format_report(result: BuildResult) -> str:
    generated = sum(1 for row in result.rows if row.status == "generated")
    reused = len(result.rows) - generated
    outside = sum(1 for row in result.rows if row.within_window is False)
    lines = [
        f"Golden Benchmark Audio Dataset -> {result.audio_dir}",
        f"{'clip':<24} {'kind':<7} {'lang':<5} {'status':<10} {'dur_s':>7} {'rms_dbfs':>9}"
        f" {'window':<9}",
    ]
    for row in result.rows:
        if row.within_window is None:
            window = "n/a"
        else:
            window = "inside" if row.within_window else "OUTSIDE"
        lines.append(
            f"{row.clip_id:<24} {row.category:<7} {row.source_lang:<5} {row.status:<10} "
            f"{row.duration_sec:>7.3f} {row.rms_dbfs:>9.2f} {window:<9}"
        )
    lines.append("")
    lines.append(
        f"Clips: {len(result.rows)} (24 speech, 6 stress) | generated: {generated}, "
        f"reused: {reused} | speech clips outside their style window: {outside}"
    )
    lines.append(
        f"WAV total: {result.total_bytes} bytes = {result.total_bytes / 1e6:.2f} MB = "
        f"{result.total_bytes / 1048576:.2f} MiB (limit: < 5.0 MB)"
    )
    lines.append(f"Manifest: {result.manifest_path}")
    return "\n".join(lines)


def _configure_streams() -> None:
    """Make stdout / stderr UTF-8 so non-ASCII text never breaks on a legacy code page."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="backslashreplace")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    parser = argparse.ArgumentParser(
        description="Build the 30-clip Golden Benchmark Audio Dataset (VI/EN/ZH + stress)."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="regenerate every clip, including the network-synthesised speech",
    )
    args = parser.parse_args(argv)
    _configure_streams()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        result = build_dataset(
            BENCH_DIR / AUDIO_DIR_NAME, BENCH_DIR / MANIFEST_FILE_NAME, force=args.force
        )
    except (SpeechSynthesisError, GoldenDatasetError) as exc:
        _logger.error("%s", exc)
        return 1
    print(_format_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
