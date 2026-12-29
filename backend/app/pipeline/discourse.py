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
* :func:`apply_discourse_bridge` -- prepends one concise (1-3 syllable),
  natural cohesive connective or a zero-apology pivot cue (``"nhưng thực tế "``)
  to the continuation, only when the MT output does not already open with one.
  Ordinary continuations receive **zero** added glue (``ADR-011``).
* :func:`strip_context_replay` -- deterministic anti-replay filter removing a
  leading overlap copied from the previous spoken turn on medium continuations.
* :func:`condense_spoken_translation` -- deterministic, meaning-preserving
  spoken lexical economy map for VI/EN/ZH applied before TTS and ``FINAL_MT``.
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
_JA_FILLER_RE: Final[re.Pattern[str]] = re.compile(r"えーと|えっと|あのー|あのう|そのー|うーん")
_KO_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:음|어|그|저기)(?!\w)\s*,?\s*"
)
_FR_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:euh|heu|ben|bah)(?!\w)\s*,?\s*", re.IGNORECASE
)
_DE_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:äh|ähm|öh)(?!\w)\s*,?\s*", re.IGNORECASE
)
_ES_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:eh|emm)(?!\w)\s*,?\s*", re.IGNORECASE
)
_IT_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:ehm|ehh|cioè)(?!\w)\s*,?\s*", re.IGNORECASE
)
_RU_FILLER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:эм|ээ|ну)(?!\w)\s*,?\s*", re.IGNORECASE
)
_FILLER_PATTERNS: Final[dict[str, tuple[re.Pattern[str], ...]]] = {
    "zh": (_ZH_FILLER_RE,),
    "ja": (_JA_FILLER_RE,),
    "ko": (_KO_FILLER_RE,),
    "vi": (_VI_PHRASE_FILLER_RE, _VI_FILLER_RE),
    "en": (_EN_FILLER_RE,),
    "fr": (_FR_FILLER_RE,),
    "de": (_DE_FILLER_RE,),
    "es": (_ES_FILLER_RE,),
    "it": (_IT_FILLER_RE,),
    "ru": (_RU_FILLER_RE,),
}
_SUPPORTED_DISCOURSE_LANGS: Final[frozenset[str]] = frozenset(_FILLER_PATTERNS)
_CHAR_BASED_LANGS: Final[frozenset[str]] = frozenset({"zh", "ja"})
_STUTTER_RE: Final[re.Pattern[str]] = re.compile(r"\b(\w+)\s+\1\b", re.IGNORECASE)
#: Legitimate reduplications that carry meaning and must never be collapsed.
_ALLOWED_REDUPLICATIONS: Final[frozenset[str]] = frozenset(
    {"had", "that", "rất", "từ", "nhỏ", "xa", "từng"}
)
_CJK_RE: Final[re.Pattern[str]] = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
)
_VI_DIACRITICS: Final[str] = (
    "ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợ"
    "ùúủũụừứửữựỳýỷỹỵ"
)


def _language_value(language: LanguageCode | str) -> str:
    value = language.value if isinstance(language, LanguageCode) else str(language)
    return value.strip().lower()


