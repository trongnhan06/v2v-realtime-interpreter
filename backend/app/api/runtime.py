"""Runtime container that wires the Sidecar's long-lived services for the REST layer.

``P4-T03`` will build the FastAPI lifespan, the WebSocket hubs and the CORS
middleware; this module only owns the dependency container those layers (and the
REST router from :mod:`app.api.routes`) share:

* :class:`AppSettings` -- validated ``V2V_*`` configuration.
* :class:`HardwareTelemetryCollector` -- live VRAM / CPU / RAM snapshots.
* :class:`AudioDiscoveryService` -- Windows endpoints and capturable meeting apps.
* :class:`PipelineOrchestrator` -- the one interpretation session.
* the optional ``llama-server`` manager plus ASR/TTS handles, used only to report
  loaded model labels and the llama health flag on ``GET /api/health``.

Nothing here caches a health payload: every call reads the live collector, so a
degraded GPU or a dead ``llama-server.exe`` shows up immediately.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Final

from app.api.glossary_store import GlossaryTopicStore, merge_glossary_entries
from app.audio.discovery import AudioDiscoveryService
from app.core.config import AppSettings
from app.core.schemas import (
    GlossaryTopicsResponse,
    HealthResponse,
    LoadedModelsDto,
    LoadGlossaryTopicResponse,
    SessionState,
    TtsVoicesResponse,
)
from app.core.telemetry import HardwareTelemetryCollector
from app.orchestrator import PipelineOrchestrator
from app.pipeline.tts import catalog_voices

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

SIDECAR_VERSION: Final[str] = "0.1.0"


class SidecarRuntime:
    """Long-lived Sidecar dependencies shared by the REST routes (and ``P4-T03``)."""

    def __init__(
        self,
        *,
        settings: AppSettings,
        telemetry: HardwareTelemetryCollector,
        discovery: AudioDiscoveryService,
        orchestrator: PipelineOrchestrator,
        llama_server: Any | None = None,
        asr_model_label: str | None = None,
        mt_model_label: str | None = None,
        asr_worker: Any | None = None,
        tts_router: Any | None = None,
        glossary_store: GlossaryTopicStore | None = None,
        sidecar_version: str = SIDECAR_VERSION,
    ) -> None:
        self.settings = settings
        self.telemetry = telemetry
        self.discovery = discovery
        self.orchestrator = orchestrator
        self.llama_server = llama_server
        self.asr_worker = asr_worker
        self.tts_router = tts_router
        repo_root = getattr(settings, "repo_root", None)
        self.glossary_store = (
            glossary_store
            if glossary_store is not None
            else GlossaryTopicStore(
                (Path(repo_root) / "glossaries") if repo_root is not None else None
            )
        )
        self.sidecar_version = sidecar_version
        self._asr_model_label = asr_model_label
        self._mt_model_label = mt_model_label

    def set_asr_model_label(self, label: str | None) -> None:
        """Point ``GET /api/health`` at the currently resident ASR model (hot-swap safe)."""
        self._asr_model_label = label

    def list_tts_voices(self) -> TtsVoicesResponse:
        """Return the curated local CPU TTS voice catalog for ``GET /api/tts/voices``."""
        router = self.tts_router
        lister = getattr(router, "list_voices", None)
        voices = lister() if callable(lister) else catalog_voices()
        return TtsVoicesResponse(voices=list(voices))

    def list_glossary_topics(self) -> GlossaryTopicsResponse:
        """Return available domain glossary packs for ``GET /api/glossary/topics``."""
        return GlossaryTopicsResponse(topics=self.glossary_store.list_topics())

    def load_glossary_topic(
        self, topic_query: str, *, merge: bool = True
    ) -> LoadGlossaryTopicResponse:
        """Load a domain glossary pack and apply it to the active orchestrator."""
        cleaned = str(topic_query or "").strip()
        if not cleaned:
            raise ValueError("topic must not be empty")
        loaded = self.glossary_store.find_topic(cleaned)
        if loaded is None:
            raise KeyError(f"Unknown glossary topic {cleaned!r}")
        existing = self.orchestrator.get_glossary()
        combined, added_count = merge_glossary_entries(
            existing, loaded.entries, merge=merge
        )
        applied = self.orchestrator.set_glossary(combined)
        return LoadGlossaryTopicResponse(
            topic=loaded.summary,
            entries=list(applied),
            added_count=added_count,
        )

    async def build_health_response(self) -> HealthResponse:
        """Assemble ``GET /api/health`` from live hardware and model state."""
        snapshot = await asyncio.to_thread(self.telemetry.snapshot)
        llama_ready = await self._llama_is_healthy()
        tts_vi, tts_en_zh = self._tts_model_labels()
        loaded_models = LoadedModelsDto(
            asr=self._asr_model_label if self._asr_is_loaded() else None,
            mt=self._mt_model_label if llama_ready else None,
            tts_vi=tts_vi,
            tts_en_zh=tts_en_zh,
        )
        session_state = self.orchestrator.session_status().state
        return HealthResponse(
            status="degraded" if session_state is SessionState.ERROR else "ok",
            sidecar_version=self.sidecar_version,
            session_state=session_state,
            llama_server_ready=llama_ready,
            loaded_models=loaded_models,
            telemetry=snapshot,
        )

    async def _llama_is_healthy(self) -> bool:
        server = self.llama_server
        if server is None:
            return False
        try:
            return bool(await server.is_healthy())
        except Exception as exc:
            _LOGGER.warning("llama-server health probe failed: %s", exc)
            return False

    def _asr_is_loaded(self) -> bool:
        return bool(getattr(self.asr_worker, "is_loaded", False))

    def _tts_model_labels(self) -> tuple[str | None, str | None]:
        router = self.tts_router
        if router is None:
            return None, None
        try:
            labels = router.loaded_model_labels()
        except Exception as exc:
            _LOGGER.warning("TTS model label probe failed: %s", exc)
            return None, None
        if not isinstance(labels, tuple) or len(labels) != 2:
            return None, None
        tts_vi, tts_en_zh = labels
        return (
            tts_vi if isinstance(tts_vi, str) else None,
            tts_en_zh if isinstance(tts_en_zh, str) else None,
        )


__all__ = [
    "SIDECAR_VERSION",
    "SidecarRuntime",
]
