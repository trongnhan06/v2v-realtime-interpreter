"""Public exports of the Sidecar REST API layer (Phase 4, ``P4-T02``).

``exporter`` renders the bilingual transcript as UTF-8 ``.txt`` / ``.md`` /
``.srt``; ``runtime`` owns the long-lived Sidecar dependencies and the live
health payload; ``routes`` exposes the eleven frozen ``camelCase`` REST
endpoints. ``P4-T03`` adds the FastAPI lifespan, CORS and the WebSocket hubs on
top of this router.
"""

from __future__ import annotations

from app.api.exporter import ExportPayload, export_transcript, format_srt_timestamp
from app.api.routes import create_rest_router
from app.api.runtime import SIDECAR_VERSION, SidecarRuntime

__all__ = [
    "SIDECAR_VERSION",
    "ExportPayload",
    "SidecarRuntime",
    "create_rest_router",
    "export_transcript",
    "format_srt_timestamp",
]
