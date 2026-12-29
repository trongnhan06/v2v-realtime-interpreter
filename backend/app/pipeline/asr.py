"""GPU streaming ASR worker, 4-layer hallucination shield and live glossary bias.

This module is the second stage of the streaming pipeline: it takes the
``VadSpeechSegment`` snapshots produced by :mod:`app.pipeline.vad`, decodes them
with the locked ``faster-whisper large-v3-turbo`` ``int8`` engine from
``ADR-004`` and hands downstream stages text that is safe to translate.

Three problems are solved here and nowhere else:

* :class:`FasterWhisperBackend` + :class:`StreamingAsrWorker` own the GPU: one
  serialized worker, the seven frozen decode flags, the CUDA DLL registration
  required on Windows, and a clean ``unload()`` that releases VRAM.
* :class:`HallucinationShield` rejects phantom text in four independent layers:
  an audio pre-gate that never touches the GPU, confidence/compression filters
  on the decoded segments, repetition/degeneracy guards for VI/EN/ZH, and a
  phantom blacklist with an energy/confidence cross-check that only drops short
  phrases when the audio really is unreliably quiet.
* :class:`LocalAgreementTracker` stabilizes live subtitles with a monotonic
  LocalAgreement-2 prefix, and :class:`GlossaryBiasFormatter` converts the live
  glossary into Whisper ``initial_prompt`` + ``hotwords`` without reloading the
  model.
"""

from __future__ import annotations

import gc
import inspect
import logging
import math
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

import numpy as np

from app.core.schemas import GlossaryEntryDto, LanguageCode
from app.pipeline.prosody import detect_rising_intonation
from app.pipeline.vad import VadSpeechSegment

DEFAULT_ASR_MODEL_SUBPATH: Final[Path] = Path("asr") / "faster-whisper-large-v3-turbo"
#: ``ADR-007`` battery tier: 3.3x smaller encoder (~350 MB VRAM, ~140-220 ms on a 30 W GPU).
BATTERY_ASR_MODEL_SUBPATH: Final[Path] = Path("asr") / "faster-whisper-small"
_REPO_ROOT_DEPTH: Final[int] = 3
DEFAULT_ASR_MODEL_DIR: Final[Path] = (
    Path(__file__).resolve().parents[_REPO_ROOT_DEPTH] / "models" / DEFAULT_ASR_MODEL_SUBPATH
)
LOCKED_COMPUTE_TYPE: Final[str] = "int8"
#: ``ADR-007`` tight decode bound: one clause never needs more than 96 new tokens.
MAX_NEW_TOKENS: Final[int] = 96
#: ``ADR-012`` dynamic token bounds: short clips decode fewer tokens, long clips cap at 96.
MIN_NEW_TOKENS: Final[int] = 24
_NEW_TOKENS_PER_SECOND: Final[int] = 16


def compute_asr_max_new_tokens(num_samples: int, sample_rate_hz: int = 16000) -> int:
    """Scale Whisper's decode budget to the audio duration (``ADR-012`` Pillar 1).

    ``ceil(duration_s * 16)`` clamped to ``[24, 96]``: a 1 s partial decodes at
    most 24 tokens while a 6 s+ final still gets the full ``ADR-007`` ceiling.
    """
    if num_samples < 0:
        raise ValueError(f"num_samples must not be negative, got {num_samples!r}")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz!r}")
    duration_s = num_samples / sample_rate_hz
    estimate = math.ceil(duration_s * _NEW_TOKENS_PER_SECOND)
    return min(MAX_NEW_TOKENS, max(MIN_NEW_TOKENS, estimate))
MAX_GLOSSARY_PROMPT_CHARS: Final[int] = 220
_GLOSSARY_PROMPT_PREFIX: Final[str] = "Meeting terms: "
_GLOSSARY_PROMPT_SUFFIX: Final[str] = "."

_MIN_SEGMENT_DURATION_MS: Final[float] = 120.0
_MIN_SEGMENT_RMS_DBFS: Final[float] = -48.0
_MIN_SPEECH_EVIDENCE_PROB: Final[float] = 0.35
_MAX_COMPRESSION_RATIO: Final[float] = 2.40
_MIN_AVG_LOGPROB: Final[float] = -1.00
_NO_SPEECH_PROB_LIMIT: Final[float] = 0.60
_NO_SPEECH_LOGPROB_LIMIT: Final[float] = -0.50

_WORD_REPEAT_NGRAM_MAX: Final[int] = 3
_WORD_REPEAT_MIN_COUNT: Final[int] = 4
_CJK_REPEAT_CHARS: Final[int] = 5
_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
)

