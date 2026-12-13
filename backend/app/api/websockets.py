"""WebSocket hubs of the Python AI Engine Sidecar (``P4-T03``).

Two frozen doors from ``contracts/sidecar_contract.md``:

* ``WS /ws/events`` pushes the uniform :class:`SidecarEventDto` envelope as
  ``camelCase`` JSON: every event published by
  :class:`app.orchestrator.PipelineOrchestrator` is forwarded verbatim, a
  hardware ``telemetry`` sample is sent immediately after the handshake (so the
  Blazor cockpit paints its GPU/CPU bars without waiting a full interval) and
  another one follows every ``telemetry_interval_s`` seconds. Several browsers
  may subscribe at once; each one owns a bounded queue that is removed from the
  orchestrator on disconnect.
* ``WS /ws/audio-in`` receives Browser Tab Capture audio as binary
  ``16 kHz mono Int16LE`` frames (``512`` samples = ``1024`` bytes) and feeds
  them straight to ``orchestrator.ingest_browser_pcm16`` without echoing
  anything back. Text keepalives are tolerated and never close the socket.

Both ends share one :class:`asyncio.Lock` per connection for ``send_text`` so the
event pump and the telemetry pump can never interleave bytes inside a frame.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime
from typing import Final

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.runtime import SidecarRuntime
from app.core.schemas import (
    SidecarEventDto,
    SidecarEventType,
    TelemetrySnapshotDto,
    dump_camel_json,
)

DEFAULT_TELEMETRY_INTERVAL_S: Final[float] = 1.0

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


def _telemetry_interval(interval_s: float) -> float:
    """Validate and normalize the periodic telemetry cadence."""
    value = float(interval_s)
    if not value > 0.0:
        raise ValueError(f"telemetry_interval_s must be positive, got {interval_s!r}")
    return value


async def _read_telemetry_event(runtime: SidecarRuntime, sequence: int) -> SidecarEventDto:
    """Sample the live hardware collector off the event loop and wrap it in an envelope."""
    snapshot: TelemetrySnapshotDto = await asyncio.to_thread(runtime.telemetry.snapshot)
    return SidecarEventDto(
        event_type=SidecarEventType.TELEMETRY,
        timestamp=datetime.now(UTC),
        sequence=sequence,
        telemetry=snapshot,
    )


def create_ws_router(
    runtime: SidecarRuntime,
    *,
    telemetry_interval_s: float = DEFAULT_TELEMETRY_INTERVAL_S,
) -> APIRouter:
    """Build the WebSocket router bound to ``runtime``."""
    interval_s = _telemetry_interval(telemetry_interval_s)
    router = APIRouter(tags=["sidecar-ws"])

    @router.websocket("/ws/events")
    async def stream_events(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = runtime.orchestrator.subscribe_events()
        send_lock = asyncio.Lock()
        telemetry_sequence = 0
        pumps: list[asyncio.Task[None]] = []

        async def send_event(event: SidecarEventDto) -> None:
            async with send_lock:
                await websocket.send_text(dump_camel_json(event))

        async def send_telemetry() -> None:
            nonlocal telemetry_sequence
            telemetry_sequence += 1
            await send_event(await _read_telemetry_event(runtime, telemetry_sequence))

        async def event_pump() -> None:
            while True:
                await send_event(await queue.get())

        async def telemetry_pump() -> None:
            while True:
                await asyncio.sleep(interval_s)
                await send_telemetry()

        async def client_reader() -> None:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return

        try:
            # Paint the GPU/CPU gauges before any pipeline event can arrive.
            await send_telemetry()
            pumps = [
                asyncio.create_task(event_pump()),
                asyncio.create_task(telemetry_pump()),
                asyncio.create_task(client_reader()),
            ]
            done, _pending = await asyncio.wait(
                pumps, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if not task.cancelled() and (exc := task.exception()) is not None:
                    _LOGGER.debug("/ws/events stream ended: %s", exc)
        except asyncio.CancelledError:
            # Server shutdown / test harness teardown: close gracefully, never leak the queue.
            _LOGGER.debug("/ws/events connection cancelled; closing the subscription")
        finally:
            for task in pumps:
                task.cancel()
            if pumps:
                with suppress(asyncio.CancelledError):
                    await asyncio.gather(*pumps, return_exceptions=True)
            runtime.orchestrator.unsubscribe_events(queue)

    @router.websocket("/ws/audio-in")
    async def receive_audio(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return
                raw_bytes = message.get("bytes")
                if raw_bytes:
                    runtime.orchestrator.ingest_browser_pcm16(raw_bytes)
        except WebSocketDisconnect:
            return

    return router


__all__ = [
    "DEFAULT_TELEMETRY_INTERVAL_S",
    "create_ws_router",
]
