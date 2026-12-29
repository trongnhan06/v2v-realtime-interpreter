"""Context, live-glossary and clause-chunking bridges between ASR, MT and TTS.

Phase 3 already has the two ends of the translation path: :mod:`app.pipeline.asr`
emits safe final text and :mod:`app.pipeline.mt_client` streams translated
tokens. This module supplies the three pieces that sit between them:

* :class:`SlidingContextManager` keeps the last three finished turns so
  pronouns ("nó", "this service") stay consistent across a meeting without
  overflowing the ``--ctx-size 1024`` prompt window.
* :class:`MtGlossaryFormatter` stores the live glossary behind a lock, filters
  it to the current language pair, de-duplicates it and -- crucially -- moves
  every term that actually occurs in the current source sentence to the front,
  so a 30-term glossary still injects the words being spoken right now.
* :class:`StreamingClauseChunker` re-implements the ``ADR-004`` chunker used by
  the Phase 1 benchmark: punctuation or a word-safe soft boundary releases the
  first speakable clause while MT is still streaming, which is what makes the
  TTS stage overlap and keeps TTFA below the one-second SLA.
"""

from __future__ import annotations

import re
import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from app.core.schemas import GlossaryEntryDto, LanguageCode, SpeedMode

DEFAULT_MAX_CONTEXT_SENTENCES: Final[int] = 3
DEFAULT_MAX_CONTEXT_CHARS: Final[int] = 600
DEFAULT_MAX_GLOSSARY_ENTRIES: Final[int] = 12
DEFAULT_MAX_GLOSSARY_CHARS: Final[int] = 420
MAX_GLOSSARY_NOTE_CHARS: Final[int] = 40

_WORLD_LANGS: Final[tuple[str, ...]] = (
    "vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru",
)
_SUPPORTED_LANGS: Final[frozenset[str]] = frozenset(_WORLD_LANGS)
_TERMINAL_LANGS: Final[frozenset[str]] = frozenset((*_WORLD_LANGS, "auto"))
_CJK_TARGET_LANGS: Final[frozenset[str]] = frozenset({"zh", "ja"})
_PUNCTUATION_CHARS: Final[frozenset[str]] = frozenset(".,!?;:，。！？；：、")
_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
_TRUNCATION_SUFFIX: Final[str] = "..."
_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3040, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
)
#: ``ADR-012`` Pillar 1: ``ULTRA_FAST`` releases Clause 0 at 4 words / 7 CJK chars.
_LATIN_LIMITS: Final[dict[SpeedMode, tuple[int, int]]] = {
    SpeedMode.ULTRA_FAST: (3, 4),
    SpeedMode.BALANCED: (5, 10),
    SpeedMode.STABLE_2_3S: (8, 14),
}
_CJK_LIMITS: Final[dict[SpeedMode, tuple[int, int]]] = {
    SpeedMode.ULTRA_FAST: (4, 7),
    SpeedMode.BALANCED: (9, 18),
    SpeedMode.STABLE_2_3S: (14, 24),
}
#: Function words that must never dangle alone at the end of Clause 0 (``ADR-012``).
_DANGLING_FUNCTION_WORDS: Final[frozenset[str]] = frozenset(
    {
        "the",
        "a",
        "an",
        "of",
        "to",
        "for",
        "with",
        "của",
        "và",
        "các",
        "những",
    }
)

ClauseReason = Literal["punctuation", "soft_limit", "flush"]