def _infer_language(text: str) -> str:
    """Best-effort world-language detection used when the caller passes ``auto``."""
    if any(0x3040 <= ord(char) <= 0x30FF for char in text):
        return "ja"
    if any(0xAC00 <= ord(char) <= 0xD7AF for char in text):
        return "ko"
    if any(0x0400 <= ord(char) <= 0x04FF for char in text):
        return "ru"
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
    if language_value not in _SUPPORTED_DISCOURSE_LANGS:
        language_value = _infer_language(original)

    cleaned = " ".join(original.split())
    for pattern in _FILLER_PATTERNS.get(language_value, (_EN_FILLER_RE,)):
        cleaned = pattern.sub("", cleaned)
    cleaned = _tidy_spacing(cleaned)
    if language_value not in _CHAR_BASED_LANGS:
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
    "ja": (
        ("but_also", r"ただ", ("だけ", "も")),
        ("contrast_main", r"(?:けれど|けれども|のに)", ("しかし", "でも")),
        ("consequence", r"(?:もし|なら)", ("なら", "ならば")),
    ),
    "ko": (
        ("contrast_main", r"(?:비록|지만)", ("하지만", "그러나")),
        ("consequence", r"(?:만약|면)", ("그러면", "면")),
    ),
    "fr": (
        ("but_also", r"\bnon seulement\b", ("mais",)),
        ("contrast_main", r"\b(?:bien que|quoique|même si)\b", ("mais", "cependant")),
        ("correlative_or", r"\bsoit\b", ("ou",)),
        ("consequence", r"\b(?:si|à moins que)\b", ("alors", "sinon")),
    ),
    "de": (
        ("but_also", r"\bnicht nur\b", ("sondern",)),
        ("contrast_main", r"\b(?:obwohl|obgleich|wenn auch)\b", ("aber", "jedoch")),
        ("correlative_or", r"\bentweder\b", ("oder",)),
        ("consequence", r"\b(?:wenn|falls)\b", ("dann", "sonst")),
    ),
    "es": (
        ("but_also", r"\bno solo\b", ("sino",)),
        ("contrast_main", r"\b(?:aunque|a pesar de que)\b", ("pero", "sin embargo")),
        ("correlative_or", r"\bo\b", ("o",)),
        ("consequence", r"\b(?:si|a menos que)\b", ("entonces", "de lo contrario")),
    ),
    "it": (
        ("but_also", r"\bnon solo\b", ("ma",)),
        ("contrast_main", r"\b(?:sebbene|benché|anche se)\b", ("ma", "tuttavia")),
        ("correlative_or", r"\bo\b", ("o",)),
        ("consequence", r"\b(?:se|a meno que)\b", ("allora", "altrimenti")),
    ),
    "ru": (
        ("but_also", r"\bне только\b", ("но",)),
        ("contrast_main", r"\b(?:хотя|несмотря на)\b", ("но", "однако")),
        ("consequence", r"\b(?:если|пока)\b", ("то", "иначе")),
    ),
}
_HEAVY_SUBJECT_MARKERS: Final[dict[str, tuple[str, ...]]] = {
    "en": ("which", "who", "whom", "whose", "submitted by", "reviewing", "that has", "that have"),
    "vi": ("mà", "được trình bởi", "đang xem xét", "vốn", "hiện đang"),
    "zh": ("的", "由", "正在", "已经"),
    "ja": ("の", "によって", "されている", "ている"),
    "ko": ("의", "에 의해", "하는", "있는"),
    "fr": ("qui", "que", "dont", "lequel", "laquelle"),
    "de": ("der", "die", "das", "welcher", "welche"),
    "es": ("que", "quien", "cual", "cuyo"),
    "it": ("che", "cui", "quale", "quale"),
    "ru": ("который", "которая", "которое", "которые"),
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
_DANGLING_JA_DISCOURSE: Final[frozenset[str]] = frozenset(
    {
        "の", "を", "に", "が", "は", "で", "と", "も", "へ", "や", "から", "まで",
        "けど", "ので", "のに", "て", "ば", "たら",
    }
)
_DANGLING_WORLD_WORDS: Final[frozenset[str]] = frozenset(
    {
        # ko
        "은", "는", "이", "가", "을", "를", "에", "에서", "으로", "로", "와",
        "과", "하고", "그리고", "하지만", "그런데", "그래서", "때문에",
        # fr
        "le", "la", "les", "de", "du", "des", "à", "au", "aux", "et", "ou",
        "mais", "que", "qui", "pour", "avec", "dans", "sur", "parce", "si",
        "comme", "sans", "chez", "vers",
        # de
        "der", "die", "das", "den", "dem", "ein", "eine", "einen", "und", "oder",
        "aber", "dass", "weil", "wenn", "mit", "für", "von", "zu", "auf", "in",
        "an", "bei", "nach", "über", "unter", "vor", "als", "wie",
        # es
        "el", "los", "las", "un", "una", "unos", "unas", "del", "al", "y", "o",
        "pero", "porque", "con", "para", "por", "en", "sobre", "entre",
        # it
        "il", "lo", "gli", "di", "della", "e", "ma", "che", "perché", "se",
        "tra", "fra",
        # ru
        "и", "или", "но", "что", "чтобы", "если", "потому", "как", "с", "со",
        "для", "в", "во", "на", "по", "о", "об", "при", "из", "от", "до", "за",
        "под", "над", "к", "ко", "чем",
    }
)
_CONTINUATION_STARTERS: Final[tuple[str, ...]] = (
    "which", "who", "whom", "whose", "that", "submitted", "decided", "but also",
    "however", "actually", "is a", "are a", "was a", "were a", "in fact",
    "nhưng", "tuy nhiên", "mà còn", "đã quyết định", "thực tế", "và",
    "但是", "而且", "不过", "实际上", "因此",
    "しかし", "そして", "だから", "그리고", "하지만", "그런데", "그래서",
    "mais", "cependant", "et", "aber", "jedoch", "und", "pero", "sin embargo",
    "y", "tuttavia", "e", "однако", "но", "и",
)
_CONTRAST_PIVOTS: Final[tuple[str, ...]] = (
    "however", "actually", "in fact", "contrary to", "on the contrary",
    "nhưng thực tế", "tuy nhiên", "thực tế thì", "但是", "实际上", "不过",
    "しかし", "実は", "하지만", "사실", "cependant", "en fait", "jedoch",
    "tatsächlich", "sin embargo", "en realidad", "tuttavia", "in realtà",
    "однако", "на самом деле",
)
_NEGATION_PIVOTS: Final[tuple[str, ...]] = (
    "is a complete myth", "is a myth", "not at all", "is simply not true",
    "hoàn toàn không phải", "không hề đúng", "chỉ là lầm tưởng",
    "恰恰相反", "完全不是", "纯属谣言",
    "完全是誤り", "まったく違います", "전혀 아닙니다", "ce n'est pas vrai",
    "überhaupt nicht wahr", "no es cierto", "non è vero", "это неправда",
)
_NEGATION_TOKENS: Final[tuple[str, ...]] = (
    "not", "never", "no", "n't", "không", "chưa", "chẳng", "不", "没", "未", "别",
    "ない", "ません", "아니", "않", "pas", "ne", "nicht", "kein", "no", "non",
    "не", "нет",
)
#: ``ADR-011``: a true relative clause (``which``/``who``) is required before
#: ``salami_relative`` may glue its predicate; bare NP complements get no glue.
_RELATIVE_CLAUSE_PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    "en": re.compile(r"\b(?:which|who|whom|whose)\b", re.IGNORECASE),
    "vi": re.compile(r"\b(?:mà|vốn)\b", re.IGNORECASE),
    "zh": re.compile(r"的"),
    "ja": re.compile(r"の"),
    "ko": re.compile(r"의"),
    "fr": re.compile(r"\b(?:qui|que|dont)\b", re.IGNORECASE),
    "de": re.compile(r"\b(?:der|die|das|welcher|welche)\b", re.IGNORECASE),
    "es": re.compile(r"\b(?:que|quien|cual)\b", re.IGNORECASE),
    "it": re.compile(r"\b(?:che|cui|quale)\b", re.IGNORECASE),
    "ru": re.compile(r"\b(?:который|которая|которое|которые)\b", re.IGNORECASE),
}
_EN_FINITE_STARTERS: Final[frozenset[str]] = frozenset(
    {
        "is", "are", "was", "were", "am", "has", "have", "had", "do", "does",
        "did", "will", "would", "can", "could", "shall", "should", "may", "might",
        "must", "decided", "went", "came", "made", "took", "gave", "saw", "got",
        "ran", "won", "cut", "put", "set", "let", "met", "paid", "said", "told",
        "became", "began", "broke", "brought", "built", "bought", "caught", "chose",
        "drove", "fell", "felt", "found", "flew", "forgot", "grew", "heard", "held",
        "kept", "knew", "left", "lost", "meant", "sent", "showed", "slept", "spoke",
        "spent", "stood", "taught", "thought", "understood", "woke", "wrote",
    }
)


