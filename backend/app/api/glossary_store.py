"""Domain glossary JSON loader and transcript term-usage matcher (v1.3 additive).

Loads curated topic glossary packs from ``<repo>/glossaries/*.json`` (zero VRAM,
pure stdlib) so operators can load a domain pack with one click while keeping
manual edits and pinned proper nouns intact, and matches which glossary terms
actually occurred in a session's transcript for Markdown export annotations.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from app.core.schemas import GlossaryEntryDto, GlossaryTopicDto, LanguageCode
from app.orchestrator import TranscriptRecord

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)
_REPO_ROOT_DEPTH: Final[int] = 3
DEFAULT_GLOSSARIES_DIR: Final[Path] = (
    Path(__file__).resolve().parents[_REPO_ROOT_DEPTH] / "glossaries"
)
_CJK_RE: Final[re.Pattern[str]] = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_SUPPORTED_LANGS: Final[frozenset[str]] = frozenset({"vi", "en", "zh", "auto"})


@dataclass(frozen=True, slots=True)
class LoadedGlossaryTopic:
    """One parsed domain glossary JSON file ready to merge into the session."""

    summary: GlossaryTopicDto
    entries: tuple[GlossaryEntryDto, ...]
    aliases_by_term: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class UsedGlossaryTerm:
    """One glossary entry that actually appeared in the session's transcript."""

    source_term: str
    target_term: str
    notes: str | None
    occurrences: int


def _fold_search_text(text: str) -> str:
    """Normalize text for accent- and case-insensitive Vietnamese/English lookup."""
    normalized = unicodedata.normalize("NFKD", text.strip().casefold())
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    stripped = stripped.replace("đ", "d")
    return " ".join(stripped.split())


def _parse_lang(raw: Any, fallback: LanguageCode) -> LanguageCode:
    value = str(raw or "").strip().lower()
    if value in _SUPPORTED_LANGS:
        return LanguageCode(value)
    return fallback


def _parse_topic_file(path: Path) -> LoadedGlossaryTopic | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _LOGGER.warning("Skipping unreadable glossary topic file %s: %s", path.name, exc)
        return None
    if not isinstance(raw, dict):
        return None

    topic_id = str(raw.get("id") or path.stem).strip()
    name = str(raw.get("name") or topic_id).strip()
    description = str(raw.get("description") or "").strip()
    raw_keywords = raw.get("keywords")
    keywords = [
        str(item).strip()
        for item in (raw_keywords if isinstance(raw_keywords, list) else [])
        if str(item).strip()
    ]
    default_source = _parse_lang(raw.get("defaultSourceLang"), LanguageCode.EN)
    default_target = _parse_lang(raw.get("defaultTargetLang"), LanguageCode.VI)
    if default_target is LanguageCode.AUTO:
        default_target = LanguageCode.VI

    raw_terms = raw.get("terms")
    if not isinstance(raw_terms, list):
        return None

    entries: list[GlossaryEntryDto] = []
    aliases_by_term: dict[str, tuple[str, ...]] = {}
    for item in raw_terms:
        if not isinstance(item, dict):
            continue
        term = str(item.get("term") or item.get("sourceTerm") or "").strip()
        translation = str(item.get("translation") or item.get("targetTerm") or "").strip()
        if not term or not translation:
            continue
        source_lang = _parse_lang(item.get("sourceLang"), default_source)
        target_lang = _parse_lang(item.get("targetLang"), default_target)
        if target_lang is LanguageCode.AUTO:
            target_lang = default_target
        raw_note = item.get("note") if "note" in item else item.get("notes")
        note = str(raw_note).strip() if raw_note is not None and str(raw_note).strip() else None
        raw_aliases = item.get("aliases")
        aliases = tuple(
            str(alias).strip()
            for alias in (raw_aliases if isinstance(raw_aliases, list) else [])
            if str(alias).strip()
        )
        entries.append(
            GlossaryEntryDto(
                source_term=term,
                target_term=translation,
                source_lang=source_lang,
                target_lang=target_lang,
                notes=note,
            )
        )
        if aliases:
            aliases_by_term[term.casefold()] = aliases

    summary = GlossaryTopicDto(
        id=topic_id,
        name=name,
        description=description,
        term_count=len(entries),
        keywords=keywords,
    )
    return LoadedGlossaryTopic(
        summary=summary,
        entries=tuple(entries),
        aliases_by_term=aliases_by_term,
    )


