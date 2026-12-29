"""Language-routed CPU speech synthesis for the streaming pipeline (``P3-T05``).

``ADR-004`` locks the TTS stage to **0 MB of VRAM**: three ``sherpa-onnx`` Piper
VITS voices (``sherpa-onnx==1.13.4``) cover Vietnamese, English and Chinese and
run on the CPU, while the optional ``VieNeu-TTS v3 Nano`` engine gives Vietnamese
a more natural 24 kHz voice and is only loaded when the user asks for it.

The module exposes:

* :class:`SherpaPiperBackend` -- one Piper voice with streaming callback support
  so the first audio chunk can enter playback before synthesis finishes.
* :class:`VieNeuViBackend` -- a lazy, isolated Vietnamese backend; its runtime
  lives under ``models/tts/vieneu/runtime`` and must stay on the CPU provider.
* :class:`CpuTtsRouter` -- validates the target language, clamps the adaptive
  playback speed to ``[1.0, 1.55]``, routes to the right backend under a
  per-language lock and returns a :class:`TtsSynthesisResult` whose audio can be
  handed straight to ``HeadphoneOutputEngine.enqueue(...,
  already_speed_adjusted=True)`` without a second WSOLA pass.
"""

from __future__ import annotations

import gc
import logging
import math
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol, Self

import numpy as np