def _has_relative_clause(text: str, language: str) -> bool:
    """Whether ``text`` contains a true relative clause marker (``which``/``who``)."""
    pattern = _RELATIVE_CLAUSE_PATTERNS.get(language)
    return bool(pattern is not None and pattern.search(text))


def _looks_like_finite_predicate(text: str, language: str) -> bool:
    """Best-effort check that a continuation opens with a finite verb/predicate."""
    stripped = text.strip()
    if not stripped:
        return False
    if language in _CHAR_BASED_LANGS:
        if language == "ja":
            return not any(
                stripped.startswith(token) for token in ("しかし", "そして", "だから")
            )
        return not any(
            stripped.startswith(token) for token in ("而且", "但是", "不过", "同时", "因此")
        )
    first = re.split(r"\s+", stripped, maxsplit=1)[0].strip(".,;:!?，；：！？\"'”’").casefold()
    if not first:
        return False
    if language == "vi":
        return not any(
            first == token
            for token in ("và", "nhưng", "tuy", "hoặc", "hay", "bởi", "vì", "nếu", "để")
        )
    if language == "en":
        return first in _EN_FINITE_STARTERS or first.endswith("ed")
    # World languages: an opening word that is a known connector is not a predicate.
    connector_words = {
        "fr": {"mais", "et", "ou", "cependant", "donc", "alors"},
        "de": {"aber", "und", "oder", "jedoch", "also", "dann"},
        "es": {"pero", "y", "o", "sin", "entonces", "así"},
        "it": {"ma", "e", "o", "tuttavia", "quindi", "allora"},
        "ru": {"но", "и", "или", "однако", "тогда", "поэтому"},
        "ko": {"하지만", "그리고", "그런데", "그래서"},
    }
    if language in connector_words:
        return first not in connector_words[language]
    return True