class GlossaryTopicStore:
    """Read-only loader for curated ``glossaries/*.json`` domain packs."""

    def __init__(self, glossaries_dir: Path | None = None) -> None:
        self._dir = DEFAULT_GLOSSARIES_DIR if glossaries_dir is None else Path(glossaries_dir)

    @property
    def glossaries_dir(self) -> Path:
        return self._dir

    def _scan_topics(self) -> list[LoadedGlossaryTopic]:
        if not self._dir.is_dir():
            return []
        loaded: list[LoadedGlossaryTopic] = []
        for path in sorted(self._dir.glob("*.json")):
            topic = _parse_topic_file(path)
            if topic is not None:
                loaded.append(topic)
        return loaded

    def list_topics(self) -> list[GlossaryTopicDto]:
        """Return metadata for every valid domain glossary pack on disk."""
        return [topic.summary for topic in self._scan_topics()]

    def find_topic(self, query: str) -> LoadedGlossaryTopic | None:
        """Resolve a topic by exact id, name or accent-insensitive keyword match."""
        cleaned = str(query or "").strip()
        if not cleaned:
            return None
        folded = _fold_search_text(cleaned)
        topics = self._scan_topics()
        for topic in topics:
            if topic.summary.id.casefold() == cleaned.casefold():
                return topic
        for topic in topics:
            candidates = [
                topic.summary.id,
                topic.summary.name,
                *topic.summary.keywords,
            ]
            if any(_fold_search_text(candidate) == folded for candidate in candidates):
                return topic
        for topic in topics:
            haystack = " ".join(
                (
                    topic.summary.id,
                    topic.summary.name,
                    topic.summary.description,
                    *topic.summary.keywords,
                )
            )
            folded_haystack = _fold_search_text(haystack)
            if folded in folded_haystack or any(
                _fold_search_text(kw) in folded
                for kw in (topic.summary.id, *topic.summary.keywords)
                if len(_fold_search_text(kw)) >= 3
            ):
                return topic
        return None


def merge_glossary_entries(
    existing: Sequence[GlossaryEntryDto],
    incoming: Sequence[GlossaryEntryDto],
    *,
    merge: bool = True,
) -> tuple[list[GlossaryEntryDto], int]:
    """Merge ``incoming`` into ``existing`` (deduplicated) or replace outright."""
    if not merge:
        deduped: list[GlossaryEntryDto] = []
        seen: set[tuple[str, LanguageCode, LanguageCode]] = set()
        for entry in incoming:
            key = (entry.source_term.strip().casefold(), entry.source_lang, entry.target_lang)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(entry)
        return deduped, len(deduped)

    merged = list(existing)
    index_by_key: dict[tuple[str, LanguageCode, LanguageCode], int] = {
        (entry.source_term.strip().casefold(), entry.source_lang, entry.target_lang): idx
        for idx, entry in enumerate(merged)
    }
    added = 0
    for entry in incoming:
        key = (entry.source_term.strip().casefold(), entry.source_lang, entry.target_lang)
        if key in index_by_key:
            # Preserve any user-edited entry already present in the live session.
            continue
        index_by_key[key] = len(merged)
        merged.append(entry)
        added += 1
    return merged, added


def _term_occurs_in_text(term: str, text: str) -> bool:
    cleaned = term.strip()
    if not cleaned or not text:
        return False
    if _CJK_RE.search(cleaned):
        return cleaned.casefold() in text.casefold()
    pattern = rf"(?<!\w){re.escape(cleaned)}(?!\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


def extract_used_glossary_terms(
    records: Sequence[TranscriptRecord],
    glossary_entries: Sequence[GlossaryEntryDto],
) -> list[UsedGlossaryTerm]:
    """Return glossary entries that actually appeared in ``records`` (first-seen order)."""
    if not records or not glossary_entries:
        return []

    unique_entries: list[GlossaryEntryDto] = []
    seen_pairs: set[tuple[str, str]] = set()
    for entry in glossary_entries:
        source = entry.source_term.strip()
        target = entry.target_term.strip()
        if not source or not target:
            continue
        key = (source.casefold(), target.casefold())
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        unique_entries.append(entry)

    first_seen: dict[int, int] = {}
    counts: dict[int, int] = {}
    for record_index, record in enumerate(records):
        for entry_index, entry in enumerate(unique_entries):
            matched = _term_occurs_in_text(entry.source_term, record.source_text) or (
                _term_occurs_in_text(entry.target_term, record.translated_text)
            ) or _term_occurs_in_text(entry.source_term, record.translated_text)
            if not matched:
                continue
            if entry_index not in first_seen:
                first_seen[entry_index] = record_index
            counts[entry_index] = counts.get(entry_index, 0) + 1

    ordered_indices = sorted(first_seen, key=lambda idx: (first_seen[idx], idx))
    return [
        UsedGlossaryTerm(
            source_term=unique_entries[idx].source_term.strip(),
            target_term=unique_entries[idx].target_term.strip(),
            notes=(
                unique_entries[idx].notes.strip()
                if unique_entries[idx].notes and unique_entries[idx].notes.strip()
                else None
            ),
            occurrences=counts[idx],
        )
        for idx in ordered_indices
    ]


__all__ = [
    "DEFAULT_GLOSSARIES_DIR",
    "GlossaryTopicStore",
    "LoadedGlossaryTopic",
    "UsedGlossaryTerm",
    "extract_used_glossary_terms",
    "merge_glossary_entries",
]
