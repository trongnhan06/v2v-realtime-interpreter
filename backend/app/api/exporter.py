"""Bilingual transcript exporters for the Sidecar REST API (``.txt`` / ``.md`` / ``.srt``).

The orchestrator records one :class:`app.orchestrator.TranscriptRecord` per
finished utterance with UTC-aware timestamps. This module turns that history
into the three download formats the Blazor app offers, keeping every file UTF-8
so Vietnamese and Chinese text round-trips exactly:

* ``TXT`` -- compact human-readable log, one ``[HH:MM:SS] [src->tgt]`` line per
  utterance followed by an indented ``=> translation`` line.
* ``MD`` -- a Markdown report with session metadata and a four-column table
  whose cells are escaped so a ``|`` in the transcript never breaks the table.
* ``SRT`` -- a subtitle track anchored at the session start, with translation on
  the first cue line and the original text on the second, and a ``500 ms``
  minimum cue so players actually display short utterances.

Timestamps are always computed from whole milliseconds, which is why
``59.9996 s`` renders as ``00:01:00,000`` instead of ``00:00:60,000``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from app.api.glossary_store import UsedGlossaryTerm, extract_used_glossary_terms
from app.core.schemas import GlossaryEntryDto, TranscriptExportFormat
from app.orchestrator import TranscriptRecord

_MEDIA_TYPES: Final[dict[TranscriptExportFormat, str]] = {
    TranscriptExportFormat.TXT: "text/plain; charset=utf-8",
    TranscriptExportFormat.MD: "text/markdown; charset=utf-8",
    TranscriptExportFormat.SRT: "application/x-subrip; charset=utf-8",
}
_EXTENSIONS: Final[dict[TranscriptExportFormat, str]] = {
    TranscriptExportFormat.TXT: "txt",
    TranscriptExportFormat.MD: "md",
    TranscriptExportFormat.SRT: "srt",
}
_MIN_SRT_CUE_S: Final[float] = 0.5
_TRANSLATION_PREFIX: Final[str] = "  => "
_FALLBACK_SESSION: Final[str] = "session"
_OVERLAP_TAG: Final[str] = "Nói song song"
_UNKNOWN_SPEAKER: Final[str] = "—"
_UNSAFE_FILENAME_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9._-]+")
_MILLISECONDS_PER_SECOND: Final[int] = 1000
_MILLISECONDS_PER_MINUTE: Final[int] = 60 * _MILLISECONDS_PER_SECOND
_MILLISECONDS_PER_HOUR: Final[int] = 60 * _MILLISECONDS_PER_MINUTE


@dataclass(frozen=True, slots=True)
class ExportPayload:
    """One rendered transcript file: body, media type, download name and format."""

    content: str
    media_type: str
    filename: str
    format: TranscriptExportFormat


def format_srt_timestamp(offset_seconds: float) -> str:
    """Render ``offset_seconds`` as a zero-clamped SRT ``HH:MM:SS,mmm`` stamp."""
    seconds = float(offset_seconds)
    if not math.isfinite(seconds):
        raise ValueError(f"offset_seconds must be finite, got {offset_seconds!r}")
    total_ms = max(int(round(seconds * _MILLISECONDS_PER_SECOND)), 0)
    hours, remainder = divmod(total_ms, _MILLISECONDS_PER_HOUR)
    minutes, remainder = divmod(remainder, _MILLISECONDS_PER_MINUTE)
    whole_seconds, milliseconds = divmod(remainder, _MILLISECONDS_PER_SECOND)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def _format_clock(offset_seconds: float) -> str:
    """Render ``offset_seconds`` as ``HH:MM:SS`` for the TXT/MD reports."""
    return format_srt_timestamp(offset_seconds).split(",", 1)[0]


def _session_label(session_id: str | None) -> str:
    label = (session_id or "").strip()
    return label or _FALLBACK_SESSION


def _safe_filename_token(session_id: str | None) -> str:
    """Reduce a session id to a filesystem-safe token (no separators, no dots-only)."""
    raw = (session_id or "").strip()
    token = _UNSAFE_FILENAME_RE.sub("-", raw).strip("-.")
    return token or _FALLBACK_SESSION


def _anchor(
    records: Sequence[TranscriptRecord], session_started_at: datetime | None
) -> datetime | None:
    if session_started_at is not None:
        return session_started_at
    if records:
        return records[0].started_at
    return None


def _offset_seconds(moment: datetime, anchor: datetime | None) -> float:
    if anchor is None:
        return 0.0
    return max((moment - anchor).total_seconds(), 0.0)


def _has_speaker_metadata(records: Sequence[TranscriptRecord]) -> bool:
    """Whether any record carries speaker attribution (legacy sessions stay byte-identical)."""
    return any(
        bool((record.speaker_label or "").strip() or (record.speaker_id or "").strip())
        for record in records
    )


def _speaker_display(record: TranscriptRecord) -> str:
    label = (record.speaker_label or "").strip()
    if label:
        return label
    speaker_id = (record.speaker_id or "").strip()
    return speaker_id or _UNKNOWN_SPEAKER


def _render_txt(
    records: Sequence[TranscriptRecord],
    session_id: str | None,
    session_started_at: datetime | None,
) -> str:
    anchor = _anchor(records, session_started_at)
    has_speakers = _has_speaker_metadata(records)
    lines = [
        "Bilingual Meeting Transcript",
        f"Session: {_session_label(session_id)}",
        f"Utterances: {len(records)}",
        "",
    ]
    for record in records:
        stamp = _format_clock(_offset_seconds(record.started_at, anchor))
        languages = f"[{record.source_lang.value}->{record.target_lang.value}]"
        if has_speakers:
            parts = [f"[{stamp}]", f"[{_speaker_display(record)}]", languages]
            if record.is_overlapping_speech:
                parts.append(f"[{_OVERLAP_TAG}]")
            parts.append(record.source_text)
            lines.append(" ".join(parts))
        else:
            lines.append(f"[{stamp}] {languages} {record.source_text}")
        lines.append(f"{_TRANSLATION_PREFIX}{record.translated_text}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _escape_markdown_cell(text: str) -> str:
    """Keep pipes and newlines from tearing a Markdown table apart."""
    escaped = text.replace("\\", "\\\\").replace("|", "\\|")
    return " ".join(escaped.split())


def _render_md(
    records: Sequence[TranscriptRecord],
    session_id: str | None,
    session_started_at: datetime | None,
    glossary_entries: Sequence[GlossaryEntryDto] | None = None,
) -> str:
    anchor = _anchor(records, session_started_at)
    lines = [
        "# Bilingual Meeting Transcript",
        "",
        f"- **Session ID:** {_session_label(session_id)}",
        f"- **Utterances:** {len(records)}",
        "",
    ]
    if records:
        has_speakers = _has_speaker_metadata(records)
        if has_speakers:
            lines.append("| # | Time | Speaker | Languages | Source | Translation |")
            lines.append("|---|---|---|---|---|---|")
        else:
            lines.append("| # | Time | Languages | Source | Translation |")
            lines.append("|---|---|---|---|---|")
        for index, record in enumerate(records, start=1):
            stamp = _format_clock(_offset_seconds(record.started_at, anchor))
            languages = f"{record.source_lang.value}->{record.target_lang.value}"
            source = _escape_markdown_cell(record.source_text)
            translation = _escape_markdown_cell(record.translated_text)
            if has_speakers:
                speaker = _speaker_display(record)
                if record.is_overlapping_speech:
                    speaker = f"{speaker} ({_OVERLAP_TAG})"
                speaker_cell = _escape_markdown_cell(speaker)
                lines.append(
                    f"| {index} | {stamp} | {speaker_cell} | {languages} | "
                    f"{source} | {translation} |"
                )
            else:
                lines.append(
                    f"| {index} | {stamp} | {languages} | {source} | {translation} |"
                )
    used_terms: list[UsedGlossaryTerm] = (
        extract_used_glossary_terms(records, glossary_entries)
        if glossary_entries
        else []
    )
    if used_terms:
        lines.extend(
            [
                "",
                "## Chú thích thuật ngữ",
                "",
                "| Thuật ngữ gốc | Bản dịch | Giải nghĩa / Ghi chú | Số lần |",
                "|---|---|---|---|",
            ]
        )
        for item in used_terms:
            source_cell = _escape_markdown_cell(item.source_term)
            target_cell = _escape_markdown_cell(item.target_term)
            note_cell = _escape_markdown_cell(item.notes or "—")
            lines.append(
                f"| {source_cell} | {target_cell} | {note_cell} | {item.occurrences} |"
            )
    return "\n".join(lines).rstrip() + "\n"


def _render_srt(
    records: Sequence[TranscriptRecord], session_started_at: datetime | None
) -> str:
    anchor = _anchor(records, session_started_at)
    has_speakers = _has_speaker_metadata(records)
    cues: list[str] = []
    for index, record in enumerate(records, start=1):
        start = _offset_seconds(record.started_at, anchor)
        end = max(_offset_seconds(record.ended_at, anchor), start + _MIN_SRT_CUE_S)
        translated_line = record.translated_text
        if has_speakers:
            prefix = f"[{_speaker_display(record)}]"
            if record.is_overlapping_speech:
                prefix = f"{prefix} [{_OVERLAP_TAG}]"
            translated_line = f"{prefix} {record.translated_text}"
        cues.append(
            "\n".join(
                (
                    str(index),
                    f"{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}",
                    translated_line,
                    record.source_text,
                )
            )
        )
    return "\n\n".join(cues) + ("\n" if cues else "")


def export_transcript(
    records: Sequence[TranscriptRecord],
    export_format: TranscriptExportFormat,
    *,
    session_id: str | None = None,
    session_started_at: datetime | None = None,
    glossary_entries: Sequence[GlossaryEntryDto] | None = None,
) -> ExportPayload:
    """Render ``records`` into the requested format with UTF-8 media type and filename."""
    fmt = TranscriptExportFormat(export_format)
    if fmt is TranscriptExportFormat.TXT:
        content = _render_txt(records, session_id, session_started_at)
    elif fmt is TranscriptExportFormat.MD:
        content = _render_md(
            records,
            session_id,
            session_started_at,
            glossary_entries=glossary_entries,
        )
    else:
        content = _render_srt(records, session_started_at)
    return ExportPayload(
        content=content,
        media_type=_MEDIA_TYPES[fmt],
        filename=f"transcript-{_safe_filename_token(session_id)}.{_EXTENSIONS[fmt]}",
        format=fmt,
    )


__all__ = [
    "ExportPayload",
    "export_transcript",
    "format_srt_timestamp",
]
