"""WebSocket, CORS and lifespan contract tests for the Sidecar (``P4-T03``).

The real WebSocket hubs from :func:`app.api.create_ws_router` are mounted on a
real ``FastAPI`` app and driven through ``fastapi.testclient.TestClient``: the
handshake, the immediate and periodic telemetry frames, orchestrator event
forwarding, binary audio ingress and the ``unsubscribe_events`` cleanup are all
exercised over the ASGI protocol without opening a socket. The lifespan tests
run the real ASGI lifespan against recording fakes, pinning the frozen startup
and shutdown order even when a step fails.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_sidecar_ws_and_app.py -v
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app.main as sidecar_module  # noqa: E402
from app.api import SidecarRuntime  # noqa: E402
from app.core.config import AppSettings  # noqa: E402
from app.core.schemas import (  # noqa: E402
    AudioSourceMode,
    LanguageCode,
    SessionConfigDto,
    SessionState,
    SessionStatusResponse,
    SidecarEventDto,
    SidecarEventType,
    SpeedMode,
    TelemetrySnapshotDto,
)
from app.main import allowed_cors_origins, create_app  # noqa: E402

ANCHOR = datetime(2026, 12, 13, 8, 0, 0, tzinfo=UTC)
STARTUP_ORDER = ["asr.load", "tts.load", "tts.prewarm", "llama.start"]

# ``app = create_app()`` in ``app.main`` builds the production runtime at import,
# and its telemetry collector holds NVML open for the life of the process. The P2
# contract tests assert that NVML is released once the last collector closes, so
# release this import-time collector during collection; every test below injects
# lightweight fakes instead of using the module-level app.
sidecar_module.app.state.runtime.telemetry.close()

SHUTDOWN_ORDER = [
    "orchestrator.stop_session",
    "mt_client.close",
    "llama.close",
    "asr.unload",
    "tts.unload",
    "telemetry.close",
]


# --------------------------------------------------------------------------------------
# Recording fakes
# --------------------------------------------------------------------------------------


def _idle_config() -> SessionConfigDto:
    return SessionConfigDto(
        source_mode=AudioSourceMode.MICROPHONE,
        source_lang=LanguageCode.EN,
        target_lang=LanguageCode.VI,
        speed_mode=SpeedMode.ULTRA_FAST,
        auto_ducking_enabled=True,
        ducking_level=0.3,
        adaptive_speed_enabled=True,
    )


class FakeTelemetry:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.snapshots = 0
        self.close_calls = 0

    def snapshot(self) -> TelemetrySnapshotDto:
        self.snapshots += 1
        return TelemetrySnapshotDto(
            timestamp=datetime.now(UTC),
            gpu_name="Fake GPU",
            vram_used_mb=512.0,
            vram_total_mb=6144.0,
            vram_budget_mb=4800.0,
            cpu_percent=12.5,
            ram_used_gb=8.0,
            ram_total_gb=32.0,
        )

    def close(self) -> None:
        self.calls.append("telemetry.close")
        self.close_calls += 1


class FakeAsrWorker:
    def __init__(self, calls: list[str], *, fail_load: bool = False) -> None:
        self.calls = calls
        self.fail_load = fail_load
        self.loaded = False

    @property
    def is_loaded(self) -> bool:
        return self.loaded

    def load(self) -> None:
        self.calls.append("asr.load")
        if self.fail_load:
            raise RuntimeError("ASR model weights are missing")
        self.loaded = True

    def unload(self) -> None:
        self.calls.append("asr.unload")
        self.loaded = False


class FakeTtsRouter:
    def __init__(self, calls: list[str], *, fail_prewarm: bool = False) -> None:
        self.calls = calls
        self.fail_prewarm = fail_prewarm

    def load(self) -> None:
        self.calls.append("tts.load")

    def prewarm(self) -> None:
        self.calls.append("tts.prewarm")
        if self.fail_prewarm:
            raise RuntimeError("prewarm synthesis failed")

    def unload(self) -> None:
        self.calls.append("tts.unload")

    def loaded_model_labels(self) -> tuple[str | None, str | None]:
        return None, None


class FakeLlamaServer:
    base_url = "http://127.0.0.1:8081"

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    async def start(self) -> None:
        self.calls.append("llama.start")

    async def close(self) -> None:
        self.calls.append("llama.close")

    async def is_healthy(self) -> bool:
        return False


class FakeMtClient:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    async def close(self) -> None:
        self.calls.append("mt_client.close")


class FakeOrchestrator:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.queues: list[asyncio.Queue[SidecarEventDto]] = []
        self.loop: asyncio.AbstractEventLoop | None = None
        self.unsubscribed: list[asyncio.Queue[SidecarEventDto]] = []
        self.ingested: list[bytes] = []
        self.fail_stop: Exception | None = None

    def subscribe_events(self) -> asyncio.Queue[SidecarEventDto]:
        queue: asyncio.Queue[SidecarEventDto] = asyncio.Queue(maxsize=32)
        self.loop = asyncio.get_running_loop()
        self.queues.append(queue)
        return queue

    def unsubscribe_events(self, queue: asyncio.Queue[SidecarEventDto]) -> None:
        self.unsubscribed.append(queue)
        if queue in self.queues:
            self.queues.remove(queue)

    def ingest_browser_pcm16(self, data: bytes | bytearray | memoryview) -> int:
        payload = bytes(data)
        self.ingested.append(payload)
        return len(payload)

    async def stop_session(self) -> None:
        self.calls.append("orchestrator.stop_session")
        if self.fail_stop is not None:
            raise self.fail_stop

    def session_status(self) -> SessionStatusResponse:
        return SessionStatusResponse(
            state=SessionState.IDLE,
            session_id="",
            config=_idle_config(),
            started_at=ANCHOR,
        )


@dataclass
class Harness:
    runtime: SidecarRuntime
    calls: list[str]
    telemetry: FakeTelemetry
    orchestrator: FakeOrchestrator
    asr: FakeAsrWorker
    tts: FakeTtsRouter
    llama: FakeLlamaServer
    mt_client: FakeMtClient


def build_harness(*, asr_fail: bool = False, tts_fail: bool = False) -> Harness:
    calls: list[str] = []
    telemetry = FakeTelemetry(calls)
    orchestrator = FakeOrchestrator(calls)
    asr = FakeAsrWorker(calls, fail_load=asr_fail)
    tts = FakeTtsRouter(calls, fail_prewarm=tts_fail)
    llama = FakeLlamaServer(calls)
    mt_client = FakeMtClient(calls)
    runtime = SidecarRuntime(
        settings=AppSettings(),
        telemetry=telemetry,
        discovery=object(),
        orchestrator=orchestrator,
        llama_server=llama,
        asr_worker=asr,
        tts_router=tts,
    )
    runtime.mt_client = mt_client  # type: ignore[attr-defined]
    return Harness(runtime, calls, telemetry, orchestrator, asr, tts, llama, mt_client)


def _app(harness: Harness, *, preload_models: bool = False, interval_s: float = 60.0) -> FastAPI:
    return create_app(
        runtime=harness.runtime,
        preload_models=preload_models,
        telemetry_interval_s=interval_s,
    )


def _event(sequence: int, *, event_type: SidecarEventType, text: str) -> SidecarEventDto:
    return SidecarEventDto(
        event_type=event_type,
        timestamp=datetime.now(UTC),
        utterance_id=f"utt-{sequence}",
        sequence=sequence,
        source_lang=LanguageCode.EN,
        target_lang=LanguageCode.VI,
        source_text="Hello",
        translated_text=text,
        is_final=True,
    )


def _push(harness: Harness, event: SidecarEventDto, index: int = -1) -> None:
    queue = harness.orchestrator.queues[index]
    loop = harness.orchestrator.loop
    assert loop is not None
    asyncio.run_coroutine_threadsafe(queue.put(event), loop).result(timeout=5.0)


def _wait_for(predicate: Callable[[], bool], timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# --------------------------------------------------------------------------------------
# CORS policy & app wiring
# --------------------------------------------------------------------------------------


def test_allowed_cors_origins_dedupes_and_strips_trailing_slash() -> None:
    settings = AppSettings(web_origin="http://localhost:5000/")
    assert allowed_cors_origins(settings) == [
        "http://localhost:5000",
        "http://127.0.0.1:5000",
    ]


def test_allowed_cors_origins_never_allow_wildcard() -> None:
    origins = allowed_cors_origins(AppSettings(web_origin="*"))
    assert "*" not in origins
    assert origins == ["http://localhost:5000", "http://127.0.0.1:5000"]


def test_application_mounts_rest_and_websocket_hubs() -> None:
    application = _app(build_harness())
    assert {"/api/health", "/api/session/status"} <= set(application.openapi()["paths"])
    with TestClient(application) as client:
        with client.websocket_connect("/ws/events") as websocket:
            assert websocket.receive_json()["eventType"] == "telemetry"
        with client.websocket_connect("/ws/audio-in") as websocket:
            websocket.send_text("ping")


def test_create_app_rejects_non_positive_telemetry_interval() -> None:
    with pytest.raises(ValueError, match="telemetry_interval_s"):
        _app(build_harness(), interval_s=0.0)


@pytest.mark.parametrize(
    "origin", ["http://localhost:5000", "http://127.0.0.1:5000"]
)
def test_cors_preflight_allows_both_local_origins(origin: str) -> None:
    with TestClient(_app(build_harness())) as client:
        response = client.options(
            "/api/health",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"


def test_cors_preflight_rejects_unknown_origin() -> None:
    with TestClient(_app(build_harness())) as client:
        response = client.options(
            "/api/health",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
    assert "access-control-allow-origin" not in response.headers


def test_simple_request_from_trusted_origin_is_allowed() -> None:
    with TestClient(_app(build_harness())) as client:
        response = client.get(
            "/api/health", headers={"Origin": "http://localhost:5000"}
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5000"
    assert response.json()["sessionState"] == "idle"
    assert response.json()["telemetry"]["vramUsedMb"] == 512.0


# --------------------------------------------------------------------------------------
# Lifespan startup / shutdown
# --------------------------------------------------------------------------------------


async def test_lifespan_startup_preloads_models_in_order() -> None:
    harness = build_harness()
    application = _app(harness, preload_models=True)

    async with application.router.lifespan_context(application):
        assert harness.calls == STARTUP_ORDER
        assert harness.asr.loaded is True

    assert harness.calls == [*STARTUP_ORDER, *SHUTDOWN_ORDER]
    assert harness.asr.loaded is False
    assert harness.telemetry.close_calls == 1


async def test_lifespan_shutdown_without_preload_releases_everything() -> None:
    harness = build_harness()
    application = _app(harness, preload_models=False)

    async with application.router.lifespan_context(application):
        assert harness.calls == []

    assert harness.calls == SHUTDOWN_ORDER


async def test_lifespan_isolates_a_failing_shutdown_step() -> None:
    harness = build_harness()
    harness.orchestrator.fail_stop = RuntimeError("session teardown exploded")
    application = _app(harness, preload_models=False)

    async with application.router.lifespan_context(application):
        pass

    assert harness.calls == SHUTDOWN_ORDER


async def test_lifespan_degrades_when_asr_load_fails() -> None:
    harness = build_harness(asr_fail=True)
    application = _app(harness, preload_models=True)

    async with application.router.lifespan_context(application):
        assert harness.calls[:4] == STARTUP_ORDER
        assert harness.asr.loaded is False
        assert harness.telemetry.snapshots == 0

    assert harness.calls[-1] == "telemetry.close"


async def test_lifespan_continues_when_tts_prewarm_fails() -> None:
    harness = build_harness(tts_fail=True)
    application = _app(harness, preload_models=True)

    async with application.router.lifespan_context(application):
        assert harness.calls == STARTUP_ORDER

    assert harness.calls == [*STARTUP_ORDER, *SHUTDOWN_ORDER]


# --------------------------------------------------------------------------------------
# WS /ws/events
# --------------------------------------------------------------------------------------


def test_ws_events_sends_initial_camel_case_telemetry() -> None:
    harness = build_harness()
    with TestClient(_app(harness)) as client, client.websocket_connect(
        "/ws/events"
    ) as websocket:
        frame = websocket.receive_json()

    assert frame["eventType"] == "telemetry"
    assert frame["sequence"] == 1
    assert frame["sourceText"] is None
    assert frame["telemetry"]["gpuName"] == "Fake GPU"
    assert frame["telemetry"]["vramUsedMb"] == 512.0
    assert "vram_used_mb" not in frame["telemetry"]


def test_ws_events_forwards_orchestrator_events() -> None:
    harness = build_harness()
    event = _event(42, event_type=SidecarEventType.FINAL_MT, text="Xin chào")
    with TestClient(_app(harness)) as client, client.websocket_connect(
        "/ws/events"
    ) as websocket:
        assert websocket.receive_json()["eventType"] == "telemetry"
        _push(harness, event)
        forwarded = websocket.receive_json()

    assert forwarded["eventType"] == "finalMt"
    assert forwarded["sequence"] == 42
    assert forwarded["translatedText"] == "Xin chào"
    assert forwarded["targetLang"] == "vi"
    assert forwarded["telemetry"] is None


def test_ws_events_streams_periodic_telemetry_with_increasing_sequence() -> None:
    harness = build_harness()
    application = _app(harness, interval_s=0.05)
    with TestClient(application) as client, client.websocket_connect(
        "/ws/events"
    ) as websocket:
        frames = [websocket.receive_json() for _ in range(3)]

    assert [frame["eventType"] for frame in frames] == ["telemetry"] * 3
    assert [frame["sequence"] for frame in frames] == [1, 2, 3]
    assert harness.telemetry.snapshots >= 3


def test_ws_events_unsubscribes_queue_on_disconnect() -> None:
    harness = build_harness()
    with TestClient(_app(harness)) as client:
        with client.websocket_connect("/ws/events") as websocket:
            websocket.receive_json()
            assert len(harness.orchestrator.queues) == 1
        assert _wait_for(lambda: len(harness.orchestrator.unsubscribed) == 1)

    assert harness.orchestrator.queues == []
    assert harness.orchestrator.unsubscribed[0] is not None


def test_ws_events_supports_multiple_clients() -> None:
    harness = build_harness()
    first_event = _event(100, event_type=SidecarEventType.PARTIAL_ASR, text="one")
    second_event = _event(200, event_type=SidecarEventType.FINAL_ASR, text="two")
    with TestClient(_app(harness)) as client:
        with client.websocket_connect(
            "/ws/events"
        ) as first_ws, client.websocket_connect("/ws/events") as second_ws:
            assert first_ws.receive_json()["eventType"] == "telemetry"
            assert second_ws.receive_json()["eventType"] == "telemetry"
            assert len(harness.orchestrator.queues) == 2

            _push(harness, first_event, index=0)
            _push(harness, second_event, index=1)
            assert first_ws.receive_json()["sequence"] == 100
            assert second_ws.receive_json()["sequence"] == 200

        assert _wait_for(lambda: len(harness.orchestrator.unsubscribed) == 2)

    assert harness.orchestrator.queues == []


# --------------------------------------------------------------------------------------
# WS /ws/audio-in
# --------------------------------------------------------------------------------------


def test_ws_audio_in_ingests_binary_pcm16_chunks() -> None:
    harness = build_harness()
    first_chunk = bytes(range(256)) * 4
    second_chunk = b"\x01\x00" * 512
    assert len(first_chunk) == 1024 and len(second_chunk) == 1024

    with TestClient(_app(harness)) as client, client.websocket_connect(
        "/ws/audio-in"
    ) as websocket:
        websocket.send_bytes(first_chunk)
        websocket.send_bytes(second_chunk)
        assert _wait_for(lambda: len(harness.orchestrator.ingested) == 2)
        # Leaving the block must terminate the pump without an unhandled error.
    assert harness.orchestrator.ingested == [first_chunk, second_chunk]


def test_ws_audio_in_ignores_text_keepalive_without_dropping_audio() -> None:
    harness = build_harness()
    chunk = b"\x02\x00" * 512

    with TestClient(_app(harness)) as client, client.websocket_connect(
        "/ws/audio-in"
    ) as websocket:
        websocket.send_text("ping")
        websocket.send_text("keepalive")
        websocket.send_bytes(chunk)
        assert _wait_for(lambda: len(harness.orchestrator.ingested) == 1)

    assert harness.orchestrator.ingested == [chunk]


# --------------------------------------------------------------------------------------
# Import safety (0 MB VRAM, 0 llama-server process)
# --------------------------------------------------------------------------------------

_IMPORT_PROBE = """
import json
import os

from app.main import app

runtime = app.state.runtime
own_pid = os.getpid()
gpu_pids = None
try:
    import pynvml

    pynvml.nvmlInit()
    handle = pynvml.nvmlDeviceGetHandleByIndex(0)
    processes = pynvml.nvmlDeviceGetComputeRunningProcesses(handle)
    gpu_pids = sorted({int(proc.pid) for proc in processes})
    pynvml.nvmlShutdown()
except Exception:
    gpu_pids = None

print(json.dumps({
    "ownPid": own_pid,
    "gpuPids": gpu_pids,
    "llamaRunning": runtime.llama_server.status().running,
    "asrLoaded": runtime.asr_worker.is_loaded,
    "ttsLabels": list(runtime.tts_router.loaded_model_labels()),
    "restPaths": sorted(app.openapi()["paths"]),
}))
"""


def test_import_app_main_is_side_effect_free() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        cwd=str(REPO_ROOT / "backend"),
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])

    assert payload["llamaRunning"] is False
    assert payload["asrLoaded"] is False
    assert payload["ttsLabels"] == [None, None]
    assert "/api/health" in payload["restPaths"]
    if payload["gpuPids"] is not None:
        assert payload["ownPid"] not in payload["gpuPids"]
