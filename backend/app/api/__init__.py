"""Public exports of the Sidecar API layer (Phase 4, ``P4-T02`` / ``P4-T03``).

``exporter`` renders the bilingual transcript as UTF-8 ``.txt`` / ``.md`` /
``.srt``; ``runtime`` owns the long-lived Sidecar dependencies and the live
health payload; ``routes`` exposes the eleven frozen ``camelCase`` REST
endpoints; ``websockets`` hosts the ``/ws/events`` event stream and the
``/ws/audio-in`` Browser Tab Capture ingress.
"""

from __future__ import annotations

from app.api.exporter import ExportPayload, export_transcript, format_srt_timestamp
from app.api.routes import create_rest_router
from app.api.runtime import SIDECAR_VERSION, SidecarRuntime
from app.api.websockets import DEFAULT_TELEMETRY_INTERVAL_S, create_ws_router

__all__ = [
    "DEFAULT_TELEMETRY_INTERVAL_S",
    "SIDECAR_VERSION",
    "ExportPayload",
    "SidecarRuntime",
    "create_rest_router",
    "create_ws_router",
    "export_transcript",
    "format_srt_timestamp",
]