#: Short interrogative tails that must never be spoken as a standalone truncated clause.
_BARE_QUESTION_TAILS_LATIN: Final[frozenset[str]] = frozenset(
    {
        "không",
        "chưa",
        "à",
        "nhỉ",
        "right",
        "correct",
        "đúng không",
        "phải không",
        "được không",
        "hay không",
        "or not",
        "isn't it",
        "aren't you",
        "don't you",
        "doesn't it",
        "didn't you",
    }
)
_BARE_QUESTION_TAILS_CJK: Final[frozenset[str]] = frozenset(
    {"吗", "呢", "吧", "嘛", "对吧", "是不是", "对不对", "好不好", "行不行"}
)
_BARE_QUESTION_TAILS_JA: Final[frozenset[str]] = frozenset(
    {"か", "ですか", "ますか", "かな", "かしら", "でしょうか"}
)
_BARE_QUESTION_TAILS_BY_LANG: Final[dict[str, frozenset[str]]] = {
    "ja": _BARE_QUESTION_TAILS_JA,
    "ko": frozenset({"까요", "니까", "나요", "가요", "아요", "어요", "죠"}),
    "fr": frozenset({"n'est-ce pas", "hein"}),
    "de": frozenset({"oder", "nicht wahr"}),
    "es": frozenset({"¿verdad", "verdad", "cierto"}),
    "it": frozenset({"vero", "giusto"}),
}
_TAIL_STRIP_CHARS: Final[str] = " \t\r\n.,;:!?。，；：！？…\"'”’»)]}"


def _bare_question_tails(language: str) -> frozenset[str]:
    if language == "zh":
        return _BARE_QUESTION_TAILS_CJK
    if language == "ja":
        return _BARE_QUESTION_TAILS_JA
    return _BARE_QUESTION_TAILS_LATIN | _BARE_QUESTION_TAILS_BY_LANG.get(
        language, frozenset()
    )


def _normalize_text(text: str) -> str:
    return " ".join(text.split())


def _language_value(language: LanguageCode | str) -> str:
    value = language.value if isinstance(language, LanguageCode) else str(language)
    return value.strip().lower()


def _require_language(language: LanguageCode | str, *, allowed: frozenset[str]) -> str:
    value = _language_value(language)
    if value not in allowed:
        raise ValueError(
            f"Unsupported language {language!r}; expected one of {sorted(allowed)}"
        )
    return value


def _speed_value(mode: SpeedMode | str) -> SpeedMode:
    if isinstance(mode, SpeedMode):
        return mode
    value = str(mode).strip()
    for candidate in SpeedMode:
        if value in (candidate.value, candidate.name.lower()):
            return candidate
    raise ValueError(f"Unsupported speed mode {mode!r}; expected {list(SpeedMode)}")


def _is_cjk_char(char: str) -> bool:
    codepoint = ord(char)
    return any(start <= codepoint <= end for start, end in _CJK_RANGES)


def _has_speakable_text(text: str) -> bool:
    """Whether ``text`` carries at least one letter/digit (not just punctuation)."""
    return any(char.isalnum() for char in text)


def _unit_count(text: str, language: str) -> int:
    """Speakable units: CJK/Kana characters for ``zh``/``ja``, words otherwise."""
    if language in _CJK_TARGET_LANGS:
        return sum(1 for char in text if _is_cjk_char(char))
    return len(text.split())


def _is_bare_question_tail(text: str, language: str) -> bool:
    """Whether ``text`` is only a short interrogative particle (``"không?"``, ``"吗?"``)."""
    normalized = text.strip().strip(_TAIL_STRIP_CHARS).casefold()
    if not normalized:
        return False
    return normalized in _bare_question_tails(language)


def _question_tail_start(text: str, language: str) -> int | None:
    """Character index where a trailing question-particle phrase begins."""
    stripped = text.rstrip()
    lowered = stripped.casefold()
    if not lowered:
        return None
    tails = _bare_question_tails(language)
    for tail in sorted(tails, key=len, reverse=True):
        if not lowered.endswith(tail):
            continue
        start = len(stripped) - len(tail)
        if start == 0 or language in _CJK_TARGET_LANGS:
            return start
        previous = stripped[start - 1]
        if not previous.isalnum() and previous not in "'’-":
            return start
    return None


@dataclass(frozen=True, slots=True)
class ContextTurn:
    """One finished translation turn kept as prompt context."""

    source_text: str
    translated_text: str
    source_lang: str
    target_lang: str


@dataclass(frozen=True, slots=True)
class ClauseChunk:
    """One speakable clause released before the full MT sentence is complete."""

    index: int
    text: str
    is_first: bool
    is_final: bool
    reason: ClauseReason