def _ends_with_dangling(text: str, language: str) -> bool:
    lowered = text.rstrip().casefold()
    if not lowered:
        return False
    if language == "ja":
        return any(lowered.endswith(token) for token in _DANGLING_JA_DISCOURSE)
    if language == "zh" or (language not in _SUPPORTED_DISCOURSE_LANGS and _CJK_RE.search(lowered)):
        return any(lowered.endswith(token) for token in _DANGLING_CJK)
    last = lowered.split()[-1].strip(".,;:!?，；：！？\"'”’»)(")
    return last in _DANGLING_WORDS or last in _DANGLING_WORLD_WORDS


def _contains_token(text: str, token: str, language: str) -> bool:
    """Whether ``token`` appears as a real token (word-bounded outside CJK/Kana)."""
    if language in _CHAR_BASED_LANGS or _CJK_RE.search(token):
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
        if language in _CHAR_BASED_LANGS
        else len(stripped.split()) >= 5
    )
    if not long_enough:
        return False
    lowered = stripped.casefold()
    has_modifier = any(marker in lowered for marker in _HEAVY_SUBJECT_MARKERS.get(language, ()))
    dangling_tail = stripped[-1] in _CLAUSE_TAILS or _ends_with_dangling(stripped, language)
    return has_modifier or dangling_tail


_EMBEDDED_WH_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:however|exactly|whether|that|know|understand)\b.*\b(?:how|what|why|when|where|who|which)\b",
    re.IGNORECASE,
)
_BARE_SUBJECT_STARTERS: Final[frozenset[str]] = frozenset(
    {
        "the", "this", "that", "these", "those", "my", "our", "your", "their",
        "his", "her", "its", "a", "an",
    }
)
_AUXILIARY_WORDS: Final[frozenset[str]] = frozenset(
    {
        "is", "are", "was", "were", "am", "has", "have", "had", "do", "does",
        "did", "will", "can", "could", "should", "would", "may", "might", "must",
    }
)


def _ends_with_embedded_wh_clause(text: str, language: str) -> bool:
    """An unpunctuated English embedded WH-clause (``... exactly how salt performs``)."""
    if language != "en" or text[-1] in _STRONG_TERMINALS:
        return False
    return _EMBEDDED_WH_RE.search(text) is not None


