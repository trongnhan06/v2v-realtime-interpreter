"""Semantic interrogative-modality shield & ToBI-inspired prosodic pauses (``ADR-008``).

``v1.2`` field testing exposed two simultaneous-interpreting defects that this
module fixes with pure NumPy/stdlib code (``0 MB`` VRAM, well under ``1 ms`` CPU):

* **Premature interrogative cuts.** The VAD commits a clause every ``2.08 s``
  (``commit_reason == "max_duration"``). If the trailing interrogative particle
  (``"không?"``, ``"chưa?"``, ``"吗?"``, ``"...right?"``) or the terminal rising
  ``F0`` contour has not been spoken yet, ``HY-MT1.5`` receives a statement-like
  fragment and translates the speaker's intent as an affirmation/negation.
  :func:`detect_rising_intonation` measures the acoustic terminal pitch rise,
  :func:`analyze_fragment` classifies interrogative/incomplete fragments and
  :class:`SemanticFragmentCoalescer` holds *only* those cut fragments (max
  ``750 ms``) so the next ASR segment can complete them before MT. Complete
  utterances keep the ``0 ms`` fast path.
* **Run-on speech.** ``trim_tts_dead_air`` leaves ``~40 ms`` between unrelated
  sentences, which listeners merge into one breath group. After trimming, the
  TTS stage now appends an explicit ToBI-inspired boundary pause:
  ``120 ms`` mid-sentence clauses, ``260 ms`` sentence ends and ``320 ms``
  question ends, with smooth ``12 ms`` anti-click fade-out and speed-adaptive
  floors of ``80 / 180 / 220 ms`` at ``speed >= 1.35x``.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

import numpy as np

from app.core.schemas import LanguageCode

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids an asr <-> prosody cycle
    from app.pipeline.asr import AsrTranscriptEvent

_LOGGER = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------
# Acoustic terminal-F0 rising-intonation detector
# --------------------------------------------------------------------------------------

SAMPLE_RATE_HZ: Final[int] = 16_000
ANALYSIS_WINDOW_MS: Final[float] = 350.0
MIN_SPEECH_WINDOW_MS: Final[float] = 180.0
F0_FRAME_MS: Final[float] = 30.0
F0_HOP_MS: Final[float] = 15.0
F0_MIN_HZ: Final[float] = 85.0
F0_MAX_HZ: Final[float] = 420.0
MIN_VOICED_CORRELATION: Final[float] = 0.55
MIN_VOICED_FRAMES: Final[int] = 4
RISING_RATIO_THRESHOLD: Final[float] = 1.18
SPEECH_ENERGY_DBFS: Final[float] = -38.0
_ENERGY_FRAME_MS: Final[float] = 10.0


def _db_to_linear(dbfs: float) -> float:
    return 10.0 ** (float(dbfs) / 20.0)


def _frame_rms(frames: np.ndarray) -> np.ndarray:
    return np.sqrt(np.mean(frames * frames, axis=1))


def _speech_bounds(array: np.ndarray, sample_rate_hz: int) -> tuple[int, int] | None:
    """Return ``(start, end)`` samples of the speech region, trimming silences."""
    frame_samples = max(1, round(sample_rate_hz * _ENERGY_FRAME_MS / 1000.0))
    frame_count = math.ceil(array.size / frame_samples)
    padded = np.zeros(frame_count * frame_samples, dtype=np.float64)
    padded[: array.size] = array
    rms = _frame_rms(padded.reshape(frame_count, frame_samples))
    voiced = rms > _db_to_linear(SPEECH_ENERGY_DBFS)
    if not voiced.any():
        return None
    first = int(np.argmax(voiced))
    last = frame_count - 1 - int(np.argmax(voiced[::-1]))
    start = first * frame_samples
    end = min(array.size, (last + 1) * frame_samples)
    return start, end


def _estimate_f0(frame: np.ndarray, sample_rate_hz: int) -> float | None:
    """Normalized-autocorrelation ``F0`` of one voiced frame, or ``None``."""
    centered = frame.astype(np.float64) - float(np.mean(frame))
    energy = float(np.dot(centered, centered))
    if energy <= 1e-12:
        return None
    min_lag = max(1, int(sample_rate_hz / F0_MAX_HZ))
    max_lag = min(centered.size - 1, int(sample_rate_hz / F0_MIN_HZ))
    if max_lag <= min_lag:
        return None
    correlations = np.correlate(centered, centered, mode="full")[centered.size - 1 :]
    window = correlations[min_lag : max_lag + 1]
    if window.size == 0:
        return None
    peak_index = int(np.argmax(window))
    peak = float(window[peak_index]) / energy
    if peak < MIN_VOICED_CORRELATION:
        return None
    lag = float(min_lag + peak_index)
    if 0 < peak_index < window.size - 1:
        left = float(window[peak_index - 1])
        right = float(window[peak_index + 1])
        denominator = left - 2.0 * peak * energy + right
        if abs(denominator) > 1e-9:
            lag += 0.5 * (left - right) / denominator
    if lag <= 0.0:
        return None
    frequency = sample_rate_hz / lag
    if not F0_MIN_HZ <= frequency <= F0_MAX_HZ:
        return None
    return float(frequency)


def detect_rising_intonation(audio: np.ndarray, sample_rate_hz: int = SAMPLE_RATE_HZ) -> bool:
    """Whether the final ``350 ms`` of speech rises at least ``~2.8`` semitones.

    The trailing silence is removed first, the last ``350 ms`` of speech are cut
    into ``30 ms`` frames (``15 ms`` hop), ``F0`` is estimated by normalized
    autocorrelation only on confidently voiced frames, and the median ``F0`` of
    the second half must be ``>= 1.18x`` the median of the first half. Very short
    or silent buffers return ``False`` instead of guessing.
    """
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    array = np.asarray(audio, dtype=np.float64).reshape(-1)
    if array.size == 0 or not np.all(np.isfinite(array)):
        return False
    bounds = _speech_bounds(array, sample_rate_hz)
    if bounds is None:
        return False
    start, end = bounds
    window_samples = round(sample_rate_hz * ANALYSIS_WINDOW_MS / 1000.0)
    window_start = max(start, end - window_samples)
    window = array[window_start:end]
    if window.size < round(sample_rate_hz * MIN_SPEECH_WINDOW_MS / 1000.0):
        return False

    frame_samples = max(1, round(sample_rate_hz * F0_FRAME_MS / 1000.0))
    hop_samples = max(1, round(sample_rate_hz * F0_HOP_MS / 1000.0))
    contour: list[float] = []
    position = 0
    while position + frame_samples <= window.size:
        estimate = _estimate_f0(window[position : position + frame_samples], sample_rate_hz)
        if estimate is not None:
            contour.append(estimate)
        position += hop_samples
    if len(contour) < MIN_VOICED_FRAMES:
        return False

    midpoint = len(contour) // 2
    f0_start = float(np.median(contour[:midpoint]))
    f0_end = float(np.median(contour[midpoint:]))
    if f0_start <= 0.0:
        return False
    return f0_end / f0_start >= RISING_RATIO_THRESHOLD


# --------------------------------------------------------------------------------------
# Semantic fragment classification
# --------------------------------------------------------------------------------------

_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3040, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
)
_HANGUL_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0xAC00, 0xD7AF),
    (0x1100, 0x11FF),
    (0x3130, 0x318F),
)
_CYRILLIC_RANGES: Final[tuple[tuple[int, int], ...]] = ((0x0400, 0x04FF),)
#: ``ADR-012``: rising-``F0`` question detection is restricted to non-tonal
#: languages; tonal/pitch-accent Vietnamese, Chinese and Japanese are excluded.
_NON_TONAL_F0_LANGS: Final[frozenset[str]] = frozenset(
    {"en", "fr", "de", "es", "it", "ru", "ko"}
)
_TERMINAL_STRONG: Final[frozenset[str]] = frozenset(".!?。！？")
_QUESTION_MARKS: Final[frozenset[str]] = frozenset("?？")
_TRAILING_NOISE: Final[str] = "\"'”’»)]} \t\r\n"
MAX_HOLD_FRAGMENT_WORDS: Final[int] = 14
MAX_HOLD_FRAGMENT_CJK_CHARS: Final[int] = 32

_EN_AUX_OPENERS: Final[frozenset[str]] = frozenset(
    {
        "do", "does", "did", "can", "could", "will", "would", "shall", "should",
        "may", "might", "is", "are", "was", "were", "have", "has", "had", "am",
    }
)
_EN_WH_OPENERS: Final[frozenset[str]] = frozenset(
    {"what", "why", "how", "when", "where", "who", "whom", "whose", "which"}
)
_EN_AUXILIARY_WORDS: Final[frozenset[str]] = _EN_AUX_OPENERS
_EN_QUESTION_OPENERS: Final[tuple[str, ...]] = tuple(
    sorted(_EN_AUX_OPENERS | _EN_WH_OPENERS)
)
#: ``ADR-011``: continuation predicate openers that start with a copula are
#: statements, never Yes/No questions when continuing a previous open chunk.
_EN_CONTINUATION_ADVERBS: Final[frozenset[str]] = frozenset(
    {
        "still", "not", "also", "already", "always", "never", "really", "very",
        "quite", "too", "so", "just", "only", "simply", "clearly", "definitely",
        "probably", "likely", "now", "here",
    }
)
_EN_QUESTION_SUBJECTS: Final[frozenset[str]] = frozenset(
    {"i", "you", "he", "she", "it", "we", "they", "there", "this", "that", "these", "those"}
)
_VI_QUESTION_OPENERS: Final[tuple[str, ...]] = (
    "có phải",
    "liệu",
    "tại sao",
    "vì sao",
    "khi nào",
    "bao giờ",
    "ở đâu",
    "ai là",
    "bạn có",
    "anh có",
    "chị có",
    "em có",
    "mọi người có",
    "các bạn có",
    "đúng không",
    "phải không",
)
_ZH_QUESTION_OPENERS: Final[tuple[str, ...]] = (
    "是不是",
    "有没有",
    "能不能",
    "可不可以",
    "会不会",
    "为什么",
    "怎么",
    "怎样",
    "什么时候",
    "哪里",
    "哪儿",
    "谁",
)
_EN_QUESTION_ENDINGS: Final[tuple[str, ...]] = (
    "right",
    "or not",
    "isn't it",
    "aren't you",
    "don't you",
    "doesn't it",
    "didn't you",
    "wasn't it",
    "weren't you",
    "won't you",
    "can't you",
    "couldn't you",
)
_VI_QUESTION_ENDINGS: Final[tuple[str, ...]] = (
    "không",
    "không ạ",
    "chưa",
    "chưa ạ",
    "đúng không",
    "phải không",
    "được không",
    "à",
    "nhỉ",
    "sao",
    "gì",
    "nào",
    "đâu",
    "bao giờ",
    "khi nào",
    "chứ",
    "chứ ạ",
)
_ZH_QUESTION_ENDINGS: Final[tuple[str, ...]] = (
    "吗",
    "呢",
    "吧",
    "嘛",
    "对不对",
    "是不是",
    "好不好",
    "行不行",
    "对吧",
    "没有",
)
#: ``ADR-012``: world-language question openers (prefix matched).
_WORLD_QUESTION_OPENERS: Final[dict[str, tuple[str, ...]]] = {
    "ja": (
        "ですか", "ますか", "でしょうか", "なぜ", "どうして", "いつ", "どこ",
        "だれ", "誰", "なに", "何", "どう", "どの", "いくつ",
    ),
    "ko": (
        "입니까", "습니까", "까요", "나요", "왜", "어디", "언제", "누구",
        "무엇", "뭐", "어떻게", "몇", "인가요",
    ),
    "fr": (
        "est-ce que", "est-ce qu'", "qu'est-ce que", "qu'est-ce qu'", "pourquoi",
        "comment", "quand", "où", "qui", "quoi", "combien", "quel", "quelle",
        "est-il", "est-elle",
    ),
    "de": (
        "warum", "wieso", "weshalb", "wie ", "wann ", "wo ", "wohin ", "wer ",
        "was ", "welche", "welcher", "welches", "ist ", "sind ", "war ", "waren ",
        "kann ", "können ", "haben ", "hat ", "wird ", "werden ", "gibt es",
    ),
    "es": (
        "¿", "qué ", "cómo ", "cuándo ", "dónde ", "quién ", "quiénes ", "por qué ",
        "cuánto ", "cuál ", "es ", "son ", "está ", "puede ", "puedo ", "tiene ",
        "hay ",
    ),
    "it": (
        "che cosa", "cosa ", "come ", "quando ", "dove ", "chi ", "perché ",
        "quanto ", "quale ", "qual è", "è ", "sono ", "può ", "posso ", "ha ",
        "c'è ",
    ),
    "ru": (
        "почему", "зачем", "как ", "когда ", "где ", "куда ", "кто ", "что ",
        "сколько ", "какой", "какая", "какие", "разве ", "неужели ", "можно ",
        "ли ",
    ),
}
#: ``ADR-012``: world-language question endings (suffix matched).
_WORLD_QUESTION_ENDINGS: Final[dict[str, tuple[str, ...]]] = {
    "ja": ("か", "かな", "かしら", "でしょうか"),
    "ko": ("까요", "니까", "나요", "가요", "아요", "어요", "죠"),
    "fr": ("n'est-ce pas", "hein"),
    "de": ("oder", "nicht wahr", "richtig", "stimmt"),
    "es": ("¿verdad", "verdad", "cierto"),
    "it": ("vero", "giusto"),
    "ru": ("не так ли", "верно", "правда", "да"),
}
#: ``ADR-012``: extra dangling connector words per world language.
_WORLD_DANGLING_WORDS: Final[dict[str, frozenset[str]]] = {
    "ko": frozenset(
        {
            "은", "는", "이", "가", "을", "를", "에", "에서", "으로", "로", "와",
            "과", "하고", "그리고", "하지만", "그런데", "그래서", "때문에",
        }
    ),
    "fr": frozenset(
        {
            "le", "la", "les", "de", "du", "des", "à", "au", "aux", "et", "ou",
            "mais", "que", "qui", "pour", "avec", "dans", "sur", "parce", "si",
            "comme", "sans", "chez", "vers",
        }
    ),
    "de": frozenset(
        {
            "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen",
            "und", "oder", "aber", "dass", "weil", "wenn", "mit", "für", "von",
            "zu", "auf", "in", "an", "bei", "nach", "über", "unter", "vor", "als",
            "wie",
        }
    ),
    "es": frozenset(
        {
            "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del",
            "a", "al", "y", "o", "pero", "que", "porque", "si", "con", "para",
            "por", "en", "sobre", "entre",
        }
    ),
    "it": frozenset(
        {
            "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "del",
            "della", "a", "al", "e", "o", "ma", "che", "perché", "se", "con",
            "per", "in", "su", "tra", "fra",
        }
    ),
    "ru": frozenset(
        {
            "и", "или", "но", "что", "чтобы", "если", "потому", "как", "с", "со",
            "для", "в", "во", "на", "по", "о", "об", "при", "из", "от", "до",
            "за", "под", "над", "к", "ко", "чем",
        }
    ),
}
_WORLD_DANGLING_SUFFIXES: Final[dict[str, tuple[str, ...]]] = {
    "fr": ("parce que", "est-ce que"),
    "de": ("weil es", "dass es"),
    "es": ("porque", "para que"),
    "it": ("perché", "in modo che"),
    "ru": ("потому что", "так как"),
    "ko": ("때문에", "그래서"),
}
_DANGLING_JA: Final[frozenset[str]] = frozenset(
    {
        "の", "を", "に", "が", "は", "で", "と", "も", "へ", "や", "から", "まで",
        "けど", "ので", "のに", "て", "ば", "たら",
    }
)
#: Trailing connectors/prepositions/particles that prove a fragment is unfinished.
_DANGLING_WORDS: Final[frozenset[str]] = frozenset(
    {
        "and",
        "or",
        "but",
        "if",
        "whether",
        "that",
        "to",
        "for",
        "with",
        "because",
        "of",
        "in",
        "on",
        "at",
        "by",
        "from",
        "as",
        "than",
        "so",
        "the",
        "a",
        "an",
        "và",
        "hay",
        "nhưng",
        "nếu",
        "rằng",
        "để",
        "với",
        "của",
        "vì",
        "trong",
        "trên",
        "cho",
        "tại",
        "về",
        "theo",
        "là",
        "thì",
        "mà",
        "đang",
        "sẽ",
        "đã",
    }
)
_DANGLING_SUFFIXES: Final[tuple[str, ...]] = ("hay là", "như là", "đó là")
_DANGLING_CJK: Final[frozenset[str]] = frozenset(
    {
        "的",
        "和",
        "还是",
        "如果",
        "因为",
        "所以",
        "但是",
        "跟",
        "给",
        "把",
        "在",
        "是",
        "就",
        "而",
        "或",
    }
)
_STATEMENT_FORM_PREFIXES: Final[tuple[str, ...]] = (
    "how to ",
    "what a ",
    "bạn có thể",
    "anh có thể",
    "chị có thể",
    "em có thể",
    "mọi người có thể",
)
_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
#: Vietnamese-specific letters that never appear in plain English/Chinese text.
_VI_DIACRITICS: Final[frozenset[str]] = frozenset(
    "ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ"
)
_VI_HINT_WORDS: Final[frozenset[str]] = frozenset(
    {"không", "chưa", "được", "chúng", "tôi", "bạn", "của", "này", "và", "là", "cho"}
)


def _language_value(language: LanguageCode | str) -> str:
    value = language.value if isinstance(language, LanguageCode) else str(language)
    return value.strip().lower()


def _infer_language(text: str) -> str:
    """Best-effort language detection for the MT-side punctuation repair."""
    if any(0x3040 <= ord(char) <= 0x30FF for char in text):
        return "ja"
    if any(any(start <= ord(char) <= end for start, end in _HANGUL_RANGES) for char in text):
        return "ko"
    if _cjk_char_count(text) * 2 >= max(len(text), 1):
        return "zh"
    if any(any(start <= ord(char) <= end for start, end in _CYRILLIC_RANGES) for char in text):
        return "ru"
    lowered = text.casefold()
    if any(char in _VI_DIACRITICS for char in lowered):
        return "vi"
    if any(word in lowered for word in _VI_HINT_WORDS):
        return "vi"
    if "¿" in text or any(char in lowered for char in "ñáéíóú"):
        return "es"
    return "en"


def _is_cjk_char(char: str) -> bool:
    codepoint = ord(char)
    return any(start <= codepoint <= end for start, end in _CJK_RANGES)


def _contains_cjk(text: str) -> bool:
    return any(_is_cjk_char(char) for char in text)


def _cjk_char_count(text: str) -> int:
    return sum(1 for char in text if _is_cjk_char(char))


def _is_cjk_language(language: str, text: str) -> bool:
    if language in {"zh", "ja"}:
        return True
    return _cjk_char_count(text) * 2 >= max(len(text), 1)


def _strip_trailing_noise(text: str) -> str:
    return text.rstrip(_TRAILING_NOISE)


def _last_word(text: str) -> str:
    words = _WORD_RE.findall(text)
    return words[-1].strip(".,;:!?。，；：！？\"'”’»)]}").casefold() if words else ""


def _english_wh_has_inversion(words: list[str]) -> bool:
    """A WH-word opens a question only with subject-auxiliary inversion.

    ``"how salt performs"`` / ``"what he said"`` are declarative embedded
    clauses (no auxiliary after the WH-word) and must stay statements.
    """
    if len(words) < 2:
        return False
    return any(token in _EN_AUXILIARY_WORDS for token in words[1:5])


def _is_continuation_predicate(text: str, *, continuation_hint: bool = False) -> bool:
    """Whether an English fragment is a copula predicate continuing a prior chunk."""
    raw_words = [word.strip(".,;:!?\"'”’»)]}(").casefold() for word in text.split()]
    words = [word for word in raw_words if word]
    if len(words) < 2 or words[0] not in {"is", "was", "are", "were"}:
        return False
    first, second = words[0], words[1]
    if second in _EN_QUESTION_SUBJECTS:
        return False
    if second in _EN_CONTINUATION_ADVERBS:
        return True
    if second in {"a", "an", "the"}:
        return continuation_hint or len(words) <= 3
    if second in {
        "my", "our", "your", "his", "her", "its", "their", "some", "many",
        "most", "all", "no",
    }:
        return continuation_hint
    if first in {"was", "were"} and second.endswith("ed"):
        return True
    if continuation_hint:
        return second not in _EN_AUXILIARY_WORDS
    return False


def _has_question_opener(text: str, language: str) -> bool:
    lowered = text.casefold()
    if any(lowered.startswith(prefix) for prefix in _STATEMENT_FORM_PREFIXES):
        return False
    if language in _WORLD_QUESTION_OPENERS and language not in {"en", "vi", "zh"}:
        return any(
            lowered.startswith(opener)
            for opener in _WORLD_QUESTION_OPENERS[language]
        )
    if language == "zh":
        return any(lowered.startswith(opener) for opener in _ZH_QUESTION_OPENERS)
    if language == "vi":
        return any(lowered.startswith(opener) for opener in _VI_QUESTION_OPENERS)
    words = [
        word.strip(".,;:!?\"'”’»)]}(")
        for word in lowered.split()
        if word.strip(".,;:!?\"'”’»)]}(")
    ]
    if not words:
        return False
    first = words[0]
    if first in _EN_WH_OPENERS:
        return _english_wh_has_inversion(words)
    return first in _EN_AUX_OPENERS


def _has_question_ending(text: str, language: str) -> bool:
    lowered = _strip_trailing_noise(text).casefold()
    if not lowered:
        return False
    if language in _WORLD_QUESTION_ENDINGS and language not in {"en", "vi", "zh"}:
        candidates = _WORLD_QUESTION_ENDINGS[language]
    elif language == "zh":
        candidates = _ZH_QUESTION_ENDINGS
    elif language == "vi":
        candidates = _VI_QUESTION_ENDINGS
    else:
        candidates = _EN_QUESTION_ENDINGS
    return any(lowered.endswith(ending) for ending in candidates)


def _ends_with_dangling_connector(text: str, language: str) -> bool:
    lowered = _strip_trailing_noise(text).casefold()
    if language == "ja":
        return any(lowered.endswith(token) for token in _DANGLING_JA)
    if language == "zh" or _is_cjk_language(language, text):
        return any(lowered.endswith(token) for token in _DANGLING_CJK)
    if any(lowered.endswith(suffix) for suffix in _DANGLING_SUFFIXES):
        return True
    if any(
        lowered.endswith(suffix)
        for suffix in _WORLD_DANGLING_SUFFIXES.get(language, ())
    ):
        return True
    if _last_word(text) in _WORLD_DANGLING_WORDS.get(language, frozenset()):
        return True
    return _last_word(text) in _DANGLING_WORDS


@dataclass(frozen=True, slots=True)
class FragmentAnalysis:
    """Outcome of classifying one ASR text fragment."""

    text: str
    source_lang: str
    is_question: bool
    should_hold: bool
    hold_reason: str | None
    has_question_opener: bool


def analyze_fragment(
    text: str,
    source_lang: LanguageCode | str,
    *,
    commit_reason: str = "silence",
    rising_intonation: bool = False,
    is_continuation_from_previous: bool = False,
) -> FragmentAnalysis:
    """Classify a fragment as complete / interrogative / unfinished.

    ``should_hold`` is deliberately conservative: a fragment is held only when it
    is short, has no strong terminal punctuation, and is provably unfinished --
    an open interrogative without ``?``, a dangling connector/preposition, or a
    ``max_duration`` mid-sentence cut. Complete utterances never hold, keeping
    the ``0 ms`` fast path intact.
    """
    normalized = " ".join(str(text).split())
    language = _language_value(source_lang)
    if not normalized:
        return FragmentAnalysis("", language, False, False, None, False)

    stripped = _strip_trailing_noise(normalized)
    if not stripped:
        return FragmentAnalysis(normalized, language, False, False, None, False)
    last_char = stripped[-1]
    ends_question = last_char in _QUESTION_MARKS
    ends_strong = last_char in _TERMINAL_STRONG
    cjk_text = _is_cjk_language(language, stripped)
    continuation_predicate = language == "en" and _is_continuation_predicate(
        stripped, continuation_hint=is_continuation_from_previous
    )
    opener_hit = _has_question_opener(stripped, language) and not continuation_predicate
    ending_hit = _has_question_ending(stripped, language)

    # ``ADR-008``/``ADR-012``: a raw terminal pitch rise is only trustworthy
    # for non-tonal languages. Vietnamese/Chinese/Japanese tones (lexical in
    # VI/ZH, pitch-accent in JA) raise F0 inside declarative statements, so
    # those languages may only become questions through ``?``, an opener or a
    # final particle. ``ADR-011``: embedded indirect WH-clauses and continuation
    # predicates (``is still a mystery``) are statements, never questions.
    rising_question = (
        bool(rising_intonation)
        and language in _NON_TONAL_F0_LANGS
        and not ends_strong
        and not continuation_predicate
        and str(commit_reason).strip().lower() != "max_duration"
    )
    is_question = bool(ends_question or ending_hit or opener_hit or rising_question)

    short_enough = (
        _cjk_char_count(stripped) <= MAX_HOLD_FRAGMENT_CJK_CHARS
        if cjk_text
        else len(stripped.split()) <= MAX_HOLD_FRAGMENT_WORDS
    )
    hold_reason: str | None = None
    if not ends_strong and short_enough:
        if opener_hit:
            hold_reason = "open_interrogative"
        elif _ends_with_dangling_connector(stripped, language):
            hold_reason = "dangling_connector"
        elif str(commit_reason).strip().lower() == "max_duration":
            hold_reason = "max_duration_cut"

    return FragmentAnalysis(
        text=normalized,
        source_lang=language,
        is_question=is_question,
        should_hold=hold_reason is not None,
        hold_reason=hold_reason,
        has_question_opener=opener_hit,
    )


def normalize_question_punctuation(text: str, *, is_question: bool) -> str:
    """Force a terminal ``?``/``？`` on a question so ``HY-MT`` never sees a statement."""
    if not is_question:
        return text
    stripped = text.rstrip()
    if not stripped:
        return text
    if stripped[-1] in _QUESTION_MARKS:
        return stripped
    core = stripped.rstrip(".!。！？").rstrip()
    mark = "？" if core and _is_cjk_char(core[-1]) else "?"
    if stripped[-1] in ".。":
        return stripped[:-1].rstrip() + mark
    return stripped + mark


def ensure_question_punctuation(
    source_text: str,
    translated_text: str,
    target_lang: LanguageCode | str,
    *,
    is_continuation_from_previous: bool = False,
) -> str:
    """Restore the terminal question mark lost by the MT model or the TTS pipeline."""
    analysis = analyze_fragment(
        source_text,
        _infer_language(source_text),
        is_continuation_from_previous=is_continuation_from_previous,
    )
    if not analysis.is_question:
        return translated_text
    stripped = translated_text.rstrip()
    if not stripped:
        return translated_text
    if stripped[-1] in _QUESTION_MARKS:
        return stripped
    target = _language_value(target_lang)
    mark = "？" if target in {"zh", "ja"} else "?"
    if stripped[-1] in ".。":
        return stripped[:-1].rstrip() + mark
    if stripped[-1] in "!！":
        return stripped
    return stripped + mark


# --------------------------------------------------------------------------------------
# ToBI-inspired prosodic boundary pauses
# --------------------------------------------------------------------------------------

QUESTION_PAUSE_MS: Final[float] = 320.0
SENTENCE_PAUSE_MS: Final[float] = 260.0
CLAUSE_PAUSE_MS: Final[float] = 120.0
SOFT_CLAUSE_PAUSE_MS: Final[float] = 0.0
QUESTION_PAUSE_FLOOR_MS: Final[float] = 220.0
SENTENCE_PAUSE_FLOOR_MS: Final[float] = 180.0
CLAUSE_PAUSE_FLOOR_MS: Final[float] = 80.0
DEFAULT_FADE_OUT_MS: Final[float] = 12.0
#: ``ADR-010`` Prosodic Suspension ("treo giọng"): an open mid-sentence chunk
#: gets a short continuation breath instead of a terminal full stop.
CONTINUATION_PAUSE_MS: Final[float] = 75.0
CONTINUATION_PAUSE_FLOOR_MS: Final[float] = 50.0
CONTINUATION_FADE_OUT_MS: Final[float] = 4.0
_SPEED_COMPRESSION: Final[float] = 0.65
_CLAUSE_PUNCTUATION: Final[frozenset[str]] = frozenset(",;:，；：—–-")
_SENTENCE_PUNCTUATION: Final[frozenset[str]] = frozenset(".!。！")
_CONTINUATION_SAFE_PUNCTUATION: Final[frozenset[str]] = frozenset(",;:?!，；：？！")
_ELLIPSIS_CHARS: Final[str] = " .。…"


def compute_boundary_pause_ms(
    text: str,
    *,
    is_utterance_final: bool,
    speed: float = 1.0,
    is_continuation_open: bool = False,
) -> float:
    """Return the controlled ToBI boundary pause for one spoken clause.

    ``320 ms`` after a question, ``260 ms`` after a completed sentence, ``120 ms``
    after a mid-sentence comma/semicolon clause and ``0 ms`` for an unpunctuated
    soft clause (ToBI Break Index 1 -- no stutter inside a phrase). Above ``1.0x``
    the pause shrinks gently but never below ``220 / 180 / 80 ms`` -- listeners
    must always hear the sentence boundary.

    ``ADR-010``: when ``is_continuation_open`` is true the thought is *not*
    finished, so a ``75 ms`` continuation breath (floor ``50 ms``) replaces the
    ``260 ms`` terminal silence -- unless the clause ends in ``?``/``!``, which
    is always a complete thought.
    """
    stripped = _strip_trailing_noise(str(text).rstrip())
    if not stripped:
        return 0.0
    last_char = stripped[-1]
    if is_continuation_open and last_char not in _QUESTION_MARKS and last_char not in "!！":
        base, floor = CONTINUATION_PAUSE_MS, CONTINUATION_PAUSE_FLOOR_MS
    elif last_char in _QUESTION_MARKS:
        base, floor = QUESTION_PAUSE_MS, QUESTION_PAUSE_FLOOR_MS
    elif last_char in _SENTENCE_PUNCTUATION or is_utterance_final:
        base, floor = SENTENCE_PAUSE_MS, SENTENCE_PAUSE_FLOOR_MS
    elif last_char in _CLAUSE_PUNCTUATION:
        base, floor = CLAUSE_PAUSE_MS, CLAUSE_PAUSE_FLOOR_MS
    else:
        return SOFT_CLAUSE_PAUSE_MS

    speed_value = float(speed)
    if not math.isfinite(speed_value) or speed_value <= 1.0:
        return base
    scaled = base / (1.0 + _SPEED_COMPRESSION * (speed_value - 1.0))
    return round(max(floor, scaled), 3)


def prepare_tts_prosody_text(
    text: str,
    target_lang: LanguageCode | str,
    *,
    is_continuation_open: bool,
) -> str:
    """Condition Piper VITS with a continuation comma instead of a full stop.

    ``ADR-010`` Layer A: a premature ``.`` makes VITS/eSpeak-ng predict terminal
    falling intonation (``L-L%``), which tricks the listener into believing the
    thought ended right before its continuation arrives. Replacing it with a
    continuation comma lets VITS generate the ``H-`` non-final contour natively.
    """
    if not is_continuation_open:
        return text
    stripped = _strip_trailing_noise(str(text).rstrip())
    if not stripped:
        return text
    language = _language_value(target_lang)
    core = stripped.rstrip(_ELLIPSIS_CHARS).rstrip()
    if not core:
        return text
    if core[-1] in _CONTINUATION_SAFE_PUNCTUATION:
        return core
    if language == "ja":
        return core + "、"
    return core + ("，" if language == "zh" else ",")


def _sustain_tail_energy(array: np.ndarray, sample_rate_hz: int) -> None:
    """Gently lift the final ``120 ms`` voiced tail to mask terminal decay."""
    tail_samples = max(1, round(sample_rate_hz * 0.120))
    if array.size <= tail_samples * 2:
        return
    body = array[:-tail_samples]
    tail = array[-tail_samples:]
    body_rms = float(np.sqrt(np.mean(body.astype(np.float64) ** 2)))
    tail_rms = float(np.sqrt(np.mean(tail.astype(np.float64) ** 2)))
    if body_rms <= 1e-6 or tail_rms <= 1e-6:
        return
    target = 0.75 * body_rms
    if tail_rms >= target:
        return
    gain = min(1.15, target / tail_rms)
    if gain <= 1.0:
        return
    array[-tail_samples:] = tail * np.linspace(1.0, gain, tail_samples, dtype=np.float32)


def _raise_tail_pitch(array: np.ndarray, sample_rate_hz: int) -> np.ndarray:
    """Raise the final ``60 ms`` by ``~4%`` for non-tonal English only.

    The tail is resampled with linear interpolation and reattached at the exact
    same boundary sample, so the junction is seamless, the array stays finite and
    the clip guard below keeps it inside ``[-0.98, 0.98]``. Vietnamese and
    Mandarin are never pitch-shifted -- their lexical tones must stay pure.
    """
    tail_samples = max(1, round(sample_rate_hz * 0.060))
    if array.size <= tail_samples * 2:
        return array
    tail = array[-tail_samples:].astype(np.float64)
    new_length = max(2, round(tail_samples / 1.04))
    if new_length >= tail_samples:
        return array
    resampled = np.interp(
        np.linspace(0.0, float(tail_samples - 1), new_length),
        np.arange(tail_samples, dtype=np.float64),
        tail,
    )
    return np.concatenate([array[:-tail_samples], resampled.astype(np.float32)])


def apply_continuation_prosody(
    samples: np.ndarray,
    sample_rate_hz: int,
    target_lang: LanguageCode | str,
    *,
    is_continuation_open: bool,
) -> np.ndarray:
    """Apply tonal-safe continuation sustain to one synthesised clause.

    ``ADR-010`` Layer B: the tail energy is gently sustained for every language
    (amplitude only -- zero pitch change), and only non-tonal English gets the
    subtle ``+4%`` pitch sustain. Pure NumPy, ``0 MB`` VRAM, ``< 1 ms``.
    """
    array = np.asarray(samples, dtype=np.float32)
    if not is_continuation_open or array.size == 0:
        return array
    if array.ndim != 1:
        raise ValueError(f"samples must be a 1-D array, got {array.ndim}-D")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    processed = np.array(array, dtype=np.float32, copy=True)
    _sustain_tail_energy(processed, sample_rate_hz)
    if _language_value(target_lang) == "en":
        processed = _raise_tail_pitch(processed, sample_rate_hz)
    return np.ascontiguousarray(np.clip(processed, -0.98, 0.98), dtype=np.float32)


def append_prosodic_pause(
    samples: np.ndarray,
    sample_rate_hz: int,
    pause_ms: float,
    *,
    fade_out_ms: float = DEFAULT_FADE_OUT_MS,
) -> np.ndarray:
    """Fade out the tail and append exactly ``pause_ms`` of digital silence."""
    array = np.asarray(samples, dtype=np.float32)
    if array.ndim != 1:
        raise ValueError(f"samples must be a 1-D array, got {array.ndim}-D")
    if array.size and not np.all(np.isfinite(array)):
        raise ValueError("samples must contain only finite values")
    if pause_ms <= 0.0 or array.size == 0:
        return array
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if fade_out_ms < 0.0:
        raise ValueError(f"fade_out_ms must be >= 0, got {fade_out_ms}")

    faded = np.array(array, dtype=np.float32, copy=True)
    fade_samples = min(faded.size, round(sample_rate_hz * fade_out_ms / 1000.0))
    if fade_samples >= 1:
        ramp = np.cos(np.linspace(0.0, math.pi / 2.0, fade_samples, dtype=np.float32))
        faded[-fade_samples:] *= ramp
    pause_samples = max(0, round(sample_rate_hz * float(pause_ms) / 1000.0))
    if pause_samples == 0:
        return np.ascontiguousarray(faded)
    return np.ascontiguousarray(
        np.concatenate([faded, np.zeros(pause_samples, dtype=np.float32)])
    )


# --------------------------------------------------------------------------------------
# Dynamic EVS hold-back (SemanticFragmentCoalescer)
# --------------------------------------------------------------------------------------

DEFAULT_MAX_HOLD_S: Final[float] = 0.75
DEFAULT_MAX_MERGED_CHARS: Final[int] = 220
_MAX_HELD_FRAGMENTS: Final[int] = 3


class SemanticFragmentCoalescer:
    """Hold only cut interrogatives/incomplete fragments for up to ``750 ms``.

    Complete utterances are emitted on the same call (``0 ms`` hold). A held
    fragment is released the moment the next ASR final completes it, when the
    merged text exceeds ``max_merged_chars``, when three fragments were chained,
    or when :meth:`flush_if_expired`/ :meth:`flush` is called by the timeout
    watcher and the session teardown.
    """

    def __init__(
        self,
        max_hold_s: float = DEFAULT_MAX_HOLD_S,
        max_merged_chars: int = DEFAULT_MAX_MERGED_CHARS,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_hold_s <= 0.0:
            raise ValueError(f"max_hold_s must be positive, got {max_hold_s!r}")
        if max_merged_chars < 16:
            raise ValueError(f"max_merged_chars must be at least 16, got {max_merged_chars!r}")
        self._max_hold_s = float(max_hold_s)
        self._max_merged_chars = int(max_merged_chars)
        self._clock = clock
        self._pending: AsrTranscriptEvent | None = None
        self._pending_lang = ""
        self._deadline_s = 0.0
        self._held_fragments = 0
        self.merged_count = 0
        self.held_count = 0

    @property
    def has_pending(self) -> bool:
        """Whether one fragment is currently being held for continuation."""
        return self._pending is not None

    @property
    def pending_text(self) -> str:
        """Text of the held fragment (``""`` when idle)."""
        return "" if self._pending is None else self._pending.text

    def configure(
        self,
        *,
        max_hold_s: float = DEFAULT_MAX_HOLD_S,
        max_merged_chars: int = DEFAULT_MAX_MERGED_CHARS,
    ) -> None:
        """Retune the hold ceiling and merge budget in place for the active profile."""
        if max_hold_s <= 0.0:
            raise ValueError(f"max_hold_s must be positive, got {max_hold_s!r}")
        if max_merged_chars < 16:
            raise ValueError(
                f"max_merged_chars must be at least 16, got {max_merged_chars!r}"
            )
        self._max_hold_s = float(max_hold_s)
        self._max_merged_chars = int(max_merged_chars)

    def reset(self) -> None:
        """Drop any held fragment (called when a session starts)."""
        self._pending = None
        self._pending_lang = ""
        self._deadline_s = 0.0
        self._held_fragments = 0

    def push(
        self,
        event: AsrTranscriptEvent,
        source_lang: LanguageCode | str,
        *,
        max_hold_s: float | None = None,
    ) -> list[AsrTranscriptEvent]:
        """Return every transcript that is now safe to translate.

        ``max_hold_s`` lets the orchestrator shrink this hold for one fragment
        (Dynamic EVS: never spend more of the ``< 1.0 s`` TTFA budget than the
        measured pipeline latency leaves free); it can never exceed the
        constructor's ceiling.
        """
        language = _language_value(source_lang)
        if not language or language == "auto":
            language = _language_value(event.language) or language

        if self._pending is not None:
            merged_text = _join_fragments(self._pending.text, event.text, language)
            analysis = analyze_fragment(
                merged_text,
                language,
                commit_reason=event.commit_reason,
                rising_intonation=self._pending.rising_intonation or event.rising_intonation,
            )
            combined = _combine_events(self._pending, event, merged_text, analysis)
            self._held_fragments += 1
            too_long = len(merged_text) > self._max_merged_chars
            if analysis.should_hold and not too_long and self._held_fragments < _MAX_HELD_FRAGMENTS:
                self._pending = combined
                self._pending_lang = language
                _LOGGER.debug(
                    "P9HOLD id=%s reason=%s text=%r",
                    event.segment_id,
                    analysis.hold_reason,
                    merged_text[:80],
                )
                return []
            self._clear_pending()
            self.merged_count += 1
            _LOGGER.debug(
                "P9MERGE id=%s text=%r", event.segment_id, combined.text[:100]
            )
            return [combined]

        analysis = analyze_fragment(
            event.text,
            language,
            commit_reason=event.commit_reason,
            rising_intonation=event.rising_intonation,
        )
        if analysis.should_hold:
            self._pending = event
            self._pending_lang = language
            hold_s = self._max_hold_s
            if max_hold_s is not None and math.isfinite(float(max_hold_s)):
                hold_s = min(hold_s, max(0.0, float(max_hold_s)))
            self._deadline_s = self._clock() + hold_s
            self._held_fragments = 0
            self.held_count += 1
            _LOGGER.debug(
                "P9HOLD id=%s reason=%s text=%r",
                event.segment_id,
                analysis.hold_reason,
                event.text[:80],
            )
            return []
        return [_apply_punctuation(event, analysis)]

    def remaining_hold_s(self, now_s: float | None = None) -> float | None:
        """Seconds left before the held fragment must be flushed (``None`` if idle)."""
        if self._pending is None:
            return None
        now = self._clock() if now_s is None else float(now_s)
        return max(0.0, self._deadline_s - now)

    def flush_if_expired(self, now_s: float | None = None) -> AsrTranscriptEvent | None:
        """Release the held fragment when its ``max_hold_s`` window has elapsed."""
        if self._pending is None:
            return None
        remaining = self.remaining_hold_s(now_s)
        if remaining is not None and remaining > 0.0:
            return None
        return self.flush()

    def flush(self) -> AsrTranscriptEvent | None:
        """Release the held fragment unconditionally (session stop / teardown)."""
        pending = self._pending
        if pending is None:
            return None
        language = self._pending_lang or _language_value(pending.language)
        analysis = analyze_fragment(
            pending.text,
            language,
            commit_reason="silence",
            rising_intonation=pending.rising_intonation,
        )
        self._clear_pending()
        released = _apply_punctuation(pending, analysis)
        _LOGGER.debug("P9FLUSH id=%s text=%r", pending.segment_id, released.text[:100])
        return released

    def _clear_pending(self) -> None:
        self._pending = None
        self._pending_lang = ""
        self._deadline_s = 0.0
        self._held_fragments = 0


# --------------------------------------------------------------------------------------
# Pillar 2B: boundary seam stitcher, leading seam dedup & multi-sentence splitter
# --------------------------------------------------------------------------------------

_WORD_SPAN_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
_SEAM_TRUNCATION_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<partial>[^\W\d_]{1,4})(?:\.{2,}|-)\s*$", re.UNICODE
)
_SEAM_STRIP_CHARS: Final[str] = ".,;:!?。，、；：！？\"'”’»)]}"


def _normalize_seam_token(token: str) -> str:
    """Case-folded alphanumeric token used for boundary word matching."""
    return re.sub(r"[^\w]+", "", token.casefold())


def _is_char_based_seam(language: str, text: str) -> bool:
    return language in {"zh", "ja"} or _is_cjk_language(language, text)


def _join_seam_text(left_text: str, right_text: str, language: str) -> str:
    if not left_text:
        return right_text
    if not right_text:
        return left_text
    if _is_char_based_seam(language, left_text):
        return left_text + right_text
    return f"{left_text} {right_text}"


def stitch_boundary_seam(left: str, right: str, language: str) -> str:
    """Repair a cut-word/duplicated seam between two ASR fragments (``ADR-012``).

    * ``"for most r.."`` + ``"requests."`` -> ``"for most requests."`` (drops a
      ``1..4`` char partial token that is a prefix of the next first word).
    * ``"...failed because"`` + ``"Because the cluster..."`` -> the duplicated
      1-2 word seam (or 1-3 char seam in ``zh``/``ja``) is not spoken twice.
    """
    left_text = " ".join(str(left).split())
    right_text = " ".join(str(right).split())
    if not left_text:
        return right_text
    if not right_text:
        return left_text
    char_based = _is_char_based_seam(language, left_text)
    if char_based:
        for size in range(min(3, len(left_text), len(right_text)), 0, -1):
            overlap = right_text[:size]
            if not any(char.isalnum() for char in overlap):
                continue
            if left_text.endswith(overlap):
                return left_text + right_text[size:].lstrip()
        return left_text + right_text

    truncated = _SEAM_TRUNCATION_RE.search(left_text)
    if truncated is not None:
        partial = truncated.group("partial").casefold()
        first_token = _normalize_seam_token(right_text.split()[0])
        if partial and first_token.startswith(partial) and len(partial) < len(first_token):
            repaired_left = left_text[: truncated.start()].rstrip()
            return f"{repaired_left} {right_text}" if repaired_left else right_text

    left_words = left_text.split()
    right_matches = list(_WORD_SPAN_RE.finditer(right_text))
    right_tokens = [_normalize_seam_token(m.group(0)) for m in right_matches]
    for size in (2, 1):
        if len(left_words) < size or len(right_tokens) < size:
            continue
        left_tail = [_normalize_seam_token(word) for word in left_words[-size:]]
        right_head = right_tokens[:size]
        if not all(right_head) or left_tail != right_head:
            continue
        if len(right_matches) <= size:
            return left_text
        tail_start = right_matches[size].start()
        remainder = right_text[tail_start:].lstrip()
        if not any(char.isalnum() for char in remainder):
            return left_text
        return f"{left_text} {remainder}"
    return f"{left_text} {right_text}"


def _capitalize_leading_word(text: str) -> str:
    if text and text[0].isalpha() and text[0].islower():
        return text[0].upper() + text[1:]
    return text


def deduplicate_leading_seam(
    previous_source: str | None,
    current_source: str,
    language: str,
) -> str:
    """Strip a duplicated seam prefix carried over from a ``max_duration`` cut.

    When the ``96 ms`` acoustic overlap or a hesitant repeat makes the next
    ``FinalAsr`` begin with the last 1-2 words (or 2-4 CJK/Kana characters) of
    the previous turn, the duplicate is removed (capitalizing the new first word
    when needed). Empty/too-short remainders return ``current_source`` unchanged.
    """
    current_text = " ".join(str(current_source).split())
    if not previous_source or not current_text:
        return current_source
    previous_text = " ".join(str(previous_source).split())
    if not previous_text:
        return current_source
    normalized_lang = _language_value(language)
    if _is_char_based_seam(normalized_lang, current_text):
        max_size = min(4, len(previous_text), len(current_text))
        for size in range(max_size, 1, -1):
            if previous_text.endswith(current_text[:size]):
                remainder = current_text[size:].lstrip(" \t,;:，；：、")
                if any(char.isalnum() for char in remainder):
                    return remainder
        return current_source
    previous_words = [
        _normalize_seam_token(word)
        for word in previous_text.split()
        if _normalize_seam_token(word)
    ]
    current_matches = list(_WORD_SPAN_RE.finditer(current_text))
    current_tokens = [_normalize_seam_token(match.group(0)) for match in current_matches]
    for size in (2, 1):
        if len(previous_words) < size or len(current_tokens) < size:
            continue
        if not all(current_tokens[:size]):
            continue
        if previous_words[-size:] != current_tokens[:size]:
            continue
        if len(current_matches) <= size:
            return current_source
        cut = current_matches[size].start()
        remainder = current_text[cut:].lstrip(" \t,;:，；：、")
        if not any(char.isalnum() for char in remainder):
            return current_source
        return _capitalize_leading_word(remainder)
    return current_source


_SENTENCE_PUNCT: Final[frozenset[str]] = frozenset(".!?。！？")
_SENTENCE_CLOSERS: Final[frozenset[str]] = frozenset("\"'”’」』）)]}")
_SENTENCE_ABBREVIATIONS: Final[frozenset[str]] = frozenset(
    {
        "mr", "mrs", "ms", "dr", "prof", "jr", "sr", "vs", "etc", "e.g",
        "i.e", "u.s", "u.k", "no", "st", "fig",
    }
)


def _preceding_dot_token(text: str, dot_index: int) -> str:
    start = dot_index
    while start > 0 and (text[start - 1].isalpha() or text[start - 1] == "."):
        start -= 1
    return text[start:dot_index].casefold()


def _is_orphan_sentence(text: str, language: str) -> bool:
    if language in {"zh", "ja"} or _cjk_char_count(text) * 2 >= max(len(text), 1):
        return _cjk_char_count(text) < 3
    words = [word for word in text.split() if any(char.isalnum() for char in word)]
    return len(words) < 2


def split_complete_sentences(text: str, language: LanguageCode | str) -> list[str]:
    """Split multi-sentence text on strong terminals with abbreviation protection.

    Protects abbreviations (``Mr.``, ``Dr.``, ``e.g.``, ``U.S.``), numbers /
    versions / percentages (``3.5``, ``v1.6``, ``99.9%``), ellipses (``...``)
    and very short trailing orphans (``< 2`` words / ``< 3`` CJK chars), which
    stay attached to the previous sentence.
    """
    raw = " ".join(str(text).split())
    if not raw:
        return []
    lang = _language_value(language)
    cjk = lang in {"zh", "ja"} or _cjk_char_count(raw) * 2 >= max(len(raw), 1)
    pieces: list[str] = []
    start = 0
    index = 0
    length = len(raw)
    while index < length:
        char = raw[index]
        if char not in _SENTENCE_PUNCT:
            index += 1
            continue
        run_end = index
        while run_end < length and raw[run_end] in _SENTENCE_PUNCT:
            run_end += 1
        run = raw[index:run_end]
        if char == ".":
            if len(run) >= 2:
                index = run_end
                continue
            previous = raw[index - 1] if index > 0 else ""
            following = raw[run_end] if run_end < length else ""
            if previous.isdigit() and (following.isdigit() or following == "%"):
                index = run_end
                continue
            if following and not following.isspace() and following not in _SENTENCE_CLOSERS:
                index = run_end
                continue
            if _preceding_dot_token(raw, index) in _SENTENCE_ABBREVIATIONS:
                index = run_end
                continue
        close_end = run_end
        while close_end < length and raw[close_end] in _SENTENCE_CLOSERS:
            close_end += 1
        next_pos = close_end
        while next_pos < length and raw[next_pos].isspace():
            next_pos += 1
        if next_pos >= length:
            index = run_end
            continue
        between = raw[close_end:next_pos]
        if not between:
            if not cjk:
                index = run_end
                continue
            if not _is_cjk_char(raw[next_pos]):
                index = run_end
                continue
        piece = raw[start:close_end].strip()
        if piece:
            pieces.append(piece)
        start = next_pos
        index = next_pos
    tail = raw[start:].strip()
    if tail:
        pieces.append(tail)
    if not pieces:
        return [raw]
    merged: list[str] = []
    separator = "" if cjk else " "
    for piece in pieces:
        if merged and _is_orphan_sentence(piece, lang):
            merged[-1] = f"{merged[-1]}{separator}{piece}"
        else:
            merged.append(piece)
    return merged


def _join_fragments(left: str, right: str, language: str) -> str:
    return stitch_boundary_seam(
        " ".join(str(left).split()),
        " ".join(str(right).split()),
        language,
    )


def _apply_punctuation(event: AsrTranscriptEvent, analysis: FragmentAnalysis) -> AsrTranscriptEvent:
    text = normalize_question_punctuation(event.text, is_question=analysis.is_question)
    if text == event.text:
        return event
    return replace(event, text=text, stable_text=text)


def _combine_events(
    pending: AsrTranscriptEvent,
    event: AsrTranscriptEvent,
    merged_text: str,
    analysis: FragmentAnalysis,
) -> AsrTranscriptEvent:
    text = normalize_question_punctuation(merged_text, is_question=analysis.is_question)
    left_weight = max(len(pending.text.strip()), 1)
    right_weight = max(len(event.text.strip()), 1)
    total_weight = left_weight + right_weight
    return replace(
        event,
        text=text,
        stable_text=text,
        unstable_text="",
        asr_latency_ms=pending.asr_latency_ms + event.asr_latency_ms,
        mean_logprob=(
            pending.mean_logprob * left_weight + event.mean_logprob * right_weight
        ) / total_weight,
        max_no_speech_prob=max(pending.max_no_speech_prob, event.max_no_speech_prob),
        rising_intonation=pending.rising_intonation or event.rising_intonation,
    )


__all__ = [
    "ANALYSIS_WINDOW_MS",
    "CLAUSE_PAUSE_FLOOR_MS",
    "CLAUSE_PAUSE_MS",
    "CONTINUATION_FADE_OUT_MS",
    "CONTINUATION_PAUSE_FLOOR_MS",
    "CONTINUATION_PAUSE_MS",
    "DEFAULT_FADE_OUT_MS",
    "DEFAULT_MAX_HOLD_S",
    "F0_MAX_HZ",
    "F0_MIN_HZ",
    "MIN_VOICED_FRAMES",
    "QUESTION_PAUSE_FLOOR_MS",
    "QUESTION_PAUSE_MS",
    "RISING_RATIO_THRESHOLD",
    "SENTENCE_PAUSE_FLOOR_MS",
    "SENTENCE_PAUSE_MS",
    "FragmentAnalysis",
    "SemanticFragmentCoalescer",
    "analyze_fragment",
    "append_prosodic_pause",
    "apply_continuation_prosody",
    "compute_boundary_pause_ms",
    "deduplicate_leading_seam",
    "detect_rising_intonation",
    "ensure_question_punctuation",
    "normalize_question_punctuation",
    "prepare_tts_prosody_text",
    "split_complete_sentences",
    "stitch_boundary_seam",
]