class SlidingContextManager:
    """Thread-safe window of the ``max_sentences`` most recent finished turns."""

    def __init__(
        self,
        max_sentences: int = DEFAULT_MAX_CONTEXT_SENTENCES,
        max_total_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
    ) -> None:
        if max_sentences < 1:
            raise ValueError(f"max_sentences must be at least 1, got {max_sentences!r}")
        if max_total_chars < 64:
            raise ValueError(f"max_total_chars must be at least 64, got {max_total_chars!r}")
        self._max_total_chars = max_total_chars
        self._lock = threading.Lock()
        self._turns: deque[ContextTurn] = deque(maxlen=max_sentences)

    def add_turn(
        self,
        source_text: str,
        translated_text: str,
        *,
        source_lang: LanguageCode | str,
        target_lang: LanguageCode | str,
    ) -> None:
        """Append one finished turn; empty source or translation is ignored."""
        source = _normalize_text(source_text)
        translated = _normalize_text(translated_text)
        if not source or not translated:
            return
        turn = ContextTurn(
            source_text=source,
            translated_text=translated,
            source_lang=_require_language(source_lang, allowed=_TERMINAL_LANGS),
            target_lang=_require_language(target_lang, allowed=_SUPPORTED_LANGS),
        )
        with self._lock:
            self._turns.append(turn)

    def format_context_block(self) -> str | None:
        """Render the most recent turns that fit in ``max_total_chars``."""
        with self._lock:
            turns = tuple(self._turns)
        if not turns:
            return None
        kept: list[str] = []
        total = 0
        for turn in reversed(turns):
            line = self._format_turn(turn)
            extra = len(line) + (1 if kept else 0)
            if total + extra <= self._max_total_chars:
                kept.append(line)
                total += extra
                continue
            if not kept:
                keep_chars = max(self._max_total_chars - len(_TRUNCATION_SUFFIX), 1)
                kept.append(line[:keep_chars] + _TRUNCATION_SUFFIX)
            break
        if not kept:
            return None
        kept.reverse()
        return "\n".join(kept)

    def turns(self) -> tuple[ContextTurn, ...]:
        """Immutable snapshot of the retained turns, oldest first."""
        with self._lock:
            return tuple(self._turns)

    def recent_turns(
        self,
        target_lang: LanguageCode | str | None = None,
        limit: int = 2,
    ) -> tuple[ContextTurn, ...]:
        """Newest finished turns, optionally only those sharing a target language.

        ``limit`` defaults to two: native ``user``/``assistant`` history stays
        tiny so ``HY-MT`` prefill (and therefore TTFT) is unaffected, and
        filtering by ``target_lang`` avoids mixing languages when the user flips
        the translation direction mid-meeting.
        """
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError(f"limit must be a positive integer, got {limit!r}")
        wanted = (
            None
            if target_lang is None
            else _require_language(target_lang, allowed=_SUPPORTED_LANGS)
        )
        with self._lock:
            turns = tuple(self._turns)
        if wanted is not None:
            turns = tuple(turn for turn in turns if turn.target_lang == wanted)
        return turns[-limit:]

    def clear(self) -> None:
        """Drop every retained turn."""
        with self._lock:
            self._turns.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._turns)

    @staticmethod
    def _format_turn(turn: ContextTurn) -> str:
        return (
            f"[{turn.source_lang}] {turn.source_text} "
            f"=> [{turn.target_lang}] {turn.translated_text}"
        )