from app.audio.playback import (
    MAX_SPEED_FACTOR,
    MIN_TTS_SPEED_FACTOR,
    time_scale_wsola,
)
from app.audio.ring_buffer import compute_rms_dbfs
from app.core.power import disable_process_eco_qos
from app.core.schemas import LanguageCode, TtsVoiceDto
from app.pipeline.prosody import (
    CONTINUATION_FADE_OUT_MS,
    DEFAULT_FADE_OUT_MS,
    append_prosodic_pause,
    apply_continuation_prosody,
    prepare_tts_prosody_text,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_TTS_NUM_THREADS: Final[int] = 4
DEFAULT_DEAD_AIR_THRESHOLD_DBFS: Final[float] = -42.0
DEFAULT_DEAD_AIR_EDGE_PAD_MS: Final[float] = 20.0
DEFAULT_MAX_INTERNAL_PAUSE_MS: Final[float] = 160.0
DEFAULT_TARGET_INTERNAL_PAUSE_MS: Final[float] = 70.0
_DEAD_AIR_FRAME_MS: Final[float] = 10.0
_DEAD_AIR_FADE_MS: Final[float] = 5.0
_LINEAR_WSOLA_MIN_SPEED: Final[float] = 1.01
_NATIVE_SLOW_SPEED_MAX: Final[float] = 0.99

_REPO_ROOT_DEPTH: Final[int] = 3
DEFAULT_TTS_MODELS_DIR: Final[Path] = (
    Path(__file__).resolve().parents[_REPO_ROOT_DEPTH] / "models" / "tts"
)
DEFAULT_VIENEU_RUNTIME_DIR: Final[Path] = DEFAULT_TTS_MODELS_DIR / "vieneu" / "runtime"
DEFAULT_VIENEU_VOICE: Final[str] = "Minh Quân"
DEFAULT_VIENEU_STEPS: Final[int] = 4
SUPPORTED_TTS_LANGS: Final[tuple[str, ...]] = (
    "vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru",
)
#: ``ADR-012``: startup preloads ONLY the core three Piper voices; the seven
#: world-language backends lazy-load on first demand (0.00 MB GPU VRAM).
CORE_TTS_LANGS: Final[tuple[str, ...]] = ("vi", "en", "zh")

VI_VOICE_PIPER: Final[str] = "piper"
VI_VOICE_VIENEU: Final[str] = "vieneu"
ViVoiceEngine = Literal["piper", "vieneu"]

ENGINE_SHERPA_PIPER: Final[str] = "sherpa_piper"
ENGINE_VIENEU: Final[str] = "vieneu_v3nano"
ENGINE_SHERPA_KOKORO: Final[str] = "sherpa_kokoro"
CATALOG_ENGINE_VIENEU: Final[str] = "vieneu_tts"

PIPER_VI_DIRNAME: Final[str] = "vits-piper-vi_VN-vais1000-medium"
PIPER_EN_DIRNAME: Final[str] = "vits-piper-en_US-lessac-medium"
PIPER_ZH_DIRNAME: Final[str] = "vits-piper-zh_CN-huayan-medium"
KOKORO_FP32_DIRNAME: Final[str] = "kokoro-multi-lang-v1_0"
KOKORO_INT8_DIRNAME: Final[str] = "kokoro-int8-multi-lang-v1_0"
KOKORO_EN_LEXICON: Final[str] = "lexicon-us-en.txt"
KOKORO_ZH_LEXICON: Final[str] = "lexicon-zh.txt"


@dataclass(frozen=True, slots=True)
class _VoiceSpec:
    """Static description of one selectable local CPU studio/fast voice."""

    id: str
    language: str
    display_name: str
    engine: str
    style: str
    is_default: bool
    kind: Literal["piper", "vieneu", "kokoro"]
    preset_name: str | None = None
    sid: int | None = None
    lexicon_file: str | None = None
    #: Multi-lang Kokoro ``lang=`` code (``ja``/``fr``/``es``/``it``); ``None``
    #: keeps the legacy lexicon-based English/Chinese Kokoro configuration.
    kokoro_lang: str | None = None


_VOICE_SPECS: Final[tuple[_VoiceSpec, ...]] = (
    _VoiceSpec(
        id="vi_piper_fast",
        language="vi",
        display_name="Vais1000 · Nữ chuẩn (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="vi_vieneu_minhquan",
        language="vi",
        display_name="Minh Quân · Nam Bắc tự nhiên (Studio 24kHz)",
        engine=CATALOG_ENGINE_VIENEU,
        style="studio",
        is_default=False,
        kind="vieneu",
        preset_name="Minh Quân",
    ),
    _VoiceSpec(
        id="vi_vieneu_xuantien",
        language="vi",
        display_name="Xuân Tiên · Nữ Bắc tin tức (Studio 24kHz)",
        engine=CATALOG_ENGINE_VIENEU,
        style="studio",
        is_default=False,
        kind="vieneu",
        preset_name="Xuân Tiên",
    ),
    _VoiceSpec(
        id="vi_vieneu_aihan",
        language="vi",
        display_name="Ái Hân · Nữ Nam tin tức (Studio 24kHz)",
        engine=CATALOG_ENGINE_VIENEU,
        style="studio",
        is_default=False,
        kind="vieneu",
        preset_name="Ái Hân",
    ),
    _VoiceSpec(
        id="vi_vieneu_adam",
        language="vi",
        display_name="Adam · Nam Nam tự nhiên (Studio 24kHz)",
        engine=CATALOG_ENGINE_VIENEU,
        style="studio",
        is_default=False,
        kind="vieneu",
        preset_name="Adam",
    ),
    _VoiceSpec(
        id="vi_vieneu_trucly",
        language="vi",
        display_name="Trúc Ly · Nữ Bắc tự nhiên (Studio 24kHz)",
        engine=CATALOG_ENGINE_VIENEU,
        style="studio",
        is_default=False,
        kind="vieneu",
        preset_name="Trúc Ly",
    ),
    _VoiceSpec(
        id="vi_vieneu_huuquan",
        language="vi",
        display_name="Hữu Quân · Nam Bắc tin tức (Studio 24kHz)",
        engine=CATALOG_ENGINE_VIENEU,
        style="studio",
        is_default=False,
        kind="vieneu",
        preset_name="Hữu Quân",
    ),
    _VoiceSpec(
        id="en_piper_lessac",
        language="en",
        display_name="Lessac · Nữ Mỹ rõ nét (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="en_kokoro_heart",
        language="en",
        display_name="Heart · Nữ Mỹ ấm áp (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="af_heart",
        sid=3,
        lexicon_file=KOKORO_EN_LEXICON,
    ),
    _VoiceSpec(
        id="en_kokoro_michael",
        language="en",
        display_name="Michael · Nam Mỹ trầm ấm (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="am_michael",
        sid=16,
        lexicon_file=KOKORO_EN_LEXICON,
    ),
    _VoiceSpec(
        id="zh_piper_huayan",
        language="zh",
        display_name="Huayan · Nữ chuẩn (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="zh_kokoro_xiaobei",
        language="zh",
        display_name="Xiaobei · Nữ tự nhiên (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="zf_xiaobei",
        sid=45,
        lexicon_file=KOKORO_ZH_LEXICON,
    ),
    _VoiceSpec(
        id="zh_kokoro_yunxi",
        language="zh",
        display_name="Yunxi · Nam trầm ấm (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="zm_yunxi",
        sid=50,
        lexicon_file=KOKORO_ZH_LEXICON,
    ),
    # --- ADR-012 world-language voices (lazy-loaded CPU, 0.00 MB VRAM) ---
    _VoiceSpec(
        id="ja_kokoro_alpha",
        language="ja",
        display_name="Alpha · Nữ Nhật (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=True,
        kind="kokoro",
        preset_name="jf_alpha",
        sid=37,
        kokoro_lang="ja",
    ),
    _VoiceSpec(
        id="ja_kokoro_kumo",
        language="ja",
        display_name="Kumo · Nam Nhật (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="jm_kumo",
        sid=41,
        kokoro_lang="ja",
    ),
    _VoiceSpec(
        id="ko_mimic3_kss",
        language="ko",
        display_name="KSS · Nữ Hàn (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="fr_piper_siwis",
        language="fr",
        display_name="Siwis · Nữ Pháp (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="fr_kokoro_siwis",
        language="fr",
        display_name="Siwis · Nữ Pháp (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="ff_siwis",
        sid=30,
        kokoro_lang="fr",
    ),
    _VoiceSpec(
        id="de_piper_thorsten",
        language="de",
        display_name="Thorsten · Nam Đức (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="es_piper_davefx",
        language="es",
        display_name="DaveFX · Nam Tây Ban Nha (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="es_kokoro_dora",
        language="es",
        display_name="Dora · Nữ Tây Ban Nha (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="ef_dora",
        sid=28,
        kokoro_lang="es",
    ),
    _VoiceSpec(
        id="es_kokoro_alex",
        language="es",
        display_name="Alex · Nam Tây Ban Nha (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="em_alex",
        sid=29,
        kokoro_lang="es",
    ),
    _VoiceSpec(
        id="it_piper_paola",
        language="it",
        display_name="Paola · Nữ Ý (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
    _VoiceSpec(
        id="it_kokoro_sara",
        language="it",
        display_name="Sara · Nữ Ý (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="if_sara",
        sid=35,
        kokoro_lang="it",
    ),
    _VoiceSpec(
        id="it_kokoro_nicola",
        language="it",
        display_name="Nicola · Nam Ý (Studio)",
        engine=ENGINE_SHERPA_KOKORO,
        style="studio",
        is_default=False,
        kind="kokoro",
        preset_name="im_nicola",
        sid=36,
        kokoro_lang="it",
    ),
    _VoiceSpec(
        id="ru_piper_irina",
        language="ru",
        display_name="Irina · Nữ Nga (Siêu nhanh)",
        engine=ENGINE_SHERPA_PIPER,
        style="fast",
        is_default=True,
        kind="piper",
    ),
)
_VOICE_SPECS_BY_ID: Final[dict[str, _VoiceSpec]] = {spec.id: spec for spec in _VOICE_SPECS}
_DEFAULT_VOICE_IDS: Final[dict[str, str]] = {
    "vi": "vi_piper_fast",
    "en": "en_piper_lessac",
    "zh": "zh_piper_huayan",
    "ja": "ja_kokoro_alpha",
    "ko": "ko_mimic3_kss",
    "fr": "fr_piper_siwis",
    "de": "de_piper_thorsten",
    "es": "es_piper_davefx",
    "it": "it_piper_paola",
    "ru": "ru_piper_irina",
}


def _resolve_kokoro_asset_dir(models_dir: Path) -> tuple[Path, str]:
    """Prefer the fp32 Kokoro dir, falling back to the int8 archive on disk."""
    fp32_dir = models_dir / KOKORO_FP32_DIRNAME
    if (fp32_dir / "model.onnx").is_file():
        return fp32_dir, "model.onnx"
    int8_dir = models_dir / KOKORO_INT8_DIRNAME
    if (int8_dir / "model.int8.onnx").is_file():
        return int8_dir, "model.int8.onnx"
    return fp32_dir, "model.onnx"


def _spec_is_available(spec: _VoiceSpec, models_dir: Path) -> bool:
    if spec.kind == "piper":
        voice = _PIPER_VOICES[spec.language]
        directory = models_dir / voice.dirname
        return all(
            path.exists()
            for path in (
                directory / voice.model_file,
                directory / "tokens.txt",
                directory / "espeak-ng-data",
            )
        )
    if spec.kind == "vieneu":
        runtime = models_dir / "vieneu" / "runtime"
        return (
            (runtime / "vieneu" / "__init__.py").is_file()
            and (runtime / "vieneu" / "assets" / "voices_v3_nano.json").is_file()
        )
    directory, model_file = _resolve_kokoro_asset_dir(models_dir)
    required = [
        directory / model_file,
        directory / "voices.bin",
        directory / "tokens.txt",
        directory / "espeak-ng-data",
    ]
    if spec.kokoro_lang is None:
        required.append(directory / (spec.lexicon_file or KOKORO_EN_LEXICON))
    return all(path.exists() for path in required)


def catalog_voices(models_dir: Path | None = None) -> list[TtsVoiceDto]:
    """Return the curated 13-voice local CPU catalog with live availability flags."""
    base = DEFAULT_TTS_MODELS_DIR if models_dir is None else Path(models_dir)
    return [
        TtsVoiceDto(
            id=spec.id,
            language=LanguageCode(spec.language),
            display_name=spec.display_name,
            engine=spec.engine,
            style=spec.style,
            is_default=spec.is_default,
            available=_spec_is_available(spec, base),
        )
        for spec in _VOICE_SPECS
    ]

_PREWARM_PHRASES: Final[dict[str, str]] = {
    "vi": "Xin chào.",
    "en": "Hello.",
    "zh": "你好。",
    "ja": "こんにちは。",
    "ko": "안녕하세요.",
    "fr": "Bonjour.",
    "de": "Hallo.",
    "es": "Hola.",
    "it": "Ciao.",
    "ru": "Здравствуйте.",
}


@dataclass(frozen=True, slots=True)
class _PiperVoice:
    """Static description of one Piper VITS voice shipped under ``models/tts``."""

    dirname: str
    model_file: str
    voice_name: str


_PIPER_VOICES: Final[dict[str, _PiperVoice]] = {
    "vi": _PiperVoice(
        dirname=PIPER_VI_DIRNAME,
        model_file="vi_VN-vais1000-medium.onnx",
        voice_name="vi_VN-vais1000-medium",
    ),
    "en": _PiperVoice(
        dirname=PIPER_EN_DIRNAME,
        model_file="en_US-lessac-medium.onnx",
        voice_name="en_US-lessac-medium",
    ),
    "zh": _PiperVoice(
        dirname=PIPER_ZH_DIRNAME,
        model_file="zh_CN-huayan-medium.onnx",
        voice_name="zh_CN-huayan-medium",
    ),
    "ko": _PiperVoice(
        dirname="vits-mimic3-ko_KO-kss_low",
        model_file="ko_KO-kss_low.onnx",
        voice_name="ko_KO-kss_low",
    ),
    "fr": _PiperVoice(
        dirname="vits-piper-fr_FR-siwis-medium",
        model_file="fr_FR-siwis-medium.onnx",
        voice_name="fr_FR-siwis-medium",
    ),
    "de": _PiperVoice(
        dirname="vits-piper-de_DE-thorsten-medium",
        model_file="de_DE-thorsten-medium.onnx",
        voice_name="de_DE-thorsten-medium",
    ),
    "es": _PiperVoice(
        dirname="vits-piper-es_ES-davefx-medium",
        model_file="es_ES-davefx-medium.onnx",
        voice_name="es_ES-davefx-medium",
    ),
    "it": _PiperVoice(
        dirname="vits-piper-it_IT-paola-medium",
        model_file="it_IT-paola-medium.onnx",
        voice_name="it_IT-paola-medium",
    ),
    "ru": _PiperVoice(
        dirname="vits-piper-ru_RU-irina-medium",
        model_file="ru_RU-irina-medium.onnx",
        voice_name="ru_RU-irina-medium",
    ),
}


class TtsSynthesisError(RuntimeError):
    """Raised when a voice backend cannot load a model or synthesize speech."""


@dataclass(frozen=True, slots=True)
class TtsSynthesisResult:
    """One synthesised utterance plus the telemetry the orchestrator needs."""

    samples: np.ndarray
    sample_rate_hz: int
    target_lang: str
    engine_name: str
    voice_name: str
    applied_speed: float
    already_speed_adjusted: bool
    ttfa_ms: float
    total_synth_ms: float
    audio_duration_sec: float
    rtf: float
    chunks_count: int
    rms_dbfs: float
    clipped_fraction: float


@dataclass(frozen=True, slots=True)
class TtsStats:
    """Thread-safe snapshot of router state for telemetry and ``/api/health``."""

    loaded_languages: tuple[str, ...]
    vi_voice_engine: ViVoiceEngine
    num_threads: int
    syntheses_completed: int
    syntheses_failed: int
    last_ttfa_ms: float
    last_rtf: float
    prewarmed: bool


class TtsVoiceBackend(Protocol):
    """Structural contract every CPU voice backend must satisfy."""

    engine_name: str
    voice_name: str
    sample_rate_hz: int
    is_loaded: bool

    def load(self) -> None: ...

    def unload(self) -> None: ...

    def synthesize(
        self,
        text: str,
        *,
        speed: float = 1.0,
        on_chunk: Callable[[np.ndarray, int], None] | None = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
        is_continuation_open: bool = False,
    ) -> TtsSynthesisResult: ...


def _require_target_lang(target_lang: LanguageCode | str) -> str:
    value = target_lang.value if isinstance(target_lang, LanguageCode) else str(target_lang)
    value = value.strip().lower()
    if value not in SUPPORTED_TTS_LANGS:
        raise ValueError(
            f"Unsupported TTS target language {target_lang!r}; "
            f"expected one of {list(SUPPORTED_TTS_LANGS)}"
        )
    return value


def _require_vi_voice_engine(engine: ViVoiceEngine | str) -> ViVoiceEngine:
    value = str(engine).strip().lower()
    if value not in (VI_VOICE_PIPER, VI_VOICE_VIENEU):
        raise ValueError(
            f"Unsupported vi_voice_engine {engine!r}; expected {VI_VOICE_PIPER!r} "
            f"or {VI_VOICE_VIENEU!r}"
        )
    return value  # type: ignore[return-value]  # validated Literal member


def _clamp_speed(speed: float) -> float:
    value = float(speed)
    if not math.isfinite(value):
        raise ValueError(f"TTS speed must be finite, got {speed!r}")
    return min(max(value, MIN_TTS_SPEED_FACTOR), MAX_SPEED_FACTOR)


def bound_speech_duration_speed(
    raw_speech_s: float,
    applied_speed: float,
    max_speech_duration_s: float | None,
) -> float:
    """Lift the WSOLA tempo so one clause's spoken speech fits a queue budget.

    ``ADR-008`` Attempt 2: the playback FIFO must never accumulate a ``2 s``
    burst, so the orchestrator predicts how much speech fits before the next
    sentence arrives and passes ``max_speech_duration_s``. The returned tempo is
    the original one unless the clause would overrun the budget, and it never
    exceeds the ``ADR-006`` ``1.55x`` ceiling. ``None``/non-positive budgets keep
    the previous behaviour byte-for-byte.
    """
    if max_speech_duration_s is None or max_speech_duration_s <= 0.0:
        return applied_speed
    if raw_speech_s <= 0.0:
        return applied_speed
    if raw_speech_s / applied_speed <= max_speech_duration_s:
        return applied_speed
    return min(MAX_SPEED_FACTOR, max(applied_speed, raw_speech_s / max_speech_duration_s))


def _prepare_samples(raw: np.ndarray) -> tuple[np.ndarray, float, int]:
    """Return ``(float32 mono contiguous, clipped fraction, sample count)``."""
    array = np.asarray(raw, dtype=np.float32).reshape(-1)
    if array.size == 0:
        return np.zeros(0, dtype=np.float32), 0.0, 0
    magnitude = np.abs(array)
    clipped_fraction = float(np.mean(magnitude > 1.0))
    clipped = np.clip(np.nan_to_num(array, nan=0.0, posinf=1.0, neginf=-1.0), -1.0, 1.0)
    return np.ascontiguousarray(clipped, dtype=np.float32), clipped_fraction, int(clipped.size)


def trim_tts_dead_air(
    samples: np.ndarray,
    sample_rate_hz: int,
    *,
    threshold_dbfs: float = DEFAULT_DEAD_AIR_THRESHOLD_DBFS,
    edge_pad_ms: float = DEFAULT_DEAD_AIR_EDGE_PAD_MS,
    max_internal_pause_ms: float = DEFAULT_MAX_INTERNAL_PAUSE_MS,
    target_internal_pause_ms: float = DEFAULT_TARGET_INTERNAL_PAUSE_MS,
) -> np.ndarray:
    """Trim silent edges and compress long internal pauses of one TTS clause.

    ``ADR-006``: every Piper clause used to carry ``200-400 ms`` of dead air at
    its edges plus long mid-sentence pauses, which made the listener fall behind a
    continuous speaker even before any translation happened. The function works on
    non-overlapping ``10 ms`` RMS frames:

    * leading/trailing silence below ``threshold_dbfs`` is cut, keeping exactly
      ``edge_pad_ms`` of margin so plosive onsets and trailing consonants survive;
    * internal pauses longer than ``max_internal_pause_ms`` are compressed to
      ``target_internal_pause_ms`` with a ``5 ms`` equal-gain fade at the splice;
    * an all-silent array is returned unchanged so synthesis can never yield empty
      audio (the caller keeps its "no audio" guard meaningful).
    """
    array = np.asarray(samples, dtype=np.float32)
    if array.ndim != 1:
        raise ValueError(f"samples must be a 1-D array, got {array.ndim}-D")
    if array.size and not np.all(np.isfinite(array)):
        raise ValueError("samples must contain only finite values")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if edge_pad_ms < 0.0:
        raise ValueError(f"edge_pad_ms must be >= 0, got {edge_pad_ms}")
    if max_internal_pause_ms < 0.0 or target_internal_pause_ms < 0.0:
        raise ValueError("pause durations must be >= 0")
    if target_internal_pause_ms > max_internal_pause_ms:
        raise ValueError("target_internal_pause_ms must not exceed max_internal_pause_ms")
    if array.size == 0:
        return array.copy()

    frame_samples = max(1, round(sample_rate_hz * _DEAD_AIR_FRAME_MS / 1000.0))
    frame_count = math.ceil(array.size / frame_samples)
    padded = np.zeros(frame_count * frame_samples, dtype=np.float32)
    padded[: array.size] = array
    frames = padded.reshape(frame_count, frame_samples).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    threshold = 10.0 ** (float(threshold_dbfs) / 20.0)
    speech = rms > threshold
    if not speech.any():
        return array.copy()

    first_frame = int(np.argmax(speech))
    last_frame = frame_count - 1 - int(np.argmax(speech[::-1]))
    pad = round(sample_rate_hz * edge_pad_ms / 1000.0)
    start = max(0, first_frame * frame_samples - pad)
    end = min(array.size, (last_frame + 1) * frame_samples + pad)
    max_pause = round(sample_rate_hz * max_internal_pause_ms / 1000.0)
    target_pause = round(sample_rate_hz * target_internal_pause_ms / 1000.0)
    fade = max(1, round(sample_rate_hz * _DEAD_AIR_FADE_MS / 1000.0))

    pieces: list[np.ndarray] = []
    position = start
    index = first_frame
    while index <= last_frame:
        if speech[index]:
            index += 1
            continue
        pause_start_frame = index
        while index <= last_frame and not speech[index]:
            index += 1
        pause_start = pause_start_frame * frame_samples
        pause_end = min(index * frame_samples, end)
        if pause_end - pause_start <= max_pause:
            continue
        tail = np.array(array[position:pause_start], copy=True)
        head = np.array(array[pause_start : pause_start + target_pause], copy=True)
        if tail.size >= fade:
            tail[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        if head.size >= fade:
            head[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        pieces.append(tail)
        pieces.append(head)
        position = pause_end

    pieces.append(np.array(array[position:end], copy=True))
    trimmed = np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)
    return np.ascontiguousarray(np.clip(trimmed, -1.0, 1.0), dtype=np.float32)



def _tts_result(
    *,
    samples: np.ndarray,
    clipped_fraction: float,
    sample_rate_hz: int,
    target_lang: str,
    engine_name: str,
    voice_name: str,
    applied_speed: float,
    ttfa_ms: float,
    total_synth_ms: float,
    chunks_count: int,
) -> TtsSynthesisResult:
    if sample_rate_hz <= 0:
        raise TtsSynthesisError(f"Invalid sample rate reported by {engine_name}: {sample_rate_hz}")
    duration = samples.size / float(sample_rate_hz)
    rtf = (total_synth_ms / 1000.0) / duration if duration > 0.0 else math.inf
    return TtsSynthesisResult(
        samples=samples,
        sample_rate_hz=sample_rate_hz,
        target_lang=target_lang,
        engine_name=engine_name,
        voice_name=voice_name,
        applied_speed=applied_speed,
        already_speed_adjusted=True,
        ttfa_ms=float(ttfa_ms),
        total_synth_ms=float(total_synth_ms),
        audio_duration_sec=duration,
        rtf=float(rtf),
        chunks_count=int(chunks_count),
        rms_dbfs=compute_rms_dbfs(samples),
        clipped_fraction=clipped_fraction,
    )


class SherpaPiperBackend:
    """One ``sherpa-onnx`` Piper VITS voice running on the CPU provider."""

    def __init__(
        self,
        *,
        model_dir: Path,
        model_file: str,
        language: str,
        voice_name: str,
        num_threads: int = DEFAULT_TTS_NUM_THREADS,
        sid: int = 0,
    ) -> None:
        if language not in SUPPORTED_TTS_LANGS:
            raise ValueError(f"Unsupported Piper language {language!r}")
        if num_threads < 1:
            raise ValueError(f"num_threads must be positive, got {num_threads}")
        if sid < 0:
            raise ValueError(f"sid must not be negative, got {sid}")
        self._model_dir = Path(model_dir)
        self._model_file = model_file
        self._language = language
        self._voice_name = voice_name
        self._num_threads = int(num_threads)
        self._sid = int(sid)
        self._tts: object | None = None
        self._lock = threading.Lock()

    @property
    def engine_name(self) -> str:
        return ENGINE_SHERPA_PIPER

    @property
    def voice_name(self) -> str:
        return self._voice_name

    @property
    def sample_rate_hz(self) -> int:
        with self._lock:
            if self._tts is None:
                raise TtsSynthesisError("SherpaPiperBackend is not loaded")
            return int(self._tts.sample_rate)  # type: ignore[attr-defined]

    @property
    def language(self) -> str:
        return self._language

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._tts is not None

    def load(self) -> None:
        """Validate the model files and build ``OfflineTts`` once (idempotent)."""
        with self._lock:
            if self._tts is not None:
                return
            model_path = self._model_dir / self._model_file
            tokens_path = self._model_dir / "tokens.txt"
            data_dir = self._model_dir / "espeak-ng-data"
            missing = [
                str(path)
                for path in (model_path, tokens_path, data_dir)
                if not path.exists()
            ]
            if missing:
                raise TtsSynthesisError(
                    f"Piper voice {self._voice_name} is missing model assets: {missing}"
                )
            try:
                import sherpa_onnx
            except ImportError as exc:  # pragma: no cover - dependency is pinned in requirements
                raise TtsSynthesisError(
                    "sherpa-onnx is not installed; install sherpa-onnx==1.13.4"
                ) from exc

            vits = sherpa_onnx.OfflineTtsVitsModelConfig(
                model=str(model_path),
                tokens=str(tokens_path),
                data_dir=str(data_dir),
            )
            model_config = sherpa_onnx.OfflineTtsModelConfig(
                vits=vits,
                num_threads=self._num_threads,
                provider="cpu",
            )
            config = sherpa_onnx.OfflineTtsConfig(model=model_config, max_num_sentences=1)
            if not config.validate():
                raise TtsSynthesisError(
                    f"Invalid sherpa-onnx configuration for voice {self._voice_name}"
                )
            self._tts = sherpa_onnx.OfflineTts(config)
            _LOGGER.info(
                "Loaded CPU Piper voice %s (%s, %d threads)",
                self._voice_name,
                self._language,
                self._num_threads,
            )

    def unload(self) -> None:
        """Drop the ONNX session and collect garbage (idempotent)."""
        with self._lock:
            if self._tts is None:
                return
            self._tts = None
        gc.collect()

    def synthesize(
        self,
        text: str,
        *,
        speed: float = 1.0,
        on_chunk: Callable[[np.ndarray, int], None] | None = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
        is_continuation_open: bool = False,
    ) -> TtsSynthesisResult:
        """Synthesize ``text`` and stream chunks to ``on_chunk`` as they appear."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("TTS text must not be empty")
        synth_text = prepare_tts_prosody_text(
            cleaned, self._language, is_continuation_open=is_continuation_open
        )
        applied_speed = _clamp_speed(speed)
        with self._lock:
            tts = self._tts
            if tts is None:
                raise TtsSynthesisError(
                    f"SherpaPiperBackend {self._voice_name} is not loaded; call load() first"
                )

            started = time.perf_counter()
            first_chunk_ms: float | None = None
            chunks_count = 0
            sample_rate_hz = int(tts.sample_rate)  # type: ignore[attr-defined]

            def _callback(chunk: np.ndarray, _progress: float) -> int:
                nonlocal first_chunk_ms, chunks_count
                prepared, _, count = _prepare_samples(chunk)
                if count == 0:
                    return 1
                if first_chunk_ms is None:
                    first_chunk_ms = (time.perf_counter() - started) * 1000.0
                chunks_count += 1
                if on_chunk is not None:
                    try:
                        on_chunk(prepared, sample_rate_hz)
                    except Exception:  # noqa: BLE001 - never let Python raise through the C callback
                        _LOGGER.exception(
                            "TTS on_chunk callback failed for voice %s", self._voice_name
                        )
                return 1

            native_speed = applied_speed if applied_speed < _NATIVE_SLOW_SPEED_MAX else 1.0
            try:
                generated = tts.generate(  # type: ignore[attr-defined]
                    synth_text,
                    sid=self._sid,
                    speed=native_speed,
                    callback=_callback,
                )
            except Exception as exc:
                raise TtsSynthesisError(
                    f"sherpa-onnx Piper synthesis failed for {self._voice_name}: {exc}"
                ) from exc
            sample_rate_hz = int(generated.sample_rate)

        samples, clipped_fraction, _ = _prepare_samples(np.asarray(generated.samples))
        if samples.size == 0:
            raise TtsSynthesisError(
                f"Piper voice {self._voice_name} produced no audio for {synth_text!r}"
            )
        processed = trim_tts_dead_air(samples, sample_rate_hz)
        capped_speed = bound_speech_duration_speed(
            processed.size / float(sample_rate_hz), applied_speed, max_speech_duration_s
        )
        if native_speed < _NATIVE_SLOW_SPEED_MAX:
            if capped_speed > applied_speed + 1e-6:
                processed = time_scale_wsola(
                    processed, sample_rate_hz, capped_speed / applied_speed
                )
                applied_speed = capped_speed
        else:
            applied_speed = capped_speed
            if applied_speed > _LINEAR_WSOLA_MIN_SPEED:
                processed = time_scale_wsola(processed, sample_rate_hz, applied_speed)
        processed = apply_continuation_prosody(
            processed,
            sample_rate_hz,
            self._language,
            is_continuation_open=is_continuation_open,
        )
        processed = append_prosodic_pause(
            processed,
            sample_rate_hz,
            boundary_pause_ms,
            fade_out_ms=(
                CONTINUATION_FADE_OUT_MS if is_continuation_open else DEFAULT_FADE_OUT_MS
            ),
        )
        total_ms = (time.perf_counter() - started) * 1000.0
        ttfa_ms = total_ms
        return _tts_result(
            samples=processed,
            clipped_fraction=clipped_fraction,
            sample_rate_hz=sample_rate_hz,
            target_lang=self._language,
            engine_name=self.engine_name,
            voice_name=self._voice_name,
            applied_speed=applied_speed,
            ttfa_ms=ttfa_ms,
            total_synth_ms=total_ms,
            chunks_count=max(chunks_count, 1),
        )



class SherpaKokoroBackend(SherpaPiperBackend):
    """One ``sherpa-onnx`` Kokoro studio voice running on the CPU provider."""

    def __init__(
        self,
        *,
        model_dir: Path,
        model_file: str,
        language: str,
        voice_name: str,
        lexicon_file: str = "",
        sid: int = 0,
        num_threads: int = DEFAULT_TTS_NUM_THREADS,
        kokoro_lang: str | None = None,
    ) -> None:
        if not lexicon_file.strip() and not (kokoro_lang and kokoro_lang.strip()):
            raise ValueError("Kokoro lexicon_file or kokoro_lang must be provided")
        super().__init__(
            model_dir=model_dir,
            model_file=model_file,
            language=language,
            voice_name=voice_name,
            num_threads=num_threads,
            sid=sid,
        )
        self._lexicon_file = lexicon_file
        self._kokoro_lang = (kokoro_lang or "").strip()

    @property
    def engine_name(self) -> str:
        return ENGINE_SHERPA_KOKORO

    def load(self) -> None:
        """Validate the Kokoro assets and build ``OfflineTts`` once (idempotent)."""
        with self._lock:
            if self._tts is not None:
                return
            model_path = self._model_dir / self._model_file
            voices_path = self._model_dir / "voices.bin"
            tokens_path = self._model_dir / "tokens.txt"
            lexicon_path = self._model_dir / self._lexicon_file
            data_dir = self._model_dir / "espeak-ng-data"
            required = [model_path, voices_path, tokens_path, data_dir]
            if self._lexicon_file.strip():
                required.append(lexicon_path)
            missing = [str(path) for path in required if not path.exists()]
            if missing:
                raise TtsSynthesisError(
                    f"Kokoro voice {self._voice_name} is missing model assets: {missing}"
                )
            try:
                import sherpa_onnx
            except ImportError as exc:  # pragma: no cover - dependency is pinned in requirements
                raise TtsSynthesisError(
                    "sherpa-onnx is not installed; install sherpa-onnx==1.13.4"
                ) from exc

            kokoro_kwargs: dict[str, object] = {
                "model": str(model_path),
                "voices": str(voices_path),
                "tokens": str(tokens_path),
                "lexicon": str(lexicon_path) if self._lexicon_file.strip() else "",
                "data_dir": str(data_dir),
            }
            if self._kokoro_lang:
                kokoro_kwargs["lang"] = self._kokoro_lang
            kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(**kokoro_kwargs)  # type: ignore[arg-type]
            model_config = sherpa_onnx.OfflineTtsModelConfig(
                kokoro=kokoro,
                num_threads=self._num_threads,
                provider="cpu",
            )
            config = sherpa_onnx.OfflineTtsConfig(model=model_config, max_num_sentences=1)
            if not config.validate():
                raise TtsSynthesisError(
                    f"Invalid sherpa-onnx configuration for voice {self._voice_name}"
                )
            self._tts = sherpa_onnx.OfflineTts(config)
            _LOGGER.info(
                "Loaded CPU Kokoro voice %s (%s, %d threads)",
                self._voice_name,
                self._language,
                self._num_threads,
            )


class VieNeuViBackend:
    """Lazy Vietnamese voice backed by the isolated ``VieNeu-TTS v3 Nano`` runtime."""

    def __init__(
        self,
        *,
        runtime_dir: Path,
        voice_name: str = DEFAULT_VIENEU_VOICE,
        steps: int = DEFAULT_VIENEU_STEPS,
        num_threads: int = DEFAULT_TTS_NUM_THREADS,
    ) -> None:
        if not voice_name.strip():
            raise ValueError("VieNeu voice name must not be empty")
        if steps < 1:
            raise ValueError(f"steps must be positive, got {steps}")
        if num_threads < 1:
            raise ValueError(f"num_threads must be positive, got {num_threads}")
        self._runtime_dir = Path(runtime_dir)
        self._voice_name = voice_name
        self._steps = int(steps)
        self._num_threads = int(num_threads)
        self._engine: object | None = None
        self._sample_rate_hz = 0
        self._lock = threading.Lock()

    @property
    def engine_name(self) -> str:
        return ENGINE_VIENEU

    @property
    def voice_name(self) -> str:
        return self._voice_name

    @property
    def sample_rate_hz(self) -> int:
        with self._lock:
            if self._engine is None:
                raise TtsSynthesisError("VieNeuViBackend is not loaded")
            return self._sample_rate_hz

    @property
    def steps(self) -> int:
        return self._steps

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._engine is not None

    def load(self) -> None:
        """Import the isolated runtime and build the CPU engine once (idempotent)."""
        with self._lock:
            if self._engine is not None:
                return
            if not (self._runtime_dir / "vieneu" / "__init__.py").is_file():
                raise TtsSynthesisError(
                    f"VieNeu runtime not found under {self._runtime_dir}"
                )
            self._assert_cpu_only_onnxruntime()
            runtime = str(self._runtime_dir)
            if runtime not in sys.path:
                sys.path.insert(0, runtime)
            try:
                import vieneu
            except ImportError as exc:
                raise TtsSynthesisError(
                    f"Cannot import vieneu from {self._runtime_dir}: {exc}"
                ) from exc
            try:
                engine = vieneu.Vieneu(
                    mode="v3nano",
                    threads=self._num_threads,
                    steps=self._steps,
                )
            except Exception as exc:
                raise TtsSynthesisError(f"Failed to build VieNeu v3nano engine: {exc}") from exc
            sample_rate = int(engine.sample_rate)
            if sample_rate <= 0:
                raise TtsSynthesisError(f"VieNeu reported an invalid sample rate: {sample_rate}")
            self._engine = engine
            self._sample_rate_hz = sample_rate
            _LOGGER.info(
                "Loaded VieNeu v3nano voice %s at %d Hz (%d ONNX threads)",
                self._voice_name,
                sample_rate,
                self._num_threads,
            )

    @staticmethod
    def _assert_cpu_only_onnxruntime() -> None:
        try:
            import onnxruntime
        except ImportError as exc:  # pragma: no cover - dependency is pinned in requirements
            raise TtsSynthesisError("onnxruntime is not installed") from exc
        gpu_providers = [
            provider
            for provider in onnxruntime.get_available_providers()
            if "CUDA" in provider or "TensorRT" in provider
        ]
        if gpu_providers:
            raise TtsSynthesisError(
                "VieNeu must run on the CPU, but onnxruntime exposes GPU providers: "
                f"{gpu_providers}; reinstall the CPU-only onnxruntime build"
            )

    def set_voice(self, voice_name: str) -> None:
        """Hot-switch the active VieNeu preset without reloading the ONNX engine."""
        cleaned = str(voice_name).strip()
        if not cleaned:
            raise ValueError("VieNeu voice name must not be empty")
        with self._lock:
            engine = self._engine
            if engine is not None:
                getter = getattr(engine, "get_preset_voice", None)
                if callable(getter):
                    try:
                        getter(cleaned)
                    except Exception as exc:
                        raise ValueError(
                            f"Unknown VieNeu voice preset {cleaned!r}: {exc}"
                        ) from exc
            self._voice_name = cleaned

    def unload(self) -> None:
        """Release the engine reference and collect garbage (idempotent)."""
        with self._lock:
            if self._engine is None:
                return
            self._engine = None
            self._sample_rate_hz = 0
        gc.collect()

    def synthesize(
        self,
        text: str,
        *,
        speed: float = 1.0,
        on_chunk: Callable[[np.ndarray, int], None] | None = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
        is_continuation_open: bool = False,
    ) -> TtsSynthesisResult:
        """Synthesize Vietnamese single-shot through ``VieNeu.infer``."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("TTS text must not be empty")
        synth_text = prepare_tts_prosody_text(
            cleaned, "vi", is_continuation_open=is_continuation_open
        )
        applied_speed = _clamp_speed(speed)
        with self._lock:
            engine = self._engine
            if engine is None:
                raise TtsSynthesisError("VieNeuViBackend is not loaded; call load() first")
            sample_rate_hz = self._sample_rate_hz
            started = time.perf_counter()
            try:
                raw = engine.infer(
                    synth_text,
                    voice=self._voice_name,
                    speed=applied_speed,
                    apply_watermark=False,
                )
            except Exception as exc:
                raise TtsSynthesisError(f"VieNeu synthesis failed: {exc}") from exc
            total_ms = (time.perf_counter() - started) * 1000.0

        samples, clipped_fraction, _ = _prepare_samples(np.asarray(raw))
        if samples.size == 0:
            raise TtsSynthesisError(f"VieNeu produced no audio for {synth_text!r}")
        samples = trim_tts_dead_air(samples, sample_rate_hz)
        capped_speed = bound_speech_duration_speed(
            samples.size / float(sample_rate_hz), applied_speed, max_speech_duration_s
        )
        if capped_speed > applied_speed + 1e-6:
            samples = time_scale_wsola(samples, sample_rate_hz, capped_speed / applied_speed)
            applied_speed = capped_speed
        samples = apply_continuation_prosody(
            samples, sample_rate_hz, "vi", is_continuation_open=is_continuation_open
        )
        samples = append_prosodic_pause(
            samples,
            sample_rate_hz,
            boundary_pause_ms,
            fade_out_ms=(
                CONTINUATION_FADE_OUT_MS if is_continuation_open else DEFAULT_FADE_OUT_MS
            ),
        )
        if on_chunk is not None:
            try:
                on_chunk(samples, sample_rate_hz)
            except Exception:  # noqa: BLE001 - consumer failures must not kill the router
                _LOGGER.exception("VieNeu on_chunk callback failed")
        return _tts_result(
            samples=samples,
            clipped_fraction=clipped_fraction,
            sample_rate_hz=sample_rate_hz,
            target_lang="vi",
            engine_name=self.engine_name,
            voice_name=self._voice_name,
            applied_speed=applied_speed,
            ttfa_ms=total_ms,
            total_synth_ms=total_ms,
            chunks_count=1,
        )


class CpuTtsRouter:
    """Route target languages to warmed CPU voices with adaptive-speed support."""

    def __init__(
        self,
        *,
        models_dir: Path | None = None,
        vi_voice_engine: ViVoiceEngine = VI_VOICE_PIPER,
        num_threads: int = DEFAULT_TTS_NUM_THREADS,
        backends: Mapping[str, TtsVoiceBackend] | None = None,
        vieneu_backend: TtsVoiceBackend | None = None,
        extra_backends: Mapping[str, TtsVoiceBackend] | None = None,
    ) -> None:
        if num_threads < 1:
            raise ValueError(f"num_threads must be positive, got {num_threads}")
        self._models_dir = DEFAULT_TTS_MODELS_DIR if models_dir is None else Path(models_dir)
        self._num_threads = int(num_threads)
        self._vi_voice_engine = _require_vi_voice_engine(vi_voice_engine)
        if backends is None:
            self._backends: dict[str, TtsVoiceBackend] = {
                lang: self._build_piper_backend(lang)
                for lang in SUPPORTED_TTS_LANGS
                if lang in _PIPER_VOICES
            }
        else:
            missing = sorted(set(CORE_TTS_LANGS) - set(backends))
            if missing:
                raise ValueError(f"Missing TTS backends for languages: {missing}")
            self._backends = {lang: backends[lang] for lang in backends}
        self._vieneu: TtsVoiceBackend = (
            vieneu_backend
            if vieneu_backend is not None
            else VieNeuViBackend(
                runtime_dir=self._models_dir / "vieneu" / "runtime",
                num_threads=self._num_threads,
            )
        )
        self._studio_backends: dict[str, TtsVoiceBackend] = dict(extra_backends or {})
        self._selected_voices: dict[str, str] = {}
        self._lock = threading.Lock()
        self._language_locks: dict[str, threading.Lock] = {
            lang: threading.Lock() for lang in SUPPORTED_TTS_LANGS
        }
        self._loaded: set[str] = set()
        self._completed = 0
        self._failed = 0
        self._last_ttfa_ms = 0.0
        self._last_rtf = 0.0
        self._prewarmed = False

    # ------------------------------------------------------------- properties

    @property
    def vi_voice_engine(self) -> ViVoiceEngine:
        with self._lock:
            return self._vi_voice_engine

    @property
    def num_threads(self) -> int:
        return self._num_threads

    @property
    def models_dir(self) -> Path:
        return self._models_dir

    def _build_piper_backend(self, language: str) -> SherpaPiperBackend:
        voice = _PIPER_VOICES[language]
        return SherpaPiperBackend(
            model_dir=self._models_dir / voice.dirname,
            model_file=voice.model_file,
            language=language,
            voice_name=voice.voice_name,
            num_threads=self._num_threads,
        )

    def _default_voice_id_locked(self, language: str) -> str:
        if language == "vi" and self._vi_voice_engine == VI_VOICE_VIENEU:
            return "vi_vieneu_minhquan"
        return _DEFAULT_VOICE_IDS[language]

    def _active_spec_locked(self, language: str) -> _VoiceSpec:
        selected = self._selected_voices.get(language)
        if selected is not None:
            spec = _VOICE_SPECS_BY_ID.get(selected)
            if spec is not None and spec.language == language:
                return spec
        return _VOICE_SPECS_BY_ID[self._default_voice_id_locked(language)]

    def _build_kokoro_backend(self, spec: _VoiceSpec) -> TtsVoiceBackend:
        directory, model_file = _resolve_kokoro_asset_dir(self._models_dir)
        if spec.kokoro_lang:
            lexicon_file = spec.lexicon_file or ""
        else:
            lexicon_file = spec.lexicon_file or KOKORO_EN_LEXICON
        return SherpaKokoroBackend(
            model_dir=directory,
            model_file=model_file,
            language=spec.language,
            voice_name=spec.preset_name or spec.display_name,
            lexicon_file=lexicon_file,
            sid=spec.sid or 0,
            num_threads=self._num_threads,
            kokoro_lang=spec.kokoro_lang,
        )

    def _backend_for_spec_locked(self, spec: _VoiceSpec) -> TtsVoiceBackend:
        if spec.kind == "piper":
            backend = self._backends.get(spec.language)
            if backend is None:
                backend = self._build_piper_backend(spec.language)
                self._backends[spec.language] = backend
            return backend
        if spec.kind == "vieneu":
            return self._vieneu
        backend = self._studio_backends.get(spec.id)
        if backend is None:
            backend = self._build_kokoro_backend(spec)
            self._studio_backends[spec.id] = backend
        return backend

    def _select_backend_locked(self, language: str) -> TtsVoiceBackend:
        return self._backend_for_spec_locked(self._active_spec_locked(language))

    def active_voice_id(self, target_lang: LanguageCode | str) -> str:
        """Return the selected voice ID (or the Ultra-Fast Piper default) for a language."""
        language = _require_target_lang(target_lang)
        with self._lock:
            return self._active_spec_locked(language).id

    def list_voices(self) -> list[TtsVoiceDto]:
        """Return the curated 13-voice local CPU catalog with live availability."""
        return catalog_voices(self._models_dir)

    def set_voice(
        self,
        voice_id: str | None,
        target_lang: LanguageCode | str | None = None,
    ) -> None:
        """Select a studio/fast voice; ``None`` resets to the Piper Ultra-Fast default.

        Unknown non-null IDs raise :class:`ValueError` (mapped to ``422`` in
        REST). Switching among the six VieNeu studio presets reuses the single
        lazily loaded engine and only changes ``voice=`` per synthesis.
        """
        language: str | None = None
        if target_lang is not None:
            language = _require_target_lang(target_lang)
        if voice_id is None:
            with self._lock:
                if language is None:
                    self._selected_voices.clear()
                    self._vi_voice_engine = VI_VOICE_PIPER
                else:
                    self._selected_voices.pop(language, None)
                    if language == "vi":
                        self._vi_voice_engine = VI_VOICE_PIPER
            return
        cleaned = str(voice_id).strip()
        spec = _VOICE_SPECS_BY_ID.get(cleaned)
        if spec is None:
            raise ValueError(f"Unknown TTS voice id {voice_id!r}")
        if language is not None and spec.language != language:
            raise ValueError(
                f"TTS voice {cleaned!r} does not match target language {language!r}"
            )
        with self._lock:
            self._selected_voices[spec.language] = spec.id
            if spec.language == "vi":
                self._vi_voice_engine = (
                    VI_VOICE_VIENEU if spec.kind == "vieneu" else VI_VOICE_PIPER
                )

    # ----------------------------------------------------------- lifecycle

    def load(self, languages: Sequence[str] = CORE_TTS_LANGS) -> None:
        """Load the requested Piper voices; default startup preloads core VI/EN/ZH only."""
        requested = tuple(dict.fromkeys(str(lang).strip().lower() for lang in languages))
        invalid = [lang for lang in requested if lang not in SUPPORTED_TTS_LANGS]
        if not requested:
            raise ValueError("At least one TTS language must be requested")
        if invalid:
            raise ValueError(
                f"Unsupported TTS languages {invalid}; expected subset of "
                f"{list(SUPPORTED_TTS_LANGS)}"
            )
        # ``ADR-009``/``ADR-010``: on a 30 W battery the Windows scheduler moves
        # normal-priority ONNX pools to E-cores, which measured ~500 ms instead of
        # ~75 ms per Piper clause. Opting out of EcoQoS keeps the CPU TTS threads
        # on P-cores, so the charger-free real-time SLA survives on battery.
        if not disable_process_eco_qos():
            _LOGGER.debug("EcoQoS opt-out not applied; CPU TTS runs with default scheduling")
        with self._lock:
            for language in requested:
                backend = self._select_backend_locked(language)
                if not backend.is_loaded:
                    backend.load()
                self._loaded.add(language)
            if (
                "vi" in requested
                and self._vi_voice_engine == VI_VOICE_VIENEU
                and not self._vieneu.is_loaded
            ):
                self._vieneu.load()

    def unload(self) -> None:
        """Unload every backend (idempotent) and reset readiness flags."""
        with self._lock:
            backends = (
                list(self._backends.values())
                + [self._vieneu]
                + list(self._studio_backends.values())
            )
            self._loaded.clear()
            self._prewarmed = False
        seen: set[int] = set()
        for backend in backends:
            if id(backend) in seen:
                continue
            seen.add(id(backend))
            backend.unload()
        gc.collect()

    def prewarm(self) -> None:
        """Synthesize one tiny phrase per loaded voice to remove ONNX cold start."""
        with self._lock:
            languages = tuple(sorted(self._loaded))
            voices: list[tuple[str, TtsVoiceBackend, str, _VoiceSpec]] = []
            seen_ids: set[str] = set()
            for language in languages:
                spec = self._active_spec_locked(language)
                if spec.id in seen_ids:
                    continue
                seen_ids.add(spec.id)
                voices.append(
                    (
                        f"{language}:{spec.id}",
                        self._backend_for_spec_locked(spec),
                        language,
                        spec,
                    )
                )
        for label, backend, language, spec in voices:
            try:
                setter = (
                    getattr(backend, "set_voice", None)
                    if spec.kind == "vieneu"
                    else None
                )
                if callable(setter) and spec.preset_name:
                    setter(spec.preset_name)
                backend.synthesize(_PREWARM_PHRASES[language], speed=1.0)
            except (TtsSynthesisError, ValueError) as exc:
                raise TtsSynthesisError(
                    f"TTS prewarm failed for {label}/{backend.engine_name}: {exc}"
                ) from exc
        with self._lock:
            self._prewarmed = True

    def set_vi_voice_engine(self, engine: ViVoiceEngine) -> None:
        """Hot-swap the Vietnamese voice; lazy-load VieNeu when already running."""
        value = _require_vi_voice_engine(engine)
        with self._lock:
            self._vi_voice_engine = value
            if (
                value == VI_VOICE_VIENEU
                and "vi" in self._loaded
                and not self._vieneu.is_loaded
            ):
                self._vieneu.load()

    # ------------------------------------------------------------ synthesis

    def synthesize(
        self,
        text: str,
        target_lang: LanguageCode | str,
        *,
        speed: float = 1.0,
        on_chunk: Callable[[np.ndarray, int], None] | None = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
        is_continuation_open: bool = False,
    ) -> TtsSynthesisResult:
        """Synthesize ``text`` in ``target_lang`` at a clamped adaptive speed."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("TTS text must not be empty")
        language = _require_target_lang(target_lang)
        applied_speed = _clamp_speed(speed)

        kwargs: dict[str, object] = {"speed": applied_speed, "on_chunk": on_chunk}
        if boundary_pause_ms > 0.0:
            kwargs["boundary_pause_ms"] = boundary_pause_ms
        if max_speech_duration_s is not None:
            kwargs["max_speech_duration_s"] = max_speech_duration_s
        if is_continuation_open:
            kwargs["is_continuation_open"] = True
        try:
            with self._language_locks[language]:
                with self._lock:
                    spec = self._active_spec_locked(language)
                    backend = self._backend_for_spec_locked(spec)
                    preset_name = spec.preset_name
                # ``ADR-012`` lazy load: a world-language backend is built and
                # loaded on first demand under its per-language lock (never at
                # startup), so ``load()`` stays core-only and GPU VRAM stays 0.
                if not backend.is_loaded:
                    backend.load()
                with self._lock:
                    self._loaded.add(language)
                voice_setter = (
                    getattr(backend, "set_voice", None)
                    if spec.kind == "vieneu"
                    else None
                )
                if callable(voice_setter) and preset_name:
                    voice_setter(preset_name)
                result = backend.synthesize(cleaned, **kwargs)  # type: ignore[arg-type]
        except Exception as exc:
            with self._lock:
                self._failed += 1
            if isinstance(exc, (TtsSynthesisError, ValueError)):
                raise
            raise TtsSynthesisError(
                f"TTS synthesis failed in {backend.engine_name} for {language}: {exc}"
            ) from exc

        with self._lock:
            self._completed += 1
            self._last_ttfa_ms = result.ttfa_ms
            self._last_rtf = result.rtf
        return result

    # -------------------------------------------------------------- telemetry

    def loaded_model_labels(self) -> tuple[str | None, str | None]:
        """Return ``(ttsVi, ttsEnZh)`` labels for ``LoadedModelsDto``."""
        with self._lock:
            loaded = set(self._loaded)
            vieneu_loaded = self._vieneu.is_loaded
            piper_vi = self._backends["vi"].voice_name
            piper_en = self._backends["en"].voice_name
            piper_zh = self._backends["zh"].voice_name
            specs = {
                language: self._active_spec_locked(language)
                for language in SUPPORTED_TTS_LANGS
            }

        if "vi" not in loaded:
            tts_vi: str | None = None
        elif specs["vi"].kind == "vieneu" and vieneu_loaded:
            preset = specs["vi"].preset_name or DEFAULT_VIENEU_VOICE
            tts_vi = f"{ENGINE_VIENEU}:{preset}"
        else:
            tts_vi = f"{ENGINE_SHERPA_PIPER}:{piper_vi}"

        en_zh_parts: list[str] = []
        for language, piper_name in (("en", piper_en), ("zh", piper_zh)):
            if language not in loaded:
                continue
            if specs[language].kind == "kokoro":
                preset = specs[language].preset_name or specs[language].display_name
                en_zh_parts.append(f"{ENGINE_SHERPA_KOKORO}:{preset}")
            else:
                en_zh_parts.append(piper_name)
        tts_en_zh = (
            f"{ENGINE_SHERPA_PIPER}:" + "+".join(en_zh_parts) if en_zh_parts else None
        )
        return tts_vi, tts_en_zh

    def stats(self) -> TtsStats:
        with self._lock:
            return TtsStats(
                loaded_languages=tuple(sorted(self._loaded)),
                vi_voice_engine=self._vi_voice_engine,
                num_threads=self._num_threads,
                syntheses_completed=self._completed,
                syntheses_failed=self._failed,
                last_ttfa_ms=self._last_ttfa_ms,
                last_rtf=self._last_rtf,
                prewarmed=self._prewarmed,
            )

    # ------------------------------------------------------------- context

    def __enter__(self) -> Self:
        self.load()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.unload()


__all__ = [
    "CATALOG_ENGINE_VIENEU",
    "CORE_TTS_LANGS",
    "DEFAULT_TTS_MODELS_DIR",
    "DEFAULT_TTS_NUM_THREADS",
    "DEFAULT_VIENEU_RUNTIME_DIR",
    "DEFAULT_VIENEU_STEPS",
    "DEFAULT_VIENEU_VOICE",
    "ENGINE_SHERPA_KOKORO",
    "ENGINE_SHERPA_PIPER",
    "ENGINE_VIENEU",
    "SUPPORTED_TTS_LANGS",
    "CpuTtsRouter",
    "SherpaKokoroBackend",
    "SherpaPiperBackend",
    "TtsStats",
    "TtsSynthesisError",
    "TtsSynthesisResult",
    "TtsVoiceBackend",
    "ViVoiceEngine",
    "VieNeuViBackend",
    "bound_speech_duration_speed",
    "catalog_voices",
    "trim_tts_dead_air",
]
