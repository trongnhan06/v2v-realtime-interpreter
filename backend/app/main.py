"""FastAPI application factory, strict localhost CORS and process lifespan.

``uvicorn app.main:app --host 127.0.0.1 --port 8001`` (run from ``D:\\BTL\\backend``)
serves the Python AI Engine Sidecar. Importing this module is deliberately
cheap: :func:`build_production_runtime` only *constructs* the long-lived objects,
so ``import app.main`` allocates **0 MB of VRAM** and spawns **no**
``llama-server.exe``. Models are loaded and the MT process is started inside the
ASGI lifespan (``preload_models=True``), and every resource is released in the
``finally`` block of that lifespan -- even when startup degrades because a model
or CUDA is missing.

The CORS policy only trusts the local Blazor cockpit (``settings.web_origin``,
``http://localhost:5000`` and ``http://127.0.0.1:5000``); the wildcard is never
emitted, so a foreign origin cannot read Sidecar responses from a browser.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Final, cast

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import DEFAULT_TELEMETRY_INTERVAL_S, SidecarRuntime, create_rest_router
from app.api.websockets import create_ws_router
from app.audio.discovery import AudioDiscoveryService
from app.audio.speaker_separation import OverlappedSpeechSeparator
from app.core.config import AppSettings
from app.core.power import (
    PowerProfile,
    PowerProfileWatcher,
    detect_hardware_tier,
    detect_p_core_count,
    disable_process_eco_qos,
    query_power_status,
    resolve_runtime_power_profile,
)
from app.core.telemetry import HardwareTelemetryCollector
from app.orchestrator import PipelineOrchestrator
from app.pipeline import (
    DEFAULT_ASR_MODEL_SUBPATH,
    LOCKED_COMPUTE_TYPE,
    CpuTtsRouter,
    DualModeVadEndpointing,
    LlamaMtClient,
    LlamaServerConfig,
    LlamaServerManager,
    SlidingContextManager,
    StreamingAsrWorker,
)
from app.pipeline.asr import BATTERY_ASR_MODEL_SUBPATH
from app.pipeline.diarization import (
    EMBEDDING_MODEL_SUBPATH,
    SEGMENTATION_MODEL_SUBPATH,
    OnlineSpeakerDiarizer,
    PyannoteOverlapDetector,
)

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

_APP_TITLE: Final[str] = "V2V Realtime Interpreter Sidecar"
_ASR_MODEL_LABEL: Final[str] = f"{DEFAULT_ASR_MODEL_SUBPATH.name}:{LOCKED_COMPUTE_TYPE}"
_MT_MODEL_FILENAME: Final[str] = "HY-MT1.5-1.8B-Q4_K_M.gguf"
_MT_MODEL_LABEL: Final[str] = "HY-MT1.5-1.8B-Q4_K_M"
_LOCALHOST_ORIGINS: Final[tuple[str, ...]] = (
    "http://localhost:5000",
    "http://127.0.0.1:5000",
)


def allowed_cors_origins(settings: AppSettings) -> list[str]:
    """Return the trusted browser origins, de-duplicated and never ``"*"``."""
    configured = settings.web_origin.strip().rstrip("/")
    origins: list[str] = []
    for candidate in (configured, *_LOCALHOST_ORIGINS):
        if not candidate or candidate == "*" or candidate in origins:
            continue
        origins.append(candidate)
    if configured == "*":
        _LOGGER.warning(
            "V2V_WEB_ORIGIN='*' is ignored: only the local Blazor cockpit is trusted."
        )
    return origins


def _resolve_asr_selection(
    settings: AppSettings, profile: PowerProfile
) -> tuple[Path, str]:
    """Pick the ASR model directory and ``GET /api/health`` label for ``profile``.

    ``ADR-007``: on battery the Sidecar prefers the downloaded
    ``faster-whisper-small`` ``int8`` tier (3.3x smaller encoder, ~1 GB less VRAM)
    and falls back to ``large-v3-turbo`` whenever the small model is missing.
    """
    battery_dir = settings.models_dir / BATTERY_ASR_MODEL_SUBPATH
    if profile == "battery" and (battery_dir / "model.bin").is_file():
        return battery_dir, f"{BATTERY_ASR_MODEL_SUBPATH.name}:{LOCKED_COMPUTE_TYPE}"
    return settings.models_dir / DEFAULT_ASR_MODEL_SUBPATH, _ASR_MODEL_LABEL


def build_production_runtime(settings: AppSettings | None = None) -> SidecarRuntime:
    """Wire the real Sidecar services without loading a model or spawning a process."""
    active_settings = AppSettings() if settings is None else settings
    power_status = query_power_status()
    active_profile = resolve_runtime_power_profile(
        active_settings.power_profile, power_status=power_status
    )
    eco_qos_disabled = disable_process_eco_qos()
    p_cores = detect_p_core_count()
    telemetry = HardwareTelemetryCollector(vram_budget_mb=active_settings.vram_budget_mb)
    vram_total_mb: float | None = None
    with suppress(Exception):
        snapshot = telemetry.snapshot()
        reported_total = float(snapshot.vram_total_mb)
        if reported_total > 0.0:
            vram_total_mb = reported_total
    tier = detect_hardware_tier(
        power_profile=active_settings.power_profile,
        device_preference=active_settings.device_preference,
        power_status=power_status,
        vram_total_mb=vram_total_mb,
    )

    if tier == "gpu_ac":
        asr_model_dir, asr_model_label = _resolve_asr_selection(active_settings, "ac")
        asr_device = "cuda"
        asr_cpu_threads = 0
        skip_partial_asr = False
        n_gpu_layers = 99
    elif tier == "gpu_battery":
        asr_model_dir, asr_model_label = _resolve_asr_selection(active_settings, "battery")
        asr_device = "cuda"
        asr_cpu_threads = 0
        skip_partial_asr = True
        n_gpu_layers = 99
    else:
        asr_model_dir, asr_model_label = _resolve_asr_selection(active_settings, "battery")
        asr_device = "cpu"
        asr_cpu_threads = p_cores
        skip_partial_asr = True
        n_gpu_layers = 0

    _LOGGER.info(
        "Hardware tier=%s device_pref=%s | power=%s (AC=%s, battery=%s%%, saver=%s) | "
        "VRAM total=%s MB | P-cores=%d | ASR=%s (%s, threads=%d) | partial-ASR=%s",
        tier,
        active_settings.device_preference,
        active_profile,
        power_status.on_ac_power,
        power_status.battery_percent,
        power_status.power_saver,
        vram_total_mb,
        p_cores,
        asr_model_label,
        asr_device,
        asr_cpu_threads,
        "skipped" if skip_partial_asr else "enabled",
    )
    discovery = AudioDiscoveryService()
    vad = DualModeVadEndpointing()
    asr_worker = StreamingAsrWorker(
        model_path=asr_model_dir,
        device=asr_device,
        cpu_threads=asr_cpu_threads,
    )
    llama_server = LlamaServerManager(
        LlamaServerConfig(
            executable_path=active_settings.llama_server_exe,
            model_path=active_settings.models_dir / "mt" / _MT_MODEL_FILENAME,
            host=active_settings.llama_host,
            port=active_settings.llama_port,
            ctx_size=active_settings.llama_ctx_size,
            n_gpu_layers=n_gpu_layers,
            cache_type_k="q8_0",
            cache_type_v="q8_0",
            threads=p_cores,
        )
    )
    mt_client = LlamaMtClient(
        base_url=f"http://{active_settings.llama_host}:{active_settings.llama_port}",
        server_manager=llama_server,
        dynamic_max_tokens=True,
    )
    # ``ADR-012`` Pillar 1: use all 6 physical P-cores for CPU TTS on GPU tiers;
    # the ``cpu_edge`` fallback keeps its historical 4-thread budget.
    tts_threads = min(6, p_cores) if tier != "cpu_edge" else min(4, p_cores)
    tts_router = CpuTtsRouter(
        models_dir=active_settings.models_dir / "tts",
        num_threads=tts_threads,
    )
    # ``ADR-012``: CPU-only diarization/separation objects are lazy (no model is
    # loaded until a session enables ``diarize`` / ``focusDominant``).
    overlap_detector = PyannoteOverlapDetector(
        model_path=active_settings.models_dir / SEGMENTATION_MODEL_SUBPATH
    )
    diarizer = OnlineSpeakerDiarizer(
        model_path=active_settings.models_dir / EMBEDDING_MODEL_SUBPATH
    )
    speaker_separator = OverlappedSpeechSeparator()
    orchestrator = PipelineOrchestrator(
        vad=vad,
        asr_worker=asr_worker,
        mt_client=mt_client,
        tts_router=tts_router,
        context_manager=SlidingContextManager(
            max_sentences=active_settings.sliding_context_sentences
        ),
        skip_partial_asr=skip_partial_asr,
        diarizer=diarizer,
        overlap_detector=overlap_detector,
        speaker_separator=speaker_separator,
    )
    runtime = SidecarRuntime(
        settings=active_settings,
        telemetry=telemetry,
        discovery=discovery,
        orchestrator=orchestrator,
        llama_server=llama_server,
        asr_worker=asr_worker,
        tts_router=tts_router,
        asr_model_label=asr_model_label,
        mt_model_label=_MT_MODEL_LABEL,
    )
    runtime.mt_client = mt_client  # type: ignore[attr-defined]
    runtime.diarizer = diarizer  # type: ignore[attr-defined]
    runtime.overlap_detector = overlap_detector  # type: ignore[attr-defined]
    runtime.power_state = {  # type: ignore[attr-defined]
        "on_ac_power": power_status.on_ac_power,
        "battery_percent": power_status.battery_percent,
        "power_saver": power_status.power_saver,
        "active_power_profile": active_profile,
        "compute_tier": tier,
        "p_cores": p_cores,
        "asr_device": asr_device,
        "asr_model": asr_model_label,
        "llama_kv_cache_type": "q8_0",
        "llama_threads": p_cores,
        "eco_qos_disabled": eco_qos_disabled,
        "skip_partial_asr": skip_partial_asr,
        "hot_swaps": 0,
    }
    return runtime


_PRELOAD_FAST_COMPLETE_GRACE_S: Final[float] = 0.05


async def _preload_models(runtime: SidecarRuntime) -> None:
    """Warm ASR, TTS and the MT server concurrently; a failing step degrades instead of aborting.

    ``ADR-012`` Pillar 1: the three heavy startup stages run in parallel so cold
    start is bounded by the slowest one, and once ``llama-server`` is healthy the
    MT prompt cache is prewarmed so Turn #1 already hits the KV cache. A stage
    that finishes inside the short grace window (already-warm or trivially fast)
    lets the next stage start in deterministic order; slower real loads overlap.
    """
    asr_worker = runtime.asr_worker
    tts_router = runtime.tts_router
    llama_server = runtime.llama_server

    async def _preload_asr() -> None:
        if asr_worker is None:
            return
        try:
            await asyncio.to_thread(asr_worker.load)
            _LOGGER.info("ASR model loaded")
        except Exception:
            _LOGGER.exception("ASR model load failed; the Sidecar starts in degraded mode")

    async def _preload_tts() -> None:
        if tts_router is None:
            return
        try:
            await asyncio.to_thread(tts_router.load)
            await asyncio.to_thread(tts_router.prewarm)
            _LOGGER.info("TTS voices loaded and prewarmed")
        except Exception:
            _LOGGER.exception("TTS load/prewarm failed; the Sidecar starts in degraded mode")

    async def _preload_llama() -> None:
        if llama_server is None:
            return
        try:
            await llama_server.start()
            _LOGGER.info("llama-server started at %s", llama_server.base_url)
        except Exception:
            _LOGGER.exception("llama-server start failed; MT starts in degraded mode")
            return
        mt_client = _resolve_mt_client(runtime)
        prewarm = getattr(mt_client, "prewarm_prompt_cache", None)
        if not callable(prewarm):
            return
        try:
            warmed = await prewarm()
            _LOGGER.info(
                "MT prompt cache prewarm %s",
                "ready (Turn #1 KV hit expected)" if warmed else "skipped (degraded)",
            )
        except Exception:
            _LOGGER.exception("MT prompt cache prewarm failed; MT stays warm-on-demand")

    tasks: list[asyncio.Task[None]] = []
    for job in (_preload_asr, _preload_tts, _preload_llama):
        task = asyncio.create_task(job(), name=f"preload-{job.__name__}")
        tasks.append(task)
        await asyncio.wait({task}, timeout=_PRELOAD_FAST_COMPLETE_GRACE_S)
    await asyncio.gather(*tasks, return_exceptions=True)


async def _run_cleanup_step(label: str, step: Callable[[], Awaitable[None]]) -> None:
    """Run one shutdown step; a failure is logged and never skips the following ones."""
    try:
        await step()
    except Exception:
        _LOGGER.exception("Sidecar shutdown step %r failed", label)


def _resolve_mt_client(runtime: SidecarRuntime) -> Any | None:
    """Find the streaming MT client either on the runtime or inside the orchestrator."""
    client = getattr(runtime, "mt_client", None)
    if client is None:
        client = getattr(runtime.orchestrator, "_mt_client", None)
    return client


async def _shutdown_runtime(runtime: SidecarRuntime) -> None:
    """Release every Sidecar resource in the frozen order; each step is isolated."""
    power_watcher = getattr(runtime, "power_watcher", None)
    if power_watcher is not None:
        await _run_cleanup_step("power_profile_watcher.stop", power_watcher.stop)
        runtime.power_watcher = None  # type: ignore[attr-defined]

    await _run_cleanup_step("orchestrator.stop_session", runtime.orchestrator.stop_session)

    mt_client = _resolve_mt_client(runtime)
    if mt_client is not None:
        await _run_cleanup_step("mt_client.close", mt_client.close)

    if runtime.llama_server is not None:
        await _run_cleanup_step("llama_server.close", runtime.llama_server.close)

    if runtime.asr_worker is not None:
        asr_worker = runtime.asr_worker
        await _run_cleanup_step(
            "asr_worker.unload", lambda: asyncio.to_thread(asr_worker.unload)
        )

    if runtime.tts_router is not None:
        tts_router = runtime.tts_router
        await _run_cleanup_step(
            "tts_router.unload", lambda: asyncio.to_thread(tts_router.unload)
        )

    diarizer = getattr(runtime, "diarizer", None) or getattr(
        runtime.orchestrator, "_diarizer", None
    )
    if diarizer is not None:
        diarizer_unload = getattr(diarizer, "unload", None)
        if callable(diarizer_unload):
            await _run_cleanup_step(
                "diarizer.unload", lambda: asyncio.to_thread(diarizer_unload)
            )

    overlap_detector = getattr(runtime, "overlap_detector", None) or getattr(
        runtime.orchestrator, "_overlap_detector", None
    )
    if overlap_detector is not None:
        detector_unload = getattr(overlap_detector, "unload", None)
        if callable(detector_unload):
            await _run_cleanup_step(
                "overlap_detector.unload", lambda: asyncio.to_thread(detector_unload)
            )

    telemetry = runtime.telemetry
    if telemetry is not None:
        await _run_cleanup_step(
            "telemetry.close", lambda: asyncio.to_thread(telemetry.close)
        )

    _LOGGER.info("Sidecar shutdown complete")


def create_app(
    *,
    runtime: SidecarRuntime | None = None,
    settings: AppSettings | None = None,
    preload_models: bool = True,
    telemetry_interval_s: float = DEFAULT_TELEMETRY_INTERVAL_S,
) -> FastAPI:
    """Build the Sidecar application around ``runtime`` (or a production one)."""
    active_settings = (
        settings
        if settings is not None
        else (runtime.settings if runtime is not None else AppSettings())
    )
    active_runtime = runtime if runtime is not None else build_production_runtime(active_settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        sidecar: SidecarRuntime = application.state.runtime
        _LOGGER.info("Sidecar startup (preload_models=%s)", preload_models)
        hot_swap_lock = asyncio.Lock()

        async def _on_power_profile_change(new_profile: PowerProfile) -> None:
            """React to a live AC/battery transition within one event-loop turn."""
            sidecar.orchestrator.set_skip_partial_asr(new_profile == "battery")
            async with hot_swap_lock:
                worker = sidecar.asr_worker
                if worker is None:
                    return
                new_dir, new_label = _resolve_asr_selection(active_settings, new_profile)
                try:
                    swapped = await asyncio.to_thread(worker.switch_model, new_dir)
                except Exception:
                    _LOGGER.exception(
                        "ASR hot-swap to %s failed; keeping the current model", new_dir
                    )
                    return
                sidecar.set_asr_model_label(new_label)
                state = getattr(sidecar, "power_state", None)
                if isinstance(state, dict):
                    state["active_power_profile"] = new_profile
                    state["on_ac_power"] = new_profile == "ac"
                    state["compute_tier"] = (
                        "gpu_ac" if new_profile == "ac" else "gpu_battery"
                    )
                    state["asr_model"] = new_label
                    state["skip_partial_asr"] = new_profile == "battery"
                    if swapped:
                        state["hot_swaps"] = int(state.get("hot_swaps", 0)) + 1
                _LOGGER.info(
                    "Power transition -> %s: skip_partial_asr=%s | ASR hot-swap=%s (%s)",
                    new_profile,
                    new_profile == "battery",
                    "applied" if swapped else "unchanged",
                    new_label,
                )

        def _start_power_watcher() -> None:
            state = getattr(sidecar, "power_state", None)
            if not isinstance(state, dict):
                return
            tier = state.get("compute_tier")
            initial = state.get("active_power_profile")
            if (
                active_settings.power_profile != "auto"
                or tier not in {"gpu_ac", "gpu_battery"}
                or initial not in {"ac", "battery"}
                or sidecar.asr_worker is None
            ):
                return
            watcher = PowerProfileWatcher(
                cast(PowerProfile, initial),
                _on_power_profile_change,
                poll_interval_s=2.0,
                ac_hysteresis_s=5.0,
            )
            sidecar.power_watcher = watcher  # type: ignore[attr-defined]
            watcher.start()
            _LOGGER.info(
                "PowerProfileWatcher started (initial=%s, poll=2.0 s, AC hysteresis=5.0 s)",
                initial,
            )

        try:
            if preload_models:
                await _preload_models(sidecar)
                _start_power_watcher()
            yield
        finally:
            await _shutdown_runtime(sidecar)

    application = FastAPI(
        title=_APP_TITLE,
        version=active_runtime.sidecar_version,
        lifespan=lifespan,
    )
    application.state.runtime = active_runtime
    application.state.settings = active_settings
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_cors_origins(active_settings),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(create_rest_router(active_runtime))
    application.include_router(
        create_ws_router(active_runtime, telemetry_interval_s=telemetry_interval_s)
    )
    return application


app = create_app()


__all__ = [
    "app",
    "allowed_cors_origins",
    "build_production_runtime",
    "create_app",
]