class MtGlossaryFormatter:
    """Thread-safe live glossary that formats the terms relevant to the prompt."""

    def __init__(self, entries: Sequence[GlossaryEntryDto] = ()) -> None:
        self._lock = threading.Lock()
        self._entries: tuple[GlossaryEntryDto, ...] = tuple(entries)

    def set_entries(self, entries: Sequence[GlossaryEntryDto]) -> None:
        """Replace the whole glossary atomically."""
        with self._lock:
            self._entries = tuple(entries)

    def get_entries(self) -> list[GlossaryEntryDto]:
        """Safe copy of the current glossary entries."""
        with self._lock:
            return list(self._entries)

    def clear(self) -> None:
        """Remove every glossary entry."""
        with self._lock:
            self._entries = ()

    def matching_entries(
        self,
        *,
        source_lang: LanguageCode | str,
        target_lang: LanguageCode | str,
        source_text: str | None = None,
    ) -> list[GlossaryEntryDto]:
        """Return the de-duplicated entries relevant to this language pair.

        Terms that occur in ``source_text`` come first so a 30-term glossary still
        injects the words being spoken right now.
        """
        target = _require_language(target_lang, allowed=_SUPPORTED_LANGS)
        source = _require_language(source_lang, allowed=_TERMINAL_LANGS)
        with self._lock:
            entries = tuple(self._entries)
        matching: list[GlossaryEntryDto] = []
        seen: set[tuple[str, str]] = set()
        for entry in entries:
            if _language_value(entry.target_lang) != target:
                continue
            entry_source = _language_value(entry.source_lang)
            if source != "auto" and entry_source not in (source, "auto"):
                continue
            key = (entry.source_term.casefold(), entry.target_term.casefold())
            if key in seen:
                continue
            seen.add(key)
            matching.append(entry)
        normalized_source = (source_text or "").casefold()
        if normalized_source:
            prioritized = [
                entry
                for entry in matching
                if entry.source_term.casefold() in normalized_source
            ]
            prioritized_ids = {id(entry) for entry in prioritized}
            matching = prioritized + [
                entry for entry in matching if id(entry) not in prioritized_ids
            ]
        return matching

    def format_glossary_block(
        self,
        *,
        source_lang: LanguageCode | str,
        target_lang: LanguageCode | str,
        source_text: str | None = None,
        max_entries: int = DEFAULT_MAX_GLOSSARY_ENTRIES,
        max_chars: int = DEFAULT_MAX_GLOSSARY_CHARS,
    ) -> str | None:
        """Render matching terms, terms present in ``source_text`` first."""
        if max_entries < 1:
            raise ValueError(f"max_entries must be at least 1, got {max_entries!r}")
        if max_chars < 16:
            raise ValueError(f"max_chars must be at least 16, got {max_chars!r}")
        matching = self.matching_entries(
            source_lang=source_lang,
            target_lang=target_lang,
            source_text=source_text,
        )
        lines: list[str] = []
        total = 0
        for entry in matching:
            if len(lines) >= max_entries:
                break
            line = f"{entry.source_term} -> {entry.target_term}"
            notes = (entry.notes or "").strip()
            if notes and len(notes) <= MAX_GLOSSARY_NOTE_CHARS:
                line = f"{line} ({notes})"
            extra = len(line) + (1 if lines else 0)
            if total + extra > max_chars:
                continue
            lines.append(line)
            total += extra
        return "\n".join(lines) if lines else None


