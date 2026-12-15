"""Neuro-symbolic cabin-interpreting discourse engine (``ADR-010``).

A ``1.8B`` translation model sees one VAD chunk at a time, so a long sentence
cut by the ``2.08 s`` endpointing ceiling loses its syntactic glue: relative
clauses, correlative pairs (``Not only ... but also``), heavy left-branching
subjects and late contrasts (``... is a complete myth``) arrive as disconnected
mini-sentences. Cabin interpreters solve this with *anticipation* and *cohesive
glue* (Chernov, 2004; Setton & Dawrant, 2016); this module reproduces those
techniques deterministically on the CPU (``0 MB`` VRAM, well under ``1 ms``):

* :func:`clean_spoken_disfluencies` -- Gile-style compression of hesitation
  fillers (``um``, ``uh``, ``ờm``, ``那个那个``) and immediate stutters
  (``"we we need"`` -> ``"we need"``) before MT, never touching legitimate
  reduplications (``"had had"``, ``"từ từ"``, ``"umbrella"``).
* :class:`DiscourseStateTracker` -- tracks the open structural expectation of
  the previous chunk (correlative opener without its partner, heavy subject
  without its verb, ``max_duration`` cut) and expires it after a ``4.5 s``
  speaker pause so unrelated sentences are never glued together.
* :func:`apply_discourse_bridge` -- prepends one concise, natural cohesive
  connective or a zero-apology pivot cue (``"tuy nhiên, thực tế thì "``) to the
  continuation, only when the MT output does not already open with one.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from app.core.schemas import LanguageCode

_LOGGER = logging.getLogger(__name__)

DEFAULT_MAX_CONTINUITY_GAP_S: Final[float] = 4.5

BridgeKind = Literal[
    "none",
    "salami_relative",
    "salami_additive",
    "correlative_but_also",
    "correlative_contrast",
    "pivot_contrast",
    "pivot_negation",
]

_STRONG_TERMINALS: Final[frozenset[str]] = frozenset(".!?。！？")
_CLAUSE_TAILS: Final[frozenset[str]] = frozenset(",;:，；：—–-")

# --------------------------------------------------------------------------------------
# Spoken disfluency compression
# --------------------------------------------------------------------------------------

_EN_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:umm|uhh|um|uh|erm|er|ah)(?!\w)\s*,?\s*",
    re.IGNORECASE,
)
_VI_PHRASE_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)à\s+ờ(?!\w)\s*,?\s*", re.IGNORECASE
)
_VI_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:ờm|ừm|ờ|ừ)(?!\w)\s*,?\s*", re.IGNORECASE
)
_ZH_FILLER_RE: Final[re.Pattern[str]] = re.compile(r"那个那个|嗯+|呃+|唔+")
_STUTTER_RE: Final[re.Pattern[str]] = re.compile(r"\b(\w+)\s+\1\b", re.IGNORECASE)
#: Legitimate reduplications that carry meaning and must never be collapsed.
_ALLOWED_REDUPLICATIONS: Final[frozenset[str]] = frozenset(
    {"had", "that", "rất", "từ", "nhỏ", "xa", "từng"}
)
_CJK_RE: Final[re.Pattern[str]] = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_VI_DIACRITICS: Final[str] = (
    "ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợ"
    "ùúủũụừứửữựỳýỷỹỵ"
)


def _language_value(language: LanguageCode | str) -> str:
    value = language.value if isinstance(language, LanguageCode) else str(language)
    return value.strip().lower()


def _infer_language(text: str) -> str:
    """Best-effort VI/EN/ZH detection used when the caller passes ``auto``."""
    if len(_CJK_RE.findall(text)) * 2 >= max(len(text), 1):
        return "zh"
    lowered = text.casefold()
    if any(char in _VI_DIACRITICS for char in lowered):
        return "vi"
    return "en"


def _collapse_stutters(text: str) -> str:
    """Collapse immediate identical words except the allowlisted reduplications."""

    def _replace(match: re.Match[str]) -> str:
        word = match.group(1)
        if word.casefold() in _ALLOWED_REDUPLICATIONS:
            return match.group(0)
        return word

    for _ in range(3):
        collapsed = _STUTTER_RE.sub(_replace, text)
        if collapsed == text:
            return collapsed
        text = collapsed
    return text


def _tidy_spacing(text: str) -> str:
    """Repair the punctuation holes left behind by a removed filler token."""
    tidied = re.sub(r"\s+", " ", text)
    tidied = re.sub(r"\s+([,.;:!?，；：！？])", r"\1", tidied)
    tidied = re.sub(r"(?:[,;:]\s*){2,}", ", ", tidied)
    tidied = re.sub(r",\s*([.!?。！？])", r"\1", tidied)
    tidied = re.sub(r"^[,;:，；：]\s*", "", tidied)
    return tidied.strip(" \t")


def clean_spoken_disfluencies(text: str, language: LanguageCode | str) -> str:
    """Strip hesitation fillers and immediate stutters before translation.

    Only *standalone* tokens are removed, so ``"umbrella"``, ``"earth"`` and
    ``"where"`` survive intact. Legitimate reduplications (``"had had"``,
    ``"từ từ"``, ``"nhỏ nhỏ"``) are protected by an allowlist. When cleaning
    would erase the whole chunk the original text is returned unchanged -- the
    interpreter must never delete real speech.
    """
    original = str(text).strip()
    if not original:
        return original
    language_value = _language_value(language)
    if language_value not in {"vi", "en", "zh"}:
        language_value = _infer_language(original)

    cleaned = " ".join(original.split())
    if language_value == "zh":
        cleaned = _ZH_FILLER_RE.sub("", cleaned)
    elif language_value == "vi":
        cleaned = _VI_PHRASE_FILLER_RE.sub("", cleaned)
        cleaned = _VI_FILLER_RE.sub("", cleaned)
    else:
        cleaned = _EN_FILLER_RE.sub("", cleaned)
    cleaned = _tidy_spacing(cleaned)
    if language_value != "zh":
        cleaned = _tidy_spacing(_collapse_stutters(cleaned))
    return cleaned or original


# --------------------------------------------------------------------------------------
# Structural anticipation
# --------------------------------------------------------------------------------------

#: ``(expectation, opener pattern, partner tokens)`` per language.
_OPENERS: Final[dict[str, tuple[tuple[str, str, tuple[str, ...]], ...]]] = {
    "en": (
        ("but_also", r"\bnot only\b", ("but",)),
        (
            "contrast_main",
            r"^(?:although|though|even though|while)\b|\b(?:although|even though)\b",
            ("but", "however", "yet", "nevertheless"),
        ),
        ("correlative_or", r"\beither\b", ("or",)),
        ("correlative_nor", r"\bneither\b", ("nor",)),
        ("consequence", r"\b(?:if|unless)\b", ("then", "otherwise")),
        ("other_hand", r"\bon the one hand\b", ("on the other hand",)),
    ),
    "vi": (
        ("but_also", r"\bkhông chỉ\b", ("mà còn", "mà")),
        (
            "contrast_main",
            r"\b(?:mặc dù|dù rằng|dẫu rằng)\b",
            ("nhưng", "tuy nhiên", "thế nhưng"),
        ),
        ("correlative_or", r"\bhoặc\b", ("hoặc",)),
        ("consequence", r"\b(?:nếu|trừ khi)\b", ("thì",)),
        ("other_hand", r"\bmột mặt\b", ("mặt khác",)),
    ),
    "zh": (
        ("but_also", r"(?:不仅|不但)", ("而且", "还")),
        ("contrast_main", r"(?:虽然|尽管)", ("但是", "不过", "然而")),
        ("correlative_or", r"要么", ("要么",)),
        ("correlative_nor", r"既不", ("也不",)),
        ("consequence", r"(?:如果|除非)", ("那么", "就", "否则")),
        ("other_hand", r"一方面", ("另一方面",)),
    ),
}
_HEAVY_SUBJECT_MARKERS: Final[dict[str, tuple[str, ...]]] = {
    "en": ("which", "who", "whom", "whose", "submitted by", "reviewing", "that has", "that have"),
    "vi": ("mà", "được trình bởi", "đang xem xét", "vốn", "hiện đang"),
    "zh": ("的", "由", "正在", "已经"),
}
_DANGLING_WORDS: Final[frozenset[str]] = frozenset(
    {
        "and", "or", "but", "if", "whether", "that", "to", "for", "with", "because",
        "of", "in", "on", "at", "by", "from", "as", "than", "so", "the", "a", "an",
        "và", "hay", "nhưng", "nếu", "rằng", "để", "với", "của", "vì", "trong",
        "trên", "cho", "tại", "về", "theo", "là", "thì", "mà", "đang", "sẽ", "đã",
    }
)
_DANGLING_CJK: Final[frozenset[str]] = frozenset(
    {
        "的", "和", "还是", "如果", "因为", "所以", "但是", "跟", "给", "把",
        "在", "是", "就", "而", "或",
    }
)
_CONTINUATION_STARTERS: Final[tuple[str, ...]] = (
    "which", "who", "whom", "whose", "that", "submitted", "decided", "but also",
    "however", "actually", "is a", "are a", "was a", "were a", "in fact",
    "nhưng", "tuy nhiên", "mà còn", "đã quyết định", "thực tế", "và",
    "但是", "而且", "不过", "实际上", "因此",
)
_CONTRAST_PIVOTS: Final[tuple[str, ...]] = (
    "however", "actually", "in fact", "contrary to", "on the contrary",
    "nhưng thực tế", "tuy nhiên", "thực tế thì", "但是", "实际上", "不过",
)
_NEGATION_PIVOTS: Final[tuple[str, ...]] = (
    "is a complete myth", "is a myth", "not at all", "is simply not true",
    "hoàn toàn không phải", "không hề đúng", "chỉ là lầm tưởng",
    "恰恰相反", "完全不是", "纯属谣言",
)
_NEGATION_TOKENS: Final[tuple[str, ...]] = (
    "not", "never", "no", "n't", "không", "chưa", "chẳng", "不", "没", "未", "别",
)


def _ends_with_dangling(text: str, language: str) -> bool:
    lowered = text.rstrip().casefold()
    if not lowered:
        return False
    if language == "zh":
        return any(lowered.endswith(token) for token in _DANGLING_CJK)
    last = lowered.split()[-1].strip(".,;:!?，；：！？\"'”’»)(")
    return last in _DANGLING_WORDS


def _contains_token(text: str, token: str, language: str) -> bool:
    """Whether ``token`` appears as a real token (word-bounded outside Chinese)."""
    if language == "zh" or _CJK_RE.search(token):
        return token in text
    return re.search(rf"(?<!\w){re.escape(token)}(?!\w)", text) is not None


def _detect_open_expectation(text: str, language: str) -> str | None:
    """Return the still-open correlative expectation of ``text``, if any."""
    lowered = text.casefold()
    for expectation, pattern, partners in _OPENERS.get(language, ()):
        if re.search(pattern, lowered) is None:
            continue
        if any(_contains_token(lowered, partner, language) for partner in partners):
            return None
        return expectation
    return None


def _looks_like_heavy_subject(text: str, language: str, commit_reason: str) -> bool:
    """A long pre-verbal noun phrase/relative clause that still needs its verb."""
    stripped = text.rstrip()
    if not stripped or stripped[-1] in _STRONG_TERMINALS:
        return False
    long_enough = (
        len(_CJK_RE.findall(stripped)) >= 8
        if language == "zh"
        else len(stripped.split()) >= 5
    )
    if not long_enough:
        return False
    lowered = stripped.casefold()
    has_modifier = any(marker in lowered for marker in _HEAVY_SUBJECT_MARKERS.get(language, ()))
    dangling_tail = stripped[-1] in _CLAUSE_TAILS or _ends_with_dangling(stripped, language)
    return has_modifier or dangling_tail


def _is_affirmative(text: str) -> bool:
    lowered = text.casefold().replace("not only", "").replace("không chỉ", "")
    if "n't" in lowered:
        return False
    return not any(
        _contains_token(lowered, token, "en")
        for token in _NEGATION_TOKENS
        if token != "n't"
    )


def _starts_continuation(text: str, language: str) -> bool:
    """Whether a chunk opens like the continuation of an unfinished thought."""
    stripped = text.lstrip()
    if not stripped:
        return False
    lowered = stripped.casefold()
    if language != "zh" and stripped[0].islower():
        first_word = lowered.split()[0].strip(".,;:!?，；：！？\"'”’")
        if first_word in _DANGLING_WORDS:
            return True
    return any(lowered.startswith(starter) for starter in _CONTINUATION_STARTERS)


@dataclass(frozen=True, slots=True)
class DiscourseDecision:
    """Discourse verdict for one ASR chunk, consumed by MT, TTS and prosody."""

    cleaned_source: str
    is_continuation_from_previous: bool
    is_continuation_open: bool
    open_expectation: str | None
    bridge_kind: BridgeKind
    preserve_context: bool


_EXPECTATION_BRIDGES: Final[dict[str, BridgeKind]] = {
    "but_also": "correlative_but_also",
    "contrast_main": "correlative_contrast",
    "correlative_or": "salami_additive",
    "correlative_nor": "salami_additive",
    "consequence": "salami_relative",
    "other_hand": "correlative_contrast",
    "heavy_subject": "salami_relative",
    "unfinished_clause": "salami_additive",
}


class DiscourseStateTracker:
    """Track the open structural expectation across consecutive VAD chunks.

    The state expires after ``max_continuity_gap_s`` (``4.5 s``) of silence so a
    later unrelated sentence is never glued to an old fragment, and
    :meth:`reset` runs on session start/stop and barge-in cancel.
    """

    def __init__(
        self,
        *,
        max_continuity_gap_s: float = DEFAULT_MAX_CONTINUITY_GAP_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_continuity_gap_s <= 0.0:
            raise ValueError(
                f"max_continuity_gap_s must be positive, got {max_continuity_gap_s!r}"
            )
        self.max_continuity_gap_s = float(max_continuity_gap_s)
        self._clock = clock
        self._open_expectation: str | None = None
        self._last_turn_was_open = False
        self._last_turn_affirmative = False
        self._last_emit_s = 0.0

    @property
    def open_expectation(self) -> str | None:
        """The expectation still waiting for its partner (``None`` when idle)."""
        return self._open_expectation

    def reset(self) -> None:
        """Forget every open expectation (session start/stop, barge-in)."""
        self._open_expectation = None
        self._last_turn_was_open = False
        self._last_turn_affirmative = False
        self._last_emit_s = 0.0

    def observe_source(
        self,
        text: str,
        source_lang: LanguageCode | str,
        *,
        commit_reason: str = "silence",
        now_s: float | None = None,
    ) -> DiscourseDecision:
        """Classify one chunk and advance the cross-chunk discourse state."""
        language = _language_value(source_lang)
        if language not in {"vi", "en", "zh"}:
            language = _infer_language(str(text))
        now = self._clock() if now_s is None else float(now_s)

        if self._last_emit_s > 0.0 and (now - self._last_emit_s) > self.max_continuity_gap_s:
            _LOGGER.debug(
                "Discourse state expired after %.2f s gap", now - self._last_emit_s
            )
            self._open_expectation = None
            self._last_turn_was_open = False
            self._last_turn_affirmative = False

        cleaned = clean_spoken_disfluencies(text, language)
        stripped = cleaned.rstrip()
        if not stripped:
            return DiscourseDecision("", False, False, None, "none", False)

        lowered = stripped.casefold()
        previous_open = self._last_turn_was_open
        previous_affirmative = self._last_turn_affirmative
        previous_expectation = self._open_expectation
        continuation = previous_open or _starts_continuation(stripped, language)

        bridge: BridgeKind = "none"
        negation_pivot = any(marker in lowered for marker in _NEGATION_PIVOTS)
        contrast_pivot = any(marker in lowered for marker in _CONTRAST_PIVOTS)
        expectation_bridge: BridgeKind | None = None
        if continuation and previous_expectation is not None:
            expectation_bridge = _EXPECTATION_BRIDGES.get(
                previous_expectation, "salami_additive"
            )
        correlative_satisfied = previous_expectation in {
            "but_also",
            "contrast_main",
            "correlative_or",
            "correlative_nor",
            "other_hand",
        }
        if negation_pivot and (previous_affirmative or previous_open):
            bridge = "pivot_negation"
        elif expectation_bridge is not None and correlative_satisfied:
            bridge = expectation_bridge
        elif contrast_pivot and (previous_affirmative or previous_open):
            bridge = "pivot_contrast"
        elif expectation_bridge is not None:
            bridge = expectation_bridge
        elif continuation:
            bridge = "salami_additive"

        open_expectation = self._classify_open_expectation(
            stripped, language, commit_reason
        )
        is_open = open_expectation is not None

        self._open_expectation = open_expectation
        self._last_turn_was_open = is_open
        self._last_turn_affirmative = _is_affirmative(stripped)
        self._last_emit_s = now

        return DiscourseDecision(
            cleaned_source=cleaned,
            is_continuation_from_previous=continuation,
            is_continuation_open=is_open,
            open_expectation=open_expectation,
            bridge_kind=bridge,
            preserve_context=continuation,
        )

    @staticmethod
    def _classify_open_expectation(
        text: str, language: str, commit_reason: str
    ) -> str | None:
        """Whether *this* chunk is still unfinished and what it anticipates."""
        if not text or text[-1] in _STRONG_TERMINALS:
            return None
        expectation = _detect_open_expectation(text, language)
        if expectation is not None:
            return expectation
        if _looks_like_heavy_subject(text, language, commit_reason):
            return "heavy_subject"
        if text[-1] in _CLAUSE_TAILS or _ends_with_dangling(text, language):
            return "unfinished_clause"
        if str(commit_reason).strip().lower() == "max_duration":
            return "unfinished_clause"
        return None


# --------------------------------------------------------------------------------------
# Cohesive glue & seamless pivoting
# --------------------------------------------------------------------------------------

_BRIDGES: Final[dict[str, dict[str, str]]] = {
    "salami_relative": {
        "vi": "và trên cơ sở đó, ",
        "en": "and accordingly, ",
        "zh": "据此，",
    },
    "salami_additive": {"vi": "và ", "en": "and ", "zh": "并且"},
    "correlative_but_also": {"vi": "mà còn ", "en": "but also ", "zh": "而且"},
    "correlative_contrast": {"vi": "tuy nhiên, ", "en": "however, ", "zh": "但是，"},
    "pivot_contrast": {"vi": "tuy nhiên, ", "en": "however, ", "zh": "不过，"},
    "pivot_negation": {
        "vi": "tuy nhiên, thực tế thì ",
        "en": "however, in reality, ",
        "zh": "不过实际上，",
    },
}
_LEADING_CONNECTIVES: Final[dict[str, tuple[str, ...]]] = {
    "vi": (
        "và", "tuy nhiên", "nhưng", "thế nhưng", "mà còn", "đồng thời", "do đó",
        "trên cơ sở đó", "thực tế", "ngoài ra", "vì vậy",
    ),
    "en": (
        "and", "however", "but", "actually", "therefore", "while", "not only",
        "but also", "in fact", "moreover", "so",
    ),
    "zh": ("而且", "但是", "不过", "同时", "因此", "实际上", "并且", "然而", "所以", "此外"),
}
#: Sentence-initial words that may safely be lowercased after a bridge.
_LOWERCASE_STARTERS: Final[frozenset[str]] = frozenset(
    {
        "the", "a", "an", "this", "that", "these", "those", "we", "they", "it", "he",
        "she", "i", "our", "my", "their", "you", "there", "some", "many", "most",
        "chúng", "họ", "nó", "cô", "ông", "anh", "chị", "em", "đây", "đó",
        "đã", "đang", "sẽ", "vẫn", "cũng", "rồi",
        "những", "các", "một",
        "我们", "他们", "她们", "这", "那", "它", "大家",
    }
)


def _already_bridged(text: str, target_lang: str) -> bool:
    lowered = text.lstrip().casefold()
    if not lowered:
        return False
    for token in _LEADING_CONNECTIVES.get(target_lang, ()):
        if target_lang == "zh":
            if lowered.startswith(token):
                return True
        elif re.match(rf"^{re.escape(token)}(?:\b|，|,)", lowered) is not None:
            return True
    return False


def _lower_first_letter(text: str) -> str:
    """Lowercase a common sentence-initial word, preserving proper nouns."""
    if not text or not text[0].isupper():
        return text
    first_word = text.split(maxsplit=1)[0]
    core = first_word.strip(".,;:!?，；：！？")
    if core.casefold() in _LOWERCASE_STARTERS:
        return text[0].lower() + text[1:]
    return text


def apply_discourse_bridge(
    translated_text: str,
    decision: DiscourseDecision,
    target_lang: LanguageCode | str,
) -> str:
    """Prepend one concise cohesive bridge or zero-apology pivot cue.

    The bridge is skipped when the MT output already opens with an equivalent
    connective (never double-glue), and no apology phrase is ever produced.
    """
    if decision.bridge_kind == "none" or not translated_text.strip():
        return translated_text
    language = _language_value(target_lang)
    if language not in _BRIDGES["salami_additive"]:
        return translated_text
    if _already_bridged(translated_text, language):
        return translated_text
    bridge = _BRIDGES[decision.bridge_kind][language]
    return bridge + _lower_first_letter(translated_text.lstrip())


__all__ = [
    "DEFAULT_MAX_CONTINUITY_GAP_S",
    "BridgeKind",
    "DiscourseDecision",
    "DiscourseStateTracker",
    "apply_discourse_bridge",
    "clean_spoken_disfluencies",
]