def _looks_like_bare_subject_phrase(text: str) -> bool:
    """A short unpunctuated NP chunk like ``"These transformations"`` awaiting a predicate."""
    if text[-1] in _STRONG_TERMINALS:
        return False
    words = [word.strip(".,;:!?，；：！？\"'”’").casefold() for word in text.split()]
    if not words or len(words) < 2 or len(words) > 5:
        return False
    if any(word in _AUXILIARY_WORDS for word in words[1:]):
        return False
    return words[0] in _BARE_SUBJECT_STARTERS or words[0].endswith("s")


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
    if language not in _CHAR_BASED_LANGS and stripped[0].islower():
        first_word = lowered.split()[0].strip(".,;:!?，；：！？\"'”’")
        if first_word in _DANGLING_WORDS or first_word in _DANGLING_WORLD_WORDS:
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
    "correlative_or": "none",
    "correlative_nor": "none",
    "consequence": "salami_relative",
    "other_hand": "correlative_contrast",
    "heavy_subject": "salami_relative",
    "unfinished_clause": "none",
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
        self._last_had_relative_clause = False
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
        self._last_had_relative_clause = False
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
        if language not in _SUPPORTED_DISCOURSE_LANGS:
            language = _infer_language(str(text))
        now = self._clock() if now_s is None else float(now_s)

        if self._last_emit_s > 0.0 and (now - self._last_emit_s) > self.max_continuity_gap_s:
            _LOGGER.debug(
                "Discourse state expired after %.2f s gap", now - self._last_emit_s
            )
            self._open_expectation = None
            self._last_turn_was_open = False
            self._last_turn_affirmative = False
            self._last_had_relative_clause = False

        cleaned = clean_spoken_disfluencies(text, language)
        stripped = cleaned.rstrip()
        if not stripped:
            return DiscourseDecision("", False, False, None, "none", False)

        lowered = stripped.casefold()
        previous_open = self._last_turn_was_open
        previous_affirmative = self._last_turn_affirmative
        previous_expectation = self._open_expectation
        previous_had_relative = self._last_had_relative_clause
        continuation = previous_open or _starts_continuation(stripped, language)

        bridge: BridgeKind = "none"
        negation_pivot = any(marker in lowered for marker in _NEGATION_PIVOTS)
        contrast_pivot = any(marker in lowered for marker in _CONTRAST_PIVOTS)
        expectation_bridge: BridgeKind | None = None
        if continuation and previous_expectation is not None:
            if previous_expectation == "heavy_subject":
                expectation_bridge = (
                    "salami_relative"
                    if previous_had_relative
                    and _looks_like_finite_predicate(stripped, language)
                    else "none"
                )
            else:
                expectation_bridge = _EXPECTATION_BRIDGES.get(
                    previous_expectation, "none"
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
        elif (
            expectation_bridge is not None
            and expectation_bridge != "none"
            and correlative_satisfied
        ):
            bridge = expectation_bridge
        elif contrast_pivot and (previous_affirmative or previous_open):
            bridge = "pivot_contrast"
        elif expectation_bridge is not None and expectation_bridge != "none":
            bridge = expectation_bridge
        else:
            # ``ADR-011``: ordinary/direct continuations get ZERO added glue;
            # Prosodic Suspension (continuation comma + 75 ms breath) carries them.
            bridge = "none"

        open_expectation = self._classify_open_expectation(
            stripped, language, commit_reason
        )
        is_open = open_expectation is not None

        self._open_expectation = open_expectation
        self._last_turn_was_open = is_open
        self._last_turn_affirmative = _is_affirmative(stripped)
        self._last_had_relative_clause = _has_relative_clause(stripped, language)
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
        if _ends_with_embedded_wh_clause(text, language):
            return "unfinished_clause"
        if language == "en" and len(text.split()) <= 5 and _looks_like_bare_subject_phrase(text):
            return "unfinished_clause"
        return None


# --------------------------------------------------------------------------------------
# Cohesive glue & seamless pivoting
# --------------------------------------------------------------------------------------

_BRIDGES: Final[dict[str, dict[str, str]]] = {
    "salami_relative": {
        "vi": "nên ",
        "en": "so ",
        "zh": "因此",
        "ja": "なので、",
        "ko": "그래서 ",
        "fr": "donc ",
        "de": "also ",
        "es": "así que ",
        "it": "quindi ",
        "ru": "поэтому ",
    },
    "salami_additive": {
        "vi": "", "en": "", "zh": "", "ja": "", "ko": "", "fr": "", "de": "",
        "es": "", "it": "", "ru": "",
    },
    "correlative_but_also": {
        "vi": "mà còn ", "en": "but also ", "zh": "而且", "ja": "しかも、",
        "ko": "게다가 ", "fr": "mais aussi ", "de": "sondern auch ",
        "es": "sino también ", "it": "ma anche ", "ru": "но и ",
    },
    "correlative_contrast": {
        "vi": "nhưng ", "en": "however, ", "zh": "不过，", "ja": "しかし、",
        "ko": "하지만 ", "fr": "cependant, ", "de": "jedoch ", "es": "sin embargo, ",
        "it": "tuttavia, ", "ru": "однако ",
    },
    "pivot_contrast": {
        "vi": "nhưng ", "en": "however, ", "zh": "不过，", "ja": "しかし、",
        "ko": "하지만 ", "fr": "cependant, ", "de": "jedoch ", "es": "sin embargo, ",
        "it": "tuttavia, ", "ru": "однако ",
    },
    "pivot_negation": {
        "vi": "nhưng thực tế ",
        "en": "actually, ",
        "zh": "其实，",
        "ja": "実は、",
        "ko": "사실 ",
        "fr": "en fait, ",
        "de": "tatsächlich ",
        "es": "en realidad, ",
        "it": "in realtà, ",
        "ru": "на самом деле ",
    },
}
_LEADING_CONNECTIVES: Final[dict[str, tuple[str, ...]]] = {
    "vi": (
        "và", "tuy nhiên", "nhưng", "thế nhưng", "mà còn", "đồng thời", "do đó",
        "nên", "trên cơ sở đó", "thực tế", "ngoài ra", "vì vậy",
    ),
    "en": (
        "and", "however", "but", "actually", "therefore", "while", "not only",
        "but also", "in fact", "moreover", "so",
    ),
    "zh": ("而且", "但是", "不过", "同时", "因此", "实际上", "并且", "然而", "所以", "此外"),
    "ja": ("しかし", "そして", "だから", "なので", "実は", "また", "それに"),
    "ko": ("그리고", "하지만", "그런데", "그래서", "사실", "게다가", "또한"),
    "fr": ("et", "mais", "cependant", "donc", "en fait", "par ailleurs", "de plus"),
    "de": ("und", "aber", "jedoch", "also", "tatsächlich", "außerdem", "darüber hinaus"),
    "es": ("y", "pero", "sin embargo", "así que", "en realidad", "además", "también"),
    "it": ("e", "ma", "tuttavia", "quindi", "in realtà", "inoltre", "anche"),
    "ru": ("и", "но", "однако", "поэтому", "на самом деле", "кроме того", "также"),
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
        if target_lang in _CHAR_BASED_LANGS:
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
    if not bridge:
        return translated_text
    return bridge + _lower_first_letter(translated_text.lstrip())


# --------------------------------------------------------------------------------------
# Anti-replay continuation guard (ADR-011)
# --------------------------------------------------------------------------------------

_WORD_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
_REPLAY_STRIP_CHARS: Final[str] = " \t,;:，；：-—–。、"


def _normalized_word(token: str) -> str:
    return re.sub(r"[^\w]+", "", token.casefold())


def strip_context_replay_detail(
    translated_text: str,
    previous_translated: str | None,
    target_lang: LanguageCode | str,
) -> tuple[str, bool]:
    """Return ``(remainder, matched_overlap)`` for streaming and final replay filters.

    ``remainder`` may be empty when the whole input duplicates the previous turn
    (streaming clauses are then skipped instead of spoken twice).
    """
    if not translated_text or not previous_translated:
        return translated_text, False
    language = _language_value(target_lang)
    if language not in _SUPPORTED_DISCOURSE_LANGS:
        language = _infer_language(translated_text)

    if language in _CHAR_BASED_LANGS or (
        len(_CJK_RE.findall(translated_text)) * 2 >= max(len(translated_text), 1)
    ):
        translated_stripped = translated_text.lstrip()
        best_len = 0
        max_len = min(len(translated_stripped), len(previous_translated))
        for length in range(max_len, 5, -1):
            if translated_stripped[:length] in previous_translated:
                best_len = length
                break
        if best_len == 0:
            return translated_text, False
        remainder = translated_stripped[best_len:].lstrip(_REPLAY_STRIP_CHARS)
        return remainder, True

    new_matches = list(_WORD_TOKEN_RE.finditer(translated_text))
    new_words = [_normalized_word(match.group(0)) for match in new_matches]
    prev_matches = _WORD_TOKEN_RE.finditer(previous_translated)
    prev_words = [
        word for word in (_normalized_word(match.group(0)) for match in prev_matches) if word
    ]
    new_pairs = [(word, match) for word, match in zip(new_words, new_matches, strict=True) if word]
    if len(new_pairs) < 3 or len(prev_words) < 3:
        return translated_text, False
    new_tokens = [pair[0] for pair in new_pairs]
    best_overlap = 0
    max_overlap = min(len(new_tokens), len(prev_words))
    for length in range(max_overlap, 2, -1):
        prefix = new_tokens[:length]
        if any(
            prev_words[start : start + length] == prefix
            for start in range(len(prev_words) - length + 1)
        ):
            best_overlap = length
            break
    if best_overlap == 0:
        return translated_text, False
    cut_position = new_pairs[best_overlap - 1][1].end()
    remainder = translated_text[cut_position:].lstrip(_REPLAY_STRIP_CHARS)
    return remainder, True


def strip_context_replay(
    translated_text: str,
    previous_translated: str | None,
    target_lang: LanguageCode | str,
) -> str:
    """Strip a duplicated leading overlap copied from the previous spoken turn.

    ``HY-MT1.5-1.8B`` occasionally replays earlier turns at the start of a
    continuation. For Latin scripts a leading overlap of ``>= 3`` consecutive
    words from ``previous_translated`` is removed; for Chinese ``>= 6`` leading
    CJK characters are removed. When stripping would erase the entire answer,
    the original translation is returned unchanged so no speech is ever lost.
    """
    remainder, matched = strip_context_replay_detail(
        translated_text, previous_translated, target_lang
    )
    if not matched or not any(char.isalnum() for char in remainder):
        return translated_text
    return remainder


# --------------------------------------------------------------------------------------
# Spoken lexical economy (ADR-011)
# --------------------------------------------------------------------------------------

_CONDENSATIONS: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "vi": (
        ("liên quan đến việc", "về"),
        ("liên quan đến", "về"),
        ("một cách tức thời", "ngay"),
        ("tiến hành xem xét", "xem xét"),
        ("tiến hành kiểm tra", "kiểm tra"),
        ("tiến hành thảo luận", "thảo luận"),
        ("tiến hành triển khai", "triển khai"),
        ("vẫn còn là một", "vẫn là"),
        ("vẫn còn là", "vẫn là"),
        ("trì hoãn việc triển khai", "hoãn triển khai"),
        ("trì hoãn", "hoãn"),
        ("ở thời điểm hiện tại", "hiện nay"),
        ("tại thời điểm hiện tại", "hiện nay"),
        ("vào thời điểm hiện tại", "hiện nay"),
        ("trong tương lai gần", "sớm"),
        ("nhằm mục đích", "để"),
        ("có khả năng", "có thể"),
        ("thực hiện việc", "làm"),
        ("do thực tế là", "vì"),
        ("bởi vì thực tế là", "vì"),
        ("mặc dù thực tế là", "dù"),
        ("trong trường hợp mà", "nếu"),
        ("một số lượng lớn", "nhiều"),
        ("phần lớn các", "hầu hết"),
        ("đưa ra quyết định", "quyết định"),
        ("cần phải", "cần"),
        ("bắt đầu tiến hành", "bắt đầu"),
    ),
    "en": (
        ("due to the fact that", "because"),
        ("in spite of the fact that", "although"),
        ("despite the fact that", "although"),
        ("in view of the fact that", "because"),
        ("because of the fact that", "because"),
        ("at this point in time", "now"),
        ("at the present time", "now"),
        ("in order to", "to"),
        ("for the purpose of", "for"),
        ("with regard to", "about"),
        ("in relation to", "about"),
        ("have the ability to", "can"),
        ("make a decision", "decide"),
        ("take into consideration", "consider"),
        ("take into account", "consider"),
        ("a large number of", "many"),
        ("a significant number of", "many"),
        ("the majority of", "most"),
        ("in the near future", "soon"),
        ("during the course of", "during"),
        ("it is important to note that", "note that"),
        ("it is worth noting that", "note that"),
        ("at the end of the day", "ultimately"),
        ("in the process of", "currently"),
        ("in the event that", "if"),
        ("on the basis of", "from"),
        ("is able to", "can"),
        ("are able to", "can"),
        ("prior to", "before"),
        ("subsequent to", "after"),
        ("at the moment", "now"),
    ),
    "zh": (
        ("进行审查", "审查"),
        ("进行讨论", "讨论"),
        ("进行考虑", "考虑"),
        ("进行测试", "测试"),
        ("进行修改", "修改"),
        ("进行研究", "研究"),
        ("进行确认", "确认"),
        ("进行检查", "检查"),
        ("进行评估", "评估"),
        ("进行分析", "分析"),
        ("进行部署", "部署"),
        ("进行沟通", "沟通"),
        ("在此时此刻", "现在"),
        ("在目前的阶段", "目前"),
        ("由于事实上", "因为"),
        ("因为事实是", "因为"),
        ("为了能够", "为了"),
        ("仍然是一个", "仍是"),
        ("与此相关的是", "相关的是"),
        ("做出决定", "决定"),
        ("做出选择", "选择"),
        ("与此同时", "同时"),
        ("尽可能快地", "尽快"),
        ("在不久的将来", "不久后"),
        ("大量的", "许多"),
        ("继续下去", "继续"),
    ),
}
_CONDENSATION_PATTERNS: Final[dict[str, tuple[tuple[re.Pattern[str], str], ...]]] = {
    lang: tuple(
        (
            re.compile(rf"(?<!\w){re.escape(source)}(?!\w)", re.IGNORECASE),
            replacement,
        )
        for source, replacement in sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)
    )
    for lang, pairs in _CONDENSATIONS.items()
}
_CONDENSATION_CJK_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = tuple(
    (re.compile(re.escape(source)), replacement)
    for source, replacement in sorted(
        _CONDENSATIONS["zh"], key=lambda pair: len(pair[0]), reverse=True
    )
)