class StreamingClauseChunker:
    """Release speakable clauses from a streamed MT sentence (``ADR-004``).

    The thresholds come from the Phase 1 benchmark: ``ULTRA_FAST`` splits after
    punctuation following 3 words (5 CJK chars) or at a word-safe soft
    boundary after 6 words (10 CJK chars); ``BALANCED`` uses 5/9 and 10/18.
    Once the first clause has been released the soft limit doubles so the rest
    of the sentence is read smoothly instead of in fragments.
    """

    def __init__(
        self,
        target_lang: LanguageCode | str,
        *,
        speed_mode: SpeedMode = SpeedMode.ULTRA_FAST,
    ) -> None:
        self._target_lang = _require_language(target_lang, allowed=_SUPPORTED_LANGS)
        self._speed_mode = _speed_value(speed_mode)
        self._buffer = ""
        self._clause_index = 0

    @property
    def target_lang(self) -> str:
        """Normalized target language of the current sentence."""
        return self._target_lang

    @property
    def speed_mode(self) -> SpeedMode:
        """Active speed profile of the chunker."""
        return self._speed_mode

    def set_speed_mode(self, mode: SpeedMode | str) -> None:
        """Switch between ``ULTRA_FAST`` and ``BALANCED`` without losing the buffer."""
        self._speed_mode = _speed_value(mode)

    def reset(self) -> None:
        """Drop buffered text and restart clause indexing for a new sentence."""
        self._buffer = ""
        self._clause_index = 0

    def feed(self, token_delta: str) -> list[ClauseChunk]:
        """Accumulate an MT delta and return every clause that is now speakable."""
        if not token_delta:
            return []
        self._buffer += token_delta
        chunks: list[ClauseChunk] = []
        while True:
            split = self._find_split()
            if split is None:
                break
            cut, reason = split
            text = self._buffer[:cut].strip()
            self._buffer = self._buffer[cut:]
            if not _has_speakable_text(text):
                continue
            chunks.append(self._emit(text, reason))
        return self._merge_question_tails(chunks)

    def flush(self) -> ClauseChunk | None:
        """Release the trailing text as the final clause and reset the sentence."""
        text = self._buffer.strip()
        self._buffer = ""
        if not _has_speakable_text(text):
            self._clause_index = 0
            return None
        chunk = ClauseChunk(
            index=self._clause_index,
            text=text,
            is_first=self._clause_index == 0,
            is_final=True,
            reason="flush",
        )
        self._clause_index = 0
        return chunk

    def _emit(self, text: str, reason: ClauseReason) -> ClauseChunk:
        chunk = ClauseChunk(
            index=self._clause_index,
            text=text,
            is_first=self._clause_index == 0,
            is_final=False,
            reason=reason,
        )
        self._clause_index += 1
        return chunk

    def _merge_question_tails(self, chunks: list[ClauseChunk]) -> list[ClauseChunk]:
        """Keep a bare trailing interrogative particle with its clause (``ADR-008``).

        When one MT delta releases ``…, được không?`` as two chunks, the second is
        only ``"được không?"``; spoken alone it sounds like a truncated clause. If
        both chunks were produced by this same call, they are joined before the
        caller ever queues them for TTS.
        """
        if len(chunks) < 2:
            return chunks
        tail = chunks[-1]
        if not _is_bare_question_tail(tail.text, self._target_lang):
            return chunks
        previous = chunks[-2]
        separator = "" if self._target_lang in _CJK_TARGET_LANGS else " "
        merged = ClauseChunk(
            index=previous.index,
            text=f"{previous.text}{separator}{tail.text}",
            is_first=previous.is_first,
            is_final=False,
            reason=previous.reason,
        )
        return [*chunks[:-2], merged]

    def _drop_dangling_function_word(self, cut: int) -> int:
        """Back Clause 0's cut up so it never ends on a bare function word."""
        if self._clause_index != 0 or self._target_lang in _CJK_TARGET_LANGS:
            return cut
        if not self._buffer[cut:].strip():
            return cut
        candidate = cut
        for _ in range(4):
            end = candidate
            while end > 0 and self._buffer[end - 1].isspace():
                end -= 1
            start = end
            while start > 0 and not self._buffer[start - 1].isspace():
                start -= 1
            word = self._buffer[start:end].strip(_TAIL_STRIP_CHARS).casefold()
            if word not in _DANGLING_FUNCTION_WORDS:
                break
            trimmed = start
            while trimmed > 0 and self._buffer[trimmed - 1].isspace():
                trimmed -= 1
            if trimmed <= 0 or not _has_speakable_text(self._buffer[:trimmed]):
                break
            candidate = trimmed
        return candidate

    def _protect_soft_cut(self, cut: int, *, minimum_units: int) -> int:
        """Back a soft boundary up so no dangling function word / question tail leaks."""
        if cut <= 0 or cut >= len(self._buffer):
            return cut
        cut = self._drop_dangling_function_word(cut)
        if cut <= 0:
            return cut
        # A buffer that ends with a trailing question particle must release the
        # clause just BEFORE that particle, so the particle stays buffered to be
        # merged with its clause (``ADR-008`` / ``ADR-012`` 4-word chunks).
        stripped_buffer = self._buffer.rstrip(_TAIL_STRIP_CHARS)
        buffer_tail_start = (
            _question_tail_start(stripped_buffer, self._target_lang)
            if stripped_buffer
            else None
        )
        if (
            buffer_tail_start is not None
            and buffer_tail_start >= cut
            and _unit_count(self._buffer[:buffer_tail_start], self._target_lang)
            >= minimum_units
        ):
            return buffer_tail_start
        chunk = self._buffer[:cut]
        tail_start = _question_tail_start(chunk, self._target_lang)
        if tail_start is None or tail_start == 0:
            return cut
        if _unit_count(chunk[:tail_start], self._target_lang) < minimum_units:
            return cut
        return tail_start

    def _find_split(self) -> tuple[int, ClauseReason] | None:
        if not self._buffer.strip():
            return None
        if self._target_lang in _CJK_TARGET_LANGS:
            return self._find_cjk_split()
        return self._find_latin_split()

    def _find_latin_split(self) -> tuple[int, ClauseReason] | None:
        punctuation_min, soft_min = _LATIN_LIMITS[self._speed_mode]
        if self._clause_index >= 1:
            soft_min *= 2
        punctuation_cut: int | None = None
        for index, char in enumerate(self._buffer):
            if char not in _PUNCTUATION_CHARS:
                continue
            if char in "?？" or len(self._buffer[: index + 1].split()) >= punctuation_min:
                punctuation_cut = index + 1
                break
        soft_cut: int | None = None
        matches = list(_WORD_RE.finditer(self._buffer))
        if len(matches) >= soft_min:
            candidate = matches[soft_min - 1].end()
            if candidate < len(self._buffer):
                soft_cut = candidate
        if soft_cut is not None:
            soft_cut = self._protect_soft_cut(soft_cut, minimum_units=punctuation_min)
        if punctuation_cut is None:
            if soft_cut is None:
                return None
            return soft_cut, "soft_limit"
        if soft_cut is None or punctuation_cut <= soft_cut:
            return punctuation_cut, "punctuation"
        return soft_cut, "soft_limit"

    def _find_cjk_split(self) -> tuple[int, ClauseReason] | None:
        punctuation_min, soft_min = _CJK_LIMITS[self._speed_mode]
        if self._clause_index >= 1:
            soft_min *= 2
        punctuation_cut: int | None = None
        cjk_count = 0
        for index, char in enumerate(self._buffer):
            if _is_cjk_char(char):
                cjk_count += 1
            if char in _PUNCTUATION_CHARS and (
                char in "?？" or cjk_count >= punctuation_min
            ):
                punctuation_cut = index + 1
                break
        soft_cut: int | None = None
        cjk_positions = [index for index, char in enumerate(self._buffer) if _is_cjk_char(char)]
        if len(cjk_positions) >= soft_min:
            soft_cut = cjk_positions[soft_min - 1] + 1
        if soft_cut is not None:
            soft_cut = self._protect_soft_cut(soft_cut, minimum_units=punctuation_min)
        if punctuation_cut is None:
            if soft_cut is None:
                return None
            return soft_cut, "soft_limit"
        if soft_cut is None or punctuation_cut <= soft_cut:
            return punctuation_cut, "punctuation"
        return soft_cut, "soft_limit"