_SOFT_PHANTOM_RMS_DBFS: Final[float] = -32.0
_SOFT_PHANTOM_LOGPROB: Final[float] = -0.45
_SOFT_PHANTOM_DURATION_MS: Final[float] = 1400.0
_SOFT_PHANTOM_NO_SPEECH_PROB: Final[float] = 0.20

_HARD_PHANTOM_PHRASES: Final[tuple[str, ...]] = (
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
    "subscribe to my channel",
    "subtitles by",
    "amara.org",
    "cảm ơn các bạn đã theo dõi",
    "hãy đăng ký kênh",
    "đăng ký kênh để không bỏ lỡ",
    # Vietnamese YouTube phantoms observed on continuous speech (ADR-012)
    "hãy subscribe cho kênh",
    "subscribe cho kênh",
    "ghien mi go",
    "ghiền mì gõ",
    "đừng quên đăng ký",
    "cảm ơn các bạn đã xem video",
    "谢谢观看",
    "感谢观看",
    "请订阅",
    "字幕由",
    "mbc 뉴스",
    # World-language Whisper outro phantoms (ja/ko/fr/de/es/it/ru)
    "ご視聴ありがとうございました",
    "チャンネル登録",
    "시청해주셔서 감사합니다",
    "구독과 좋아요",
    "merci d'avoir regardé",
    "abonnez-vous",
    "vielen dank fürs zuschauen",
    "abonniert meinen kanal",
    "gracias por ver",
    "suscríbete al canal",
    "grazie per la visione",
    "iscriviti al canale",
    "спасибо за просмотр",
    "подписывайтесь на канал",
)
_SOFT_PHANTOM_PHRASES: Final[tuple[str, ...]] = (
    "thank you",
    "thanks",
    "you",
    "bye",
    "cảm ơn",
    "谢谢",
)

#: Sound/action descriptors Whisper wraps in ``()``/``*...*`` on non-speech audio.
_NON_SPEECH_DESCRIPTOR_WORDS: Final[frozenset[str]] = frozenset(
    {
        "silence",
        "silent",
        "music",
        "musical",
        "applause",
        "applauses",
        "laughter",
        "laugh",
        "laughs",
        "laughing",
        "sighs",
        "sigh",
        "coughs",
        "cough",
        "chuckles",
        "chuckle",
        "clears",
        "throat",
        "inaudible",
        "unintelligible",
        "noise",
        "background",
        "static",
        "speaking",
        "foreign",
        "language",
        "upbeat",
        "soft",
        "loud",
        "distant",
        "indistinct",
        "muffled",
        "hvac",
        "hum",
        "street",
        "crowd",
        "cheering",
        "footsteps",
        "breathing",
        "pause",
        "crosstalk",
        "im",
        "lặng",
        "âm",
        "nhạc",
        "tiếng",
        "vỗ",
        "tay",
        "静音",
        "无声",
        "音乐",
        "掌声",
        "笑声",
        "背景",
        "背景音",
        "噪音",
    }
)
#: Standalone hallucinations that are only ever a description of non-speech audio.
_NON_SPEECH_EXACT_COMPACT: Final[frozenset[str]] = frozenset(
    {
        "silence",
        "silent",
        "blankaudio",
        "nospeech",
        "inaudible",
        "unintelligible",
        "music",
        "musicplaying",
        "applause",
        "laughter",
        "laughing",
        "cheering",
        "sigh",
        "sighs",
        "cough",
        "coughs",
        "breathing",
        "static",
        "noise",
        "backgroundnoise",
        "foreign",
        "imlang",
        "imlặng",
        "nhac",
        "nhạc",
        "tiengnhac",
        "tiếngnhạc",
        "votay",
        "vỗtay",
        "tiengvotay",
        "tiếngvỗtay",
        "静音",
        "无声",
        "音乐",
        "掌声",
        "笑声",
    }
)
_TAG_ANNOTATION_RE: Final[re.Pattern[str]] = re.compile(r"\[[^\]]*\]")
_PAREN_ANNOTATION_RE: Final[re.Pattern[str]] = re.compile(r"[\(\（]([^\)\）]*)[\)\）]")
_STAR_ANNOTATION_RE: Final[re.Pattern[str]] = re.compile(r"\*([^*]*)\*")
_MUSIC_NOTE_RE: Final[re.Pattern[str]] = re.compile(r"♪[^♪]*♪")
_LETTER_RUN_RE: Final[re.Pattern[str]] = re.compile(r"[^\W\d_]+")
_TAIL_WORD_COUNT: Final[int] = 10
_TAIL_CJK_CHARS: Final[int] = 48
_RECENT_PROMPT_PREFIX: Final[str] = "Recent: "
_RECENT_PROMPT_SUFFIX: Final[str] = "."

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


