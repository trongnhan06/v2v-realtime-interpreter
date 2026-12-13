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

_SUPPORTED_LANGS: Final[frozenset[str]] = frozenset({"vi", "en", "zh"})
_TERMINAL_LANGS: Final[frozenset[str]] = frozenset({"vi", "en", "zh", "auto"})
_PUNCTUATION_CHARS: Final[frozenset[str]] = frozenset(".,!?;:，。！？；：")
_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
_TRUNCATION_SUFFIX: Final[str] = "..."
_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
)
_LATIN_LIMITS: Final[dict[SpeedMode, tuple[int, int]]] = {
    SpeedMode.ULTRA_FAST: (3, 6),
    SpeedMode.BALANCED: (5, 10),
}
_CJK_LIMITS: Final[dict[SpeedMode, tuple[int, int]]] = {
    SpeedMode.ULTRA_FAST: (5, 10),
    SpeedMode.BALANCED: (9, 18),
}

ClauseReason = Literal["punctuation", "soft_limit", "flush"]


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
        target = _require_language(target_lang, allowed=_SUPPORTED_LANGS)
        source = _require_language(source_lang, allowed=_TERMINAL_LANGS)
        if max_entries < 1:
            raise ValueError(f"max_entries must be at least 1, got {max_entries!r}")
        if max_chars < 16:
            raise ValueError(f"max_chars must be at least 16, got {max_chars!r}")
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
            if not text:
                continue
            chunks.append(self._emit(text, reason))
        return chunks

    def flush(self) -> ClauseChunk | None:
        """Release the trailing text as the final clause and reset the sentence."""
        text = self._buffer.strip()
        self._buffer = ""
        if not text:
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

    def _find_split(self) -> tuple[int, ClauseReason] | None:
        if not self._buffer.strip():
            return None
        if self._target_lang == "zh":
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
            if len(self._buffer[: index + 1].split()) >= punctuation_min:
                punctuation_cut = index + 1
                break
        soft_cut: int | None = None
        matches = list(_WORD_RE.finditer(self._buffer))
        if len(matches) >= soft_min:
            candidate = matches[soft_min - 1].end()
            if candidate < len(self._buffer):
                soft_cut = candidate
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
            if char in _PUNCTUATION_CHARS and cjk_count >= punctuation_min:
                punctuation_cut = index + 1
                break
        soft_cut: int | None = None
        cjk_positions = [index for index, char in enumerate(self._buffer) if _is_cjk_char(char)]
        if len(cjk_positions) >= soft_min:
            soft_cut = cjk_positions[soft_min - 1] + 1
        if punctuation_cut is None:
            if soft_cut is None:
                return None
            return soft_cut, "soft_limit"
        if soft_cut is None or punctuation_cut <= soft_cut:
            return punctuation_cut, "punctuation"
        return soft_cut, "soft_limit"