# --------------------------------------------------------------------------------------
# Session proper-noun shield (ADR-005)
# --------------------------------------------------------------------------------------

DEFAULT_MAX_PROPER_NOUNS: Final[int] = 24
_PROPER_NOUN_NOTES: Final[str] = "Proper name"
_NAME_PUNCTUATION: Final[str] = ".,;:!?()[]{}\"'“”‘’"
_LATIN_NAME_TOKEN: Final[str] = r"[^\W\d_][\w'’\-]{0,24}"
_CJK_NAME_TOKEN: Final[str] = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]{2,4}"
_EN_TRIGGER: Final[str] = r"(?i:\b(?:my name is|my name's|i am|i'm|this is|call me|meet|from)\b)"
_EN_TITLE_TRIGGER: Final[str] = (
    r"(?i:\b(?P<title>khun|mr\.?|ms\.?|mrs\.?|dr\.?))(?=\s)"
)
_VI_TRIGGER: Final[str] = (
    r"(?i:\b(?:tên tôi là|tôi tên là|mình tên là|em tên là|tôi là|anh|chị)\b)"
)
_ZH_TRIGGER: Final[str] = r"(?:我叫|我的名字是|我是)"
_LATIN_NAME_GROUP: Final[str] = (
    rf"(?P<name>{_LATIN_NAME_TOKEN}(?:\s+{_LATIN_NAME_TOKEN}){{0,2}})"
)
_EN_NAME_RE: Final[re.Pattern[str]] = re.compile(_EN_TRIGGER + r"\s+" + _LATIN_NAME_GROUP)
_EN_TITLE_RE: Final[re.Pattern[str]] = re.compile(
    _EN_TITLE_TRIGGER + r"\s+" + _LATIN_NAME_GROUP
)
_VI_NAME_RE: Final[re.Pattern[str]] = re.compile(
    _VI_TRIGGER + rf"\s+(?P<name>{_LATIN_NAME_TOKEN}(?:\s+{_LATIN_NAME_TOKEN}){{0,3}})"
)
_ZH_NAME_RE: Final[re.Pattern[str]] = re.compile(
    _ZH_TRIGGER
    + rf"\s*(?P<name>{_CJK_NAME_TOKEN}|"
    + rf"{_LATIN_NAME_TOKEN}(?:\s+{_LATIN_NAME_TOKEN}){{0,2}})"
)
_TITLE_CANONICAL: Final[dict[str, str]] = {
    "khun": "Khun",
    "mr": "Mr.",
    "ms": "Ms.",
    "mrs": "Mrs.",
    "dr": "Dr.",
}