def _is_non_speech_descriptor(content: str) -> bool:
    """Whether a parenthesised/asterisked fragment only describes non-speech audio."""
    words = _LETTER_RUN_RE.findall(content.casefold())
    if not words:
        return False
    return all(word in _NON_SPEECH_DESCRIPTOR_WORDS for word in words)


def strip_non_speech_annotations(text: str) -> str:
    """Remove Whisper's stage-direction annotations (``[Music]``, ``(silence)``, ``♪``)."""
    cleaned = _TAG_ANNOTATION_RE.sub(" ", text)
    cleaned = _PAREN_ANNOTATION_RE.sub(
        lambda match: " " if _is_non_speech_descriptor(match.group(1)) else match.group(0),
        cleaned,
    )
    cleaned = _STAR_ANNOTATION_RE.sub(
        lambda match: " " if _is_non_speech_descriptor(match.group(1)) else match.group(0),
        cleaned,
    )
    cleaned = _MUSIC_NOTE_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("♪", " ").replace("♫", " ")
    return _normalize_whitespace(cleaned)


def _tail_words_context(text: str | None) -> str | None:
    """Keep the last 10 words (or last 48 CJK characters) of a clean final sentence."""
    normalized = _normalize_whitespace(text or "")
    if not normalized:
        return None
    if any(_is_cjk_char(char) for char in normalized):
        tail = normalized[-_TAIL_CJK_CHARS:].strip()
    else:
        tail = " ".join(normalized.split()[-_TAIL_WORD_COUNT:])
    return tail or None



def _normalize_whitespace(text: str) -> str:
    """Collapse every whitespace run to one space and trim the ends."""
    return " ".join(text.split())


def _compact_for_match(text: str) -> str:
    """Case-fold ``text`` and drop everything that is not a word character."""
    return re.sub(r"[^\w]", "", _normalize_whitespace(text).casefold())


_HARD_PHANTOM_COMPACT: Final[tuple[str, ...]] = tuple(
    _compact_for_match(phrase) for phrase in _HARD_PHANTOM_PHRASES
)
_SOFT_PHANTOM_COMPACT: Final[frozenset[str]] = frozenset(
    _compact_for_match(phrase) for phrase in _SOFT_PHANTOM_PHRASES
)


def _is_cjk_char(char: str) -> bool:
    codepoint = ord(char)
    return any(start <= codepoint <= end for start, end in _CJK_RANGES)


def _has_repeated_ngram(tokens: Sequence[str], *, max_n: int, min_repeats: int) -> bool:
    """Return ``True`` when an ``n``-gram (``1..max_n``) repeats consecutively."""
    size = len(tokens)
    for size_n in range(1, max_n + 1):
        run = 1
        for index in range(size_n, size - size_n + 1):
            if list(tokens[index : index + size_n]) == list(tokens[index - size_n : index]):
                run += 1
                if run >= min_repeats:
                    return True
            else:
                run = 1
    return False


def _cjk_run_is_degenerate(run: Sequence[str]) -> bool:
    """Return ``True`` for a degenerate CJK run (``啊啊啊啊啊`` / ``谢谢谢谢谢谢``)."""
    size = len(run)
    for size_n in (1, 2):
        repeat = 1
        for index in range(size_n, size - size_n + 1):
            if list(run[index : index + size_n]) == list(run[index - size_n : index]):
                repeat += 1
                if repeat * size_n >= _CJK_REPEAT_CHARS:
                    return True
            else:
                repeat = 1
    return False


def _has_degenerate_cjk(text: str) -> bool:
    run: list[str] = []
    for char in text:
        if _is_cjk_char(char):
            run.append(char)
            continue
        if _cjk_run_is_degenerate(run):
            return True
        run = []
    return _cjk_run_is_degenerate(run)


def _weighted_mean_logprob(segments: Sequence[RawAsrSegment]) -> float:
    total_weight = 0
    weighted = 0.0
    for segment in segments:
        weight = max(len(segment.text.strip()), 1)
        total_weight += weight
        weighted += segment.avg_logprob * weight
    return weighted / total_weight if total_weight else 0.0


def _reject(layer: int, reason: str) -> ShieldVerdict:
    return ShieldVerdict(accepted=False, cleaned_text="", rejected_layer=layer, reason=reason)


def _select_glossary_terms(
    entries: Sequence[GlossaryEntryDto], source_lang: LanguageCode
) -> tuple[str, ...]:
    selected: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        term = entry.source_term.strip()
        if not term:
            continue
        if source_lang is not LanguageCode.AUTO and entry.source_lang != source_lang:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        selected.append(term)
    return tuple(selected)


@dataclass(frozen=True, slots=True)
class RawAsrSegment:
    """One segment exactly as decoded by the engine, before any shield layer."""

    text: str
    avg_logprob: float
    no_speech_prob: float
    compression_ratio: float


