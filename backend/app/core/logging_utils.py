"""Structured logging for the Sidecar console: human-readable lines or single-line JSON.

``configure_logging`` owns exactly one stderr handler on the root logger. It is
safe to call again (for example after a settings reload): the previously
installed handler is replaced instead of duplicated.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Final, TextIO

_TIMESTAMP_PRECISION: Final[str] = "milliseconds"
_UTC_OFFSET_SUFFIX: Final[str] = "+00:00"
_UTC_Z_SUFFIX: Final[str] = "Z"
_HUMAN_LINE_FORMAT: Final[str] = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"

_LOG_KEY_TIMESTAMP: Final[str] = "timestamp"
_LOG_KEY_LEVEL: Final[str] = "level"
_LOG_KEY_LOGGER: Final[str] = "logger"
_LOG_KEY_MESSAGE: Final[str] = "message"
_LOG_KEY_EXCEPTION: Final[str] = "exception"


def _utc_timestamp(created: float) -> str:
    """Return a record's creation time as an ISO-8601 UTC string (``2026-12-12T05:30:00.123Z``)."""
    return datetime.fromtimestamp(created, tz=UTC).isoformat(timespec=_TIMESTAMP_PRECISION).replace(
        _UTC_OFFSET_SUFFIX, _UTC_Z_SUFFIX
    )


def _local_timestamp(created: float) -> str:
    """Return a record's creation time as a local ISO-8601 string with its UTC offset."""
    local = datetime.fromtimestamp(created, tz=UTC).astimezone()
    return local.isoformat(timespec=_TIMESTAMP_PRECISION)


def _resolve_level(level: str) -> int:
    resolved = logging.getLevelName(level.strip().upper())
    if not isinstance(resolved, int):
        raise ValueError(
            f"Unknown log level {level!r}: expected a logging level name "
            "such as 'DEBUG', 'INFO' or 'WARNING'"
        )
    return resolved


def _make_encodable(text: str, stream: TextIO) -> str:
    """Escape characters that ``stream`` cannot encode, so writing never raises on Windows.

    Redirected consoles and files often use a legacy ANSI code page (for example
    ``cp1252``); Vietnamese and Chinese log messages would otherwise be lost with a
    ``UnicodeEncodeError`` inside the handler.
    """
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return text
    try:
        return text.encode(encoding, errors="backslashreplace").decode(encoding)
    except LookupError:
        return text


class HumanLogFormatter(logging.Formatter):
    """One readable line per record: ``<local ISO-8601 time> | LEVEL    | logger | message``."""

    def __init__(self) -> None:
        super().__init__(fmt=_HUMAN_LINE_FORMAT)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return _local_timestamp(record.created)


class JsonLogFormatter(logging.Formatter):
    """One JSON object per record with ``timestamp``, ``level``, ``logger`` and ``message``.

    A logged exception is added under ``exception`` as a JSON-escaped traceback,
    which keeps the physical line single-line.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, str] = {
            _LOG_KEY_TIMESTAMP: _utc_timestamp(record.created),
            _LOG_KEY_LEVEL: record.levelname,
            _LOG_KEY_LOGGER: record.name,
            _LOG_KEY_MESSAGE: record.getMessage(),
        }
        if record.exc_info:
            payload[_LOG_KEY_EXCEPTION] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class _StderrHandler(logging.Handler):
    """Writes every record to the ``sys.stderr`` that is current at emit time.

    Looking the stream up lazily keeps logging alive when a test runner or host
    swaps ``sys.stderr``, and ``_make_encodable`` keeps non-ASCII text safe when
    that stream uses a legacy code page.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            stream = sys.stderr
            stream.write(f"{_make_encodable(self.format(record), stream)}\n")
            stream.flush()
        except RecursionError:
            raise
        except Exception:
            self.handleError(record)


def configure_logging(level: str = "INFO", json_format: bool = False) -> logging.Logger:
    """(Re)configure the root logger with exactly one structured stderr handler.

    ``level`` is a logging level name (``DEBUG``, ``INFO``, ``WARNING``, ...)
    interpreted case-insensitively; ``json_format`` selects single-line JSON
    records instead of the human-readable layout. Calling it again replaces the
    handler installed by a previous call, so handlers never pile up, and handlers
    installed by other code are left untouched. Returns the configured root logger.
    """
    resolved_level = _resolve_level(level)
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, _StderrHandler):
            root.removeHandler(handler)
            handler.close()
    handler = _StderrHandler()
    handler.setFormatter(JsonLogFormatter() if json_format else HumanLogFormatter())
    root.addHandler(handler)
    root.setLevel(resolved_level)
    return root