#: Capitalized everyday words that must never be mistaken for a person's name.
_PROPER_NOUN_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "fine",
        "good",
        "great",
        "sorry",
        "happy",
        "ready",
        "here",
        "there",
        "calling",
        "working",
        "going",
        "speaking",
        "talking",
        "doing",
        "joining",
        "welcome",
        "nice",
        "glad",
        "pleased",
        "excited",
        "sure",
        "okay",
        "ok",
        "yes",
        "no",
        "the",
        "this",
        "that",
        "from",
        "with",
        "today",
        "tomorrow",
        "yesterday",
        "everyone",
        "everybody",
        "someone",
        "anyone",
        "my",
        "our",
        "your",
        "name",
        "meeting",
        "team",
        "manager",
        "engineer",
        "interpreter",
        "doctor",
        "teacher",
        "student",
        "thanks",
        "thank",
        "hello",
        "hi",
        "hey",
        "english",
        "vietnamese",
        "chinese",
        "thai",
        "japanese",
        "korean",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    }
)

#: Common Chinese nouns/roles that would otherwise follow ``我是`` as a false name.
_PROPER_NOUN_CJK_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "学生",
        "老师",
        "医生",
        "工程师",
        "经理",
        "同事",
        "朋友",
        "大家",
        "今天",
        "明天",
        "昨天",
        "这里",
        "那里",
        "中国",
        "越南",
        "美国",
        "英国",
        "日本",
        "韩国",
        "泰国",
        "中国人",
        "越南人",
        "美国人",
        "英国人",
        "日本人",
        "韩国人",
        "泰国人",
        "英语",
        "中文",
        "越南语",
        "很高兴",
        "好的",
        "可以",
        "没问题",
        "公司",
        "团队",
        "会议",
        "翻译",
        "新来的",
        "第一次",
    }
)


def _canonical_title(title: str) -> str:
    """Normalize a Thai/English honorific for the glossary anchor."""
    key = title.strip().casefold().rstrip(".")
    return _TITLE_CANONICAL.get(key, title.strip())