@dataclass(frozen=True, slots=True)
class RawAsrResult:
    """Raw decode of one audio buffer: the engine's segments plus language detection."""

    segments: tuple[RawAsrSegment, ...]
    language: str
    language_probability: float


@dataclass(frozen=True, slots=True)
class ShieldVerdict:
    """Decision of one hallucination-shield layer."""

    accepted: bool
    cleaned_text: str
    rejected_layer: int | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AsrTranscriptEvent:
    """Clean transcript snapshot (partial or final) emitted to the MT stage.

    ``commit_reason`` and ``rising_intonation`` were added in ``ADR-008`` with
    safe defaults so every existing caller keeps working; the orchestrator's
    :class:`~app.pipeline.prosody.SemanticFragmentCoalescer` uses them to decide
    whether a cut fragment must be held for its interrogative continuation.
    """

    segment_id: int
    text: str
    stable_text: str
    unstable_text: str
    language: str
    language_probability: float
    is_final: bool
    commit_timestamp_s: float
    asr_latency_ms: float
    mean_logprob: float
    max_no_speech_prob: float
    commit_reason: str = "silence"
    rising_intonation: bool = False
    utterance_suffix: str = ""
    # ``ADR-012`` v1.5 optional multi-speaker attribution (defaults keep legacy
    # speaker-less callers untouched).
    speaker_id: str | None = None
    speaker_label: str | None = None
    is_overlapping_speech: bool = False


@dataclass(frozen=True, slots=True)
class AsrStats:
    """Point-in-time snapshot of the ASR worker."""

    loaded: bool
    device: str
    compute_type: str
    source_language: LanguageCode
    glossary_terms_count: int
    segments_received: int
    partials_emitted: int
    finals_emitted: int
    rejected_layer1: int
    rejected_layer2: int
    rejected_layer3: int
    rejected_layer4: int
    last_latency_ms: float


class AsrEngineBackend(Protocol):
    """Engine boundary: one loaded whisper-like model behind a thin protocol."""

    @property
    def is_loaded(self) -> bool:
        """Whether the model is resident in memory."""
        ...

    def load(self) -> None:
        """Load the model (idempotent)."""
        ...

    def unload(self) -> None:
        """Release the model (idempotent)."""
        ...

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        language: str | None,
        initial_prompt: str | None,
        hotwords: str | None,
    ) -> RawAsrResult:
        """Decode one mono ``float32`` buffer."""
        ...


class HallucinationShield:
    """Four independent layers that keep Whisper phantoms out of the pipeline."""

    def check_audio_pre_gate(self, segment: VadSpeechSegment) -> ShieldVerdict:
        """Layer 1: reject empty, too short, too quiet or unsupported audio before the GPU."""
        if segment.audio.size == 0:
            return _reject(1, "empty_audio")
        if segment.duration_ms < _MIN_SEGMENT_DURATION_MS:
            return _reject(1, "segment_too_short")
        if segment.rms_dbfs < _MIN_SEGMENT_RMS_DBFS:
            return _reject(1, "segment_too_quiet")
        if segment.speech_frames == 0 and segment.max_speech_prob < _MIN_SPEECH_EVIDENCE_PROB:
            return _reject(1, "no_speech_evidence")
        return ShieldVerdict(accepted=True, cleaned_text="")

    def evaluate_confidence(self, result: RawAsrResult) -> ShieldVerdict:
        """Layer 2: drop low-logprob, noisy or looping segments and join the survivors."""
        kept: list[str] = []
        for segment in result.segments:
            text = _normalize_whitespace(segment.text)
            if not text:
                continue
            if segment.compression_ratio > _MAX_COMPRESSION_RATIO:
                continue
            if segment.avg_logprob < _MIN_AVG_LOGPROB:
                continue
            if (
                segment.no_speech_prob >= _NO_SPEECH_PROB_LIMIT
                and segment.avg_logprob < _NO_SPEECH_LOGPROB_LIMIT
            ):
                continue
            kept.append(text)
        if not kept:
            return _reject(2, "low_confidence_or_no_speech")
        return ShieldVerdict(accepted=True, cleaned_text=" ".join(kept))

    def check_repetition(self, text: str) -> ShieldVerdict:
        """Layer 3: reject degenerate word/CJK repetition loops in VI, EN and ZH."""
        cleaned = _normalize_whitespace(text)
        tokens = cleaned.casefold().split()
        if _has_repeated_ngram(
            tokens, max_n=_WORD_REPEAT_NGRAM_MAX, min_repeats=_WORD_REPEAT_MIN_COUNT
        ):
            return _reject(3, "repetition_loop")
        if _has_degenerate_cjk(cleaned):
            return _reject(3, "repetition_loop")
        return ShieldVerdict(accepted=True, cleaned_text=cleaned)

    def check_phantom(
        self,
        text: str,
        segment: VadSpeechSegment,
        *,
        mean_logprob: float,
        max_no_speech_prob: float,
    ) -> ShieldVerdict:
        """Layer 4: strip stage directions, then blacklist phantoms and short unsure phrases."""
        cleaned = strip_non_speech_annotations(_normalize_whitespace(text))
        if not cleaned or not any(char.isalnum() for char in cleaned):
            return _reject(4, "non_speech_annotation")
        compact = _compact_for_match(cleaned)
        if compact in _NON_SPEECH_EXACT_COMPACT:
            return _reject(4, "non_speech_hallucination")
        if any(phrase and phrase in compact for phrase in _HARD_PHANTOM_COMPACT):
            return _reject(4, "hard_phantom_phrase")
        if compact in _SOFT_PHANTOM_COMPACT:
            low_energy = segment.rms_dbfs < _SOFT_PHANTOM_RMS_DBFS
            low_confidence = mean_logprob < _SOFT_PHANTOM_LOGPROB
            short_and_unsure = (
                segment.duration_ms < _SOFT_PHANTOM_DURATION_MS
                and max_no_speech_prob >= _SOFT_PHANTOM_NO_SPEECH_PROB
            )
            if low_energy or low_confidence or short_and_unsure:
                return _reject(4, "soft_phantom_low_confidence")
        return ShieldVerdict(accepted=True, cleaned_text=cleaned)


