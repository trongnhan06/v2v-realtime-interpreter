"""Public exports of the Phase 4 overlapped pipeline orchestrator.

:class:`PipelineOrchestrator` is the single owner of one live interpretation
session: it wires the Phase 2 capture/playback/ducking layer to the Phase 3 VAD,
ASR, streaming MT and CPU TTS modules, publishes the frozen
``SidecarEventDto`` stream to ``/ws/events`` subscribers and records the
bilingual transcript that ``P4-T02`` exports as ``.txt`` / ``.md`` / ``.srt``.
"""

from __future__ import annotations

from app.orchestrator.pipeline_orchestrator import (
    CaptureFactory,
    DuckingFactory,
    OrchestratorStats,
    PipelineOrchestrator,
    PlaybackFactory,
    RingBufferFactory,
    TranscriptRecord,
)

__all__ = [
    "CaptureFactory",
    "DuckingFactory",
    "OrchestratorStats",
    "PipelineOrchestrator",
    "PlaybackFactory",
    "RingBufferFactory",
    "TranscriptRecord",
]
