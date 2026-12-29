"""FastAPI REST router of the Python AI Engine Sidecar (``127.0.0.1:8001``).

Eleven endpoints, every response byte-for-byte ``camelCase`` through
:func:`app.core.schemas.dump_camel_json`, matching the frozen contract that the
C# ``V2VInterpreter.Contracts`` records deserialize. The router takes an already
built :class:`app.api.runtime.SidecarRuntime` so it stays free of process
lifespan concerns (``P4-T03`` owns startup/shutdown, CORS and the WebSockets):

* ``GET  /api/health``
* ``GET  /api/audio/devices``, ``GET /api/audio/processes``
* ``GET  /api/session/status``, ``POST /api/session/start``,
  ``POST /api/session/stop``, ``PATCH /api/session/config``,
  ``POST /api/session/cancel``
* ``GET  /api/glossary``, ``PUT /api/glossary``
* ``GET  /api/transcript/export``
* ``GET  /api/tts/voices`` (``ADR-011`` v1.1 additive extension)

Blocking Windows probes (``sounddevice``, ``pycaw``) always run through
``asyncio.to_thread`` so audio enumeration can never stall the event loop.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query, Response

from app.api.exporter import export_transcript
from app.api.runtime import SidecarRuntime
from app.core.schemas import (
    CamelModel,
    GlossaryPayload,
    LoadGlossaryTopicRequest,
    SessionConfigDto,
    TranscriptExportFormat,
    dump_camel_json,
)

_JSON_MEDIA_TYPE: Final[str] = "application/json"
_ALREADY_ACTIVE_MARKER: Final[str] = "already active"
_NO_ACTIVE_SESSION_MARKER: Final[str] = "no active session"

_ExportFormatQuery = Annotated[TranscriptExportFormat, Query(alias="format")]


def _camel_response(model: CamelModel, status_code: int = 200) -> Response:
    """Serialize ``model`` exactly like the Sidecar wire contract (``camelCase``)."""
    return Response(
        content=dump_camel_json(model),
        status_code=status_code,
        media_type=_JSON_MEDIA_TYPE,
    )


def _conflict_or_server_error(exc: RuntimeError, *, marker: str) -> HTTPException:
    """Map a lifecycle ``RuntimeError`` to ``409`` when it is a conflict, else ``500``."""
    if marker in str(exc).casefold():
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


def create_rest_router(runtime: SidecarRuntime) -> APIRouter:
    """Build the ``/api`` router bound to ``runtime``."""
    router = APIRouter(prefix="/api", tags=["sidecar"])

    @router.get("/health")
    async def get_health() -> Response:
        return _camel_response(await runtime.build_health_response())

    @router.get("/audio/devices")
    async def get_audio_devices() -> Response:
        devices = await asyncio.to_thread(runtime.discovery.list_devices)
        return _camel_response(devices)

    @router.get("/audio/processes")
    async def get_audio_processes() -> Response:
        processes = await asyncio.to_thread(runtime.discovery.list_capturable_processes)
        return _camel_response(processes)

    @router.get("/session/status")
    async def get_session_status() -> Response:
        return _camel_response(runtime.orchestrator.session_status())

    @router.post("/session/start")
    async def start_session(config: SessionConfigDto) -> Response:
        try:
            status = await runtime.orchestrator.start_session(config)
        except ValueError as exc:
            status_code = 422 if "TTS voice" in str(exc) else 400
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise _conflict_or_server_error(exc, marker=_ALREADY_ACTIVE_MARKER) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return _camel_response(status)

    @router.post("/session/stop")
    async def stop_session() -> Response:
        return _camel_response(await runtime.orchestrator.stop_session())

    @router.patch("/session/config")
    async def patch_session_config(config: SessionConfigDto) -> Response:
        try:
            status = await runtime.orchestrator.update_config(config)
        except ValueError as exc:
            status_code = 422 if "TTS voice" in str(exc) else 400
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise _conflict_or_server_error(exc, marker=_NO_ACTIVE_SESSION_MARKER) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return _camel_response(status)

    @router.post("/session/cancel")
    async def cancel_session() -> Response:
        await runtime.orchestrator.cancel_current_utterance()
        return _camel_response(runtime.orchestrator.session_status())

    @router.get("/glossary")
    async def get_glossary() -> Response:
        return _camel_response(GlossaryPayload(entries=runtime.orchestrator.get_glossary()))

    @router.put("/glossary")
    async def put_glossary(payload: GlossaryPayload) -> Response:
        applied = runtime.orchestrator.set_glossary(payload.entries)
        return _camel_response(GlossaryPayload(entries=list(applied)))

    @router.get("/glossary/topics")
    async def get_glossary_topics() -> Response:
        topics = await asyncio.to_thread(runtime.list_glossary_topics)
        return _camel_response(topics)

    @router.post("/glossary/topics/load")
    async def post_load_glossary_topic(payload: LoadGlossaryTopicRequest) -> Response:
        try:
            loaded = await asyncio.to_thread(
                runtime.load_glossary_topic, payload.topic, merge=payload.merge
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
        return _camel_response(loaded)

    @router.get("/tts/voices")
    async def get_tts_voices() -> Response:
        return _camel_response(await asyncio.to_thread(runtime.list_tts_voices))

    @router.get("/transcript/export")
    async def export_transcript_endpoint(
        export_format: _ExportFormatQuery = TranscriptExportFormat.TXT,
    ) -> Response:
        records = runtime.orchestrator.get_transcript_history()
        status = runtime.orchestrator.session_status()
        glossary_entries = runtime.orchestrator.get_glossary()
        payload = export_transcript(
            records,
            export_format,
            session_id=status.session_id or None,
            session_started_at=status.started_at,
            glossary_entries=glossary_entries,
        )
        return Response(
            content=payload.content.encode("utf-8"),
            media_type=payload.media_type,
            headers={"Content-Disposition": f'attachment; filename="{payload.filename}"'},
        )

    return router


__all__ = ["create_rest_router"]