class GlossaryBiasFormatter:
    """Turn live glossary entries into Whisper ``initial_prompt`` and ``hotwords``."""

    def format(
        self,
        entries: Sequence[GlossaryEntryDto],
        source_lang: LanguageCode,
        *,
        recent_context: str | None = None,
    ) -> tuple[str | None, str | None]:
        terms = _select_glossary_terms(entries, source_lang)
        prompt = self._build_prompt(terms, recent_context)
        hotwords = " ".join(terms) if terms else None
        return prompt, hotwords

    def _build_prompt(
        self, terms: Sequence[str], recent_context: str | None = None
    ) -> str | None:
        budget = MAX_GLOSSARY_PROMPT_CHARS - len(_GLOSSARY_PROMPT_PREFIX) - len(
            _GLOSSARY_PROMPT_SUFFIX
        )
        included: list[str] = []
        used = 0
        for term in terms:
            addition = len(term) + (2 if included else 0)
            if used + addition > budget:
                break
            included.append(term)
            used += addition
        glossary_part = (
            f"{_GLOSSARY_PROMPT_PREFIX}{', '.join(included)}{_GLOSSARY_PROMPT_SUFFIX}"
            if included
            else ""
        )
        recent = (recent_context or "").strip()
        if not recent:
            return glossary_part or None
        head = f"{glossary_part} " if glossary_part else ""
        allowance = (
            MAX_GLOSSARY_PROMPT_CHARS
            - len(head)
            - len(_RECENT_PROMPT_PREFIX)
            - len(_RECENT_PROMPT_SUFFIX)
        )
        if allowance < 4:
            return glossary_part or None
        tail = recent[-allowance:] if len(recent) > allowance else recent
        if len(recent) > allowance and " " in tail:
            tail = tail.split(" ", 1)[1]
        tail = tail.strip()
        if not tail:
            return glossary_part or None
        return f"{head}{_RECENT_PROMPT_PREFIX}{tail}{_RECENT_PROMPT_SUFFIX}"



class LocalAgreementTracker:
    """Monotonic LocalAgreement-2 prefix tracker for live partial subtitles."""

    def __init__(self) -> None:
        self._segment_id: int | None = None
        self._language = ""
        self._last_tokens: list[str] = []
        self._stable_count = 0

    def update(
        self, segment_id: int, text: str, language: str, *, is_final: bool
    ) -> tuple[str, str]:
        """Return ``(stable_text, unstable_text)`` for one partial or final hypothesis."""
        normalized = _normalize_whitespace(text)
        if is_final:
            self.reset()
            return normalized, ""

        if segment_id != self._segment_id or language != self._language:
            self._segment_id = segment_id
            self._language = language
            self._last_tokens = []
            self._stable_count = 0

        tokens = self._tokenize(normalized, language)
        agreement = _common_prefix_length(self._last_tokens, tokens)
        self._stable_count = min(max(self._stable_count, agreement), len(tokens))
        stable = self._join(tokens[: self._stable_count], language)
        unstable = self._join(tokens[self._stable_count :], language)
        self._last_tokens = tokens
        return stable, unstable

    def reset(self) -> None:
        """Forget the current segment (called between sessions)."""
        self._segment_id = None
        self._language = ""
        self._last_tokens = []
        self._stable_count = 0

    @staticmethod
    def _tokenize(text: str, language: str) -> list[str]:
        if language in {"zh", "ja"}:
            return list(text)
        return text.split()

    @staticmethod
    def _join(tokens: Sequence[str], language: str) -> str:
        separator = "" if language in {"zh", "ja"} else " "
        return separator.join(tokens)