class SessionProperNounTracker:
    """Remember names introduced during a session and anchor them in ASR + MT.

    The tracker is intentionally separate from the user's manual glossary: it
    only feeds the *effective* glossary built by the orchestrator, so
    ``GET/PUT /api/glossary`` never shows auto-detected names. Extraction is
    case-insensitive on the trigger phrase, requires a Title-Case Latin token (or
    a 2-4 character CJK run), filters everyday capitalized words, and de-duplicates
    names case-insensitively while keeping the first spelling seen.
    """

    def __init__(self, max_terms: int = DEFAULT_MAX_PROPER_NOUNS) -> None:
        if not isinstance(max_terms, int) or isinstance(max_terms, bool) or max_terms < 1:
            raise ValueError(f"max_terms must be a positive integer, got {max_terms!r}")
        self._max_terms = int(max_terms)
        self._lock = threading.Lock()
        self._names: deque[str] = deque()
        self._keys: set[str] = set()

    def extract_and_remember(
        self,
        text: str,
        source_lang: LanguageCode | str = LanguageCode.AUTO,
    ) -> tuple[str, ...]:
        """Remember new proper nouns in ``text`` and return only the new ones."""
        if not text or not text.strip():
            return ()
        value = _language_value(source_lang)
        discovered: list[str] = []
        if value in ("en", "auto"):
            discovered.extend(self._extract_latin(_EN_NAME_RE, text, limit=3, titled=False))
        if value in ("vi", "auto"):
            discovered.extend(self._extract_latin(_VI_NAME_RE, text, limit=4, titled=False))
        if value in ("zh", "auto"):
            discovered.extend(self._extract_cjk(text))
        if value in ("en", "auto"):
            discovered.extend(self._extract_latin(_EN_TITLE_RE, text, limit=3, titled=True))

        new_names: list[str] = []
        seen: set[str] = set()
        with self._lock:
            for name in discovered:
                key = name.casefold()
                if key in seen or key in self._keys:
                    continue
                seen.add(key)
                if len(self._names) >= self._max_terms:
                    oldest = self._names.popleft()
                    self._keys.discard(oldest.casefold())
                self._names.append(name)
                self._keys.add(key)
                new_names.append(name)
        return tuple(new_names)

    def entries_for_target(
        self, target_lang: LanguageCode | str
    ) -> tuple[GlossaryEntryDto, ...]:
        """Glossary entries that pin every remembered name to itself."""
        value = _language_value(target_lang)
        if value not in _SUPPORTED_LANGS:
            return ()
        with self._lock:
            names = tuple(self._names)
        return tuple(
            GlossaryEntryDto(
                source_term=name,
                target_term=name,
                source_lang=LanguageCode.AUTO,
                target_lang=LanguageCode(value),
                notes=_PROPER_NOUN_NOTES,
            )
            for name in names
        )

    def terms(self) -> tuple[str, ...]:
        """Canonical names remembered in insertion order."""
        with self._lock:
            return tuple(self._names)

    def clear(self) -> None:
        """Forget every name (called when a new session starts)."""
        with self._lock:
            self._names.clear()
            self._keys.clear()

    def _extract_latin(
        self,
        pattern: re.Pattern[str],
        text: str,
        *,
        limit: int,
        titled: bool,
    ) -> list[str]:
        """Scan for trigger + name matches, re-scanning after rejected triggers."""
        names: list[str] = []
        position = 0
        while position < len(text):
            match = pattern.search(text, position)
            if match is None:
                break
            name_start = match.start("name")
            cleaned = self._clean_latin_tokens(match.group("name").split(), limit)
            if cleaned:
                prefix = _canonical_title(match.group("title")) if titled else ""
                names.append(" ".join(([prefix] if prefix else []) + cleaned))
            position = name_start + 1
        return names

    def _extract_cjk(self, text: str) -> list[str]:
        names: list[str] = []
        position = 0
        while position < len(text):
            match = _ZH_NAME_RE.search(text, position)
            if match is None:
                break
            raw = match.group("name").strip(_NAME_PUNCTUATION)
            if self._is_cjk_name(raw):
                names.append(raw)
            else:
                cleaned = self._clean_latin_tokens(raw.split(), 3)
                if cleaned:
                    names.append(" ".join(cleaned))
            position = match.start("name") + 1
        return names

    @staticmethod
    def _clean_latin_tokens(tokens: Sequence[str], limit: int) -> list[str]:
        cleaned: list[str] = []
        for raw in tokens:
            token = raw.strip(_NAME_PUNCTUATION)
            if len(token) < 2 or not token[0].isupper():
                break
            if not all(char.isalpha() or char in "'’-" for char in token):
                break
            if token.casefold() in _PROPER_NOUN_STOPWORDS:
                continue
            cleaned.append(token)
            if len(cleaned) >= limit:
                break
        return cleaned

    @staticmethod
    def _is_cjk_name(name: str) -> bool:
        if not 2 <= len(name) <= 4:
            return False
        if name in _PROPER_NOUN_CJK_STOPWORDS:
            return False
        return all(_is_cjk_char(char) for char in name)