def condense_spoken_translation(
    text: str,
    target_lang: LanguageCode | str,
) -> str:
    """Deterministically shorten wordy written phrasing without changing meaning.

    Phrase-exact curated substitutions only (``0 MB`` VRAM, ``< 0.2 ms`` CPU),
    so numbers, punctuation and proper nouns are never touched. Capitalization
    is preserved: ``"In order to ship"`` becomes ``"To ship"``.
    """
    if not text:
        return text
    language = _language_value(target_lang)
    if language == "zh":
        result = text
        for pattern, replacement in _CONDENSATION_CJK_PATTERNS:
            result = pattern.sub(replacement, result)
        return result
    patterns = _CONDENSATION_PATTERNS.get(language)
    if not patterns:
        # World languages without curated condensation entries pass through intact.
        return text
    result = text
    for pattern, replacement in patterns:

        def _replace(match: re.Match[str], repl: str = replacement) -> str:
            original = match.group(0)
            if original[:1].isupper():
                return repl[:1].upper() + repl[1:]
            return repl

        result = pattern.sub(_replace, result)
    return re.sub(r"[ \t]{2,}", " ", result)


__all__ = [
    "DEFAULT_MAX_CONTINUITY_GAP_S",
    "BridgeKind",
    "DiscourseDecision",
    "DiscourseStateTracker",
    "apply_discourse_bridge",
    "clean_spoken_disfluencies",
    "condense_spoken_translation",
    "strip_context_replay",
    "strip_context_replay_detail",
]