def _common_prefix_length(left: Sequence[str], right: Sequence[str]) -> int:
    length = 0
    for left_token, right_token in zip(left, right, strict=False):
        if left_token != right_token:
            break
        length += 1
    return length


class FasterWhisperBackend:
    """``faster-whisper`` engine driver with the ``ADR-004`` decode settings locked in."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        device: str = "cuda",
        compute_type: str = LOCKED_COMPUTE_TYPE,
        cpu_threads: int = 0,
    ) -> None:
        if cpu_threads < 0:
            raise ValueError(f"cpu_threads must not be negative, got {cpu_threads!r}")
        self._model_path = Path(model_path)
        self._device = device
        self._compute_type = compute_type
        self._cpu_threads = int(cpu_threads)
        self._model: Any | None = None
        self._max_new_tokens_supported = False
        self._lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._model is not None

    @property
    def device(self) -> str:
        return self._device

    @property
    def compute_type(self) -> str:
        return self._compute_type

    @property
    def cpu_threads(self) -> int:
        return self._cpu_threads

    def load(self) -> None:
        """Load the model once, registering the pip CUDA DLLs before importing ctranslate2."""
        with self._lock:
            self._load_model_locked()

    def _load_model_locked(self) -> None:
        """Load the model while the caller already holds ``self._lock``."""
        if self._model is not None:
            return
        if self._device != "cpu":
            import app

            app.register_cuda_dll_dirs()
        from faster_whisper import WhisperModel

        self._max_new_tokens_supported = (
            "max_new_tokens" in inspect.signature(WhisperModel.transcribe).parameters
        )
        model_kwargs: dict[str, Any] = {
            "device": self._device,
            "compute_type": self._compute_type,
        }
        if self._device == "cpu" and self._cpu_threads > 0:
            model_kwargs["cpu_threads"] = self._cpu_threads
        self._model = WhisperModel(str(self._model_path), **model_kwargs)

    def switch_model(
        self,
        model_path: Path | str,
        *,
        device: str | None = None,
        compute_type: str | None = None,
        cpu_threads: int | None = None,
    ) -> bool:
        """Hot-swap the loaded model between utterances; ``False`` when unchanged.

        The old engine is dropped and garbage-collected before the new weights
        load, so a mid-meeting ``large-v3-turbo -> small:int8`` swap releases the
        previous VRAM instead of stacking both models. A failed reload re-raises
        so the caller can fall back gracefully.
        """
        target_path = Path(model_path)
        target_device = self._device if device is None else str(device)
        target_compute = self._compute_type if compute_type is None else str(compute_type)
        target_threads = self._cpu_threads if cpu_threads is None else int(cpu_threads)
        if target_threads < 0:
            raise ValueError(f"cpu_threads must not be negative, got {target_threads!r}")
        with self._lock:
            unchanged = (
                target_path == self._model_path
                and target_device == self._device
                and target_compute == self._compute_type
                and target_threads == self._cpu_threads
            )
            if unchanged:
                return False
            was_loaded = self._model is not None
            if was_loaded:
                self._model = None
                gc.collect()
            self._model_path = target_path
            self._device = target_device
            self._compute_type = target_compute
            self._cpu_threads = target_threads
            if was_loaded:
                try:
                    self._load_model_locked()
                except Exception:
                    _LOGGER.exception(
                        "ASR hot-swap to %s failed; the next decode will report not-loaded",
                        target_path,
                    )
                    raise
            return True

    def unload(self) -> None:
        """Drop the model reference and collect garbage so the GPU memory is released."""
        with self._lock:
            if self._model is None:
                return
            self._model = None
            gc.collect()

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        language: str | None,
        initial_prompt: str | None,
        hotwords: str | None,
    ) -> RawAsrResult:
        """Decode one mono ``float32`` buffer with the seven frozen ``ADR-004`` flags."""
        samples = np.asarray(audio, dtype=np.float32)
        if samples.ndim != 1 or samples.size == 0:
            raise ValueError(
                f"ASR audio must be a non-empty 1-D float32 array, got shape {samples.shape}"
            )
        if not np.all(np.isfinite(samples)):
            raise ValueError("ASR audio contains NaN or infinite samples")
        decode_kwargs: dict[str, Any] = {}
        if self._max_new_tokens_supported:
            decode_kwargs["max_new_tokens"] = compute_asr_max_new_tokens(samples.size)
        with self._lock:
            if self._model is None:
                raise RuntimeError("FasterWhisperBackend is not loaded")
            segments_iter, info = self._model.transcribe(
                np.ascontiguousarray(samples),
                language=language,
                beam_size=1,
                temperature=0.0,
                without_timestamps=True,
                condition_on_previous_text=False,
                vad_filter=False,
                word_timestamps=False,
                initial_prompt=initial_prompt,
                hotwords=hotwords,
                **decode_kwargs,
            )
            segments = tuple(
                RawAsrSegment(
                    text=str(segment.text).strip(),
                    avg_logprob=float(segment.avg_logprob),
                    no_speech_prob=float(segment.no_speech_prob),
                    compression_ratio=float(segment.compression_ratio),
                )
                for segment in segments_iter
            )
            return RawAsrResult(
                segments=segments,
                language=str(info.language),
                language_probability=float(info.language_probability),
            )


class StreamingAsrWorker:
    """Serialized GPU ASR worker: pre-gate → decode → 3 shield layers → stabilization."""

    def __init__(
        self,
        *,
        model_path: Path | str | None = None,
        source_language: LanguageCode = LanguageCode.AUTO,
        glossary: Sequence[GlossaryEntryDto] = (),
        backend: AsrEngineBackend | None = None,
        shield: HallucinationShield | None = None,
        device: str = "cuda",
        cpu_threads: int = 0,
    ) -> None:
        resolved_model_path = DEFAULT_ASR_MODEL_DIR if model_path is None else Path(model_path)
        self._backend: AsrEngineBackend = (
            FasterWhisperBackend(
                resolved_model_path, device=device, cpu_threads=cpu_threads
            )
            if backend is None
            else backend
        )
        self._shield = HallucinationShield() if shield is None else shield
        self._formatter = GlossaryBiasFormatter()
        self._tracker = LocalAgreementTracker()
        self._source_language = LanguageCode(source_language)
        self._glossary_entries: tuple[GlossaryEntryDto, ...] = tuple(glossary)
        self._recent_context: str | None = None
        self._initial_prompt: str | None = None
        self._hotwords: str | None = None
        self._glossary_terms_count = 0
        self._lock = threading.Lock()
        self._segments_received = 0
        self._partials_emitted = 0
        self._finals_emitted = 0
        self._rejected_by_layer: dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
        self._last_latency_ms = 0.0
        self._refresh_glossary_bias()

    @property
    def is_loaded(self) -> bool:
        return self._backend.is_loaded

    def load(self) -> None:
        with self._lock:
            self._backend.load()

    def unload(self) -> None:
        with self._lock:
            self._backend.unload()

    def switch_model(
        self,
        model_path: Path | str,
        *,
        device: str | None = None,
        cpu_threads: int | None = None,
    ) -> bool:
        """Hot-swap the ASR engine between utterances (``ADR-009``).

        Returns ``True`` only when the engine actually reloaded. The
        LocalAgreement tracker and rolling ASR tail are reset so live partial
        subtitles never stitch text across two different acoustic models.
        """
        with self._lock:
            switch = getattr(self._backend, "switch_model", None)
            if not callable(switch):
                _LOGGER.warning(
                    "ASR backend does not support switch_model(); keeping current model"
                )
                return False
            swapped = bool(switch(model_path, device=device, cpu_threads=cpu_threads))
            self._tracker.reset()
            if swapped:
                self._recent_context = None
                self._refresh_glossary_bias()
            return swapped

    def __enter__(self) -> StreamingAsrWorker:
        self.load()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.unload()

    def set_source_language(self, language: LanguageCode) -> None:
        """Switch the source language (or ``AUTO``) without reloading the model."""
        with self._lock:
            self._source_language = LanguageCode(language)
            self._refresh_glossary_bias()

    def set_glossary(self, entries: Sequence[GlossaryEntryDto]) -> None:
        """Replace the live glossary and recompute prompt/hotwords immediately."""
        with self._lock:
            self._glossary_entries = tuple(entries)
            self._refresh_glossary_bias()

    def set_recent_context(self, text: str | None) -> None:
        """Remember the tail of the last clean sentence for rolling ASR context.

        Ten trailing words (or the last 48 CJK characters) of the previous clean
        ``FinalAsr`` give Whisper strong lexical momentum for fast, elided
        English speech while the hard ``220``-character prompt ceiling and
        ``condition_on_previous_text=False`` keep repetition loops impossible.
        """
        with self._lock:
            self._recent_context = _tail_words_context(text)
            self._refresh_glossary_bias()

    def reset_stream(self) -> None:
        """Forget the current segment state and the rolling tail-words context."""
        with self._lock:
            self._tracker.reset()
            self._recent_context = None
            self._refresh_glossary_bias()

    def transcribe_segment(self, segment: VadSpeechSegment) -> AsrTranscriptEvent | None:
        """Run one VAD segment through the shield and return its clean transcript."""
        with self._lock:
            if not self._backend.is_loaded:
                raise RuntimeError("StreamingAsrWorker is not loaded")
            self._segments_received += 1

            pre_gate = self._shield.check_audio_pre_gate(segment)
            if not pre_gate.accepted:
                self._record_rejection(pre_gate.rejected_layer)
                return None

            started = time.perf_counter()
            result = self._backend.transcribe(
                segment.audio,
                language=self._decode_language(),
                initial_prompt=self._initial_prompt,
                hotwords=self._hotwords,
            )
            latency_ms = (time.perf_counter() - started) * 1000.0
            self._last_latency_ms = latency_ms

            confidence = self._shield.evaluate_confidence(result)
            if not confidence.accepted:
                self._record_rejection(confidence.rejected_layer)
                return None

            repetition = self._shield.check_repetition(confidence.cleaned_text)
            if not repetition.accepted:
                self._record_rejection(repetition.rejected_layer)
                return None

            mean_logprob = _weighted_mean_logprob(result.segments)
            max_no_speech_prob = max(
                (item.no_speech_prob for item in result.segments), default=0.0
            )
            phantom = self._shield.check_phantom(
                repetition.cleaned_text,
                segment,
                mean_logprob=mean_logprob,
                max_no_speech_prob=max_no_speech_prob,
            )
            if not phantom.accepted:
                self._record_rejection(phantom.rejected_layer)
                return None

            text = phantom.cleaned_text
            stable_text, unstable_text = self._tracker.update(
                segment.segment_id, text, result.language, is_final=segment.is_final
            )
            rising_intonation = (
                detect_rising_intonation(segment.audio, segment.sample_rate_hz)
                if segment.is_final
                else False
            )
            if segment.is_final:
                self._finals_emitted += 1
            else:
                self._partials_emitted += 1

            return AsrTranscriptEvent(
                segment_id=segment.segment_id,
                text=text,
                stable_text=stable_text,
                unstable_text=unstable_text,
                language=result.language,
                language_probability=result.language_probability,
                is_final=segment.is_final,
                commit_timestamp_s=segment.commit_timestamp_s,
                asr_latency_ms=latency_ms,
                mean_logprob=mean_logprob,
                max_no_speech_prob=max_no_speech_prob,
                commit_reason=str(segment.commit_reason),
                rising_intonation=rising_intonation,
            )

    def stats(self) -> AsrStats:
        """Return a consistent snapshot of the worker counters and configuration."""
        with self._lock:
            return AsrStats(
                loaded=self._backend.is_loaded,
                device=str(getattr(self._backend, "device", "custom")),
                compute_type=str(getattr(self._backend, "compute_type", "custom")),
                source_language=self._source_language,
                glossary_terms_count=self._glossary_terms_count,
                segments_received=self._segments_received,
                partials_emitted=self._partials_emitted,
                finals_emitted=self._finals_emitted,
                rejected_layer1=self._rejected_by_layer[1],
                rejected_layer2=self._rejected_by_layer[2],
                rejected_layer3=self._rejected_by_layer[3],
                rejected_layer4=self._rejected_by_layer[4],
                last_latency_ms=self._last_latency_ms,
            )

    def _record_rejection(self, layer: int | None) -> None:
        if layer in self._rejected_by_layer:
            self._rejected_by_layer[layer] += 1

    def _decode_language(self) -> str | None:
        return None if self._source_language is LanguageCode.AUTO else self._source_language.value

    def _refresh_glossary_bias(self) -> None:
        self._initial_prompt, self._hotwords = self._formatter.format(
            self._glossary_entries,
            self._source_language,
            recent_context=self._recent_context,
        )
        self._glossary_terms_count = len(
            _select_glossary_terms(self._glossary_entries, self._source_language)
        )


__all__ = [
    "DEFAULT_ASR_MODEL_DIR",
    "DEFAULT_ASR_MODEL_SUBPATH",
    "LOCKED_COMPUTE_TYPE",
    "MAX_GLOSSARY_PROMPT_CHARS",
    "AsrEngineBackend",
    "AsrStats",
    "AsrTranscriptEvent",
    "FasterWhisperBackend",
    "GlossaryBiasFormatter",
    "HallucinationShield",
    "LocalAgreementTracker",
    "RawAsrResult",
    "RawAsrSegment",
    "ShieldVerdict",
    "StreamingAsrWorker",
]
