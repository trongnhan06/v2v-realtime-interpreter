"""REST contract tests for the Python AI Engine Sidecar (``P4-T02``).

A real ``FastAPI()`` app mounts ``create_rest_router(runtime)`` and every test
drives it through ``httpx.AsyncClient(ASGITransport)``: no socket is opened.
The orchestrator / telemetry / discovery dependencies are lightweight fakes, so
the tests pin the HTTP status mapping, the strict ``camelCase`` wire keys and
the UTF-8 ``.txt`` / ``.md`` / ``.srt`` exports deterministically.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_sidecar_rest.py -v
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.api import (  # noqa: E402
    SIDECAR_VERSION,
    SidecarRuntime,
    create_rest_router,
    export_transcript,
    format_srt_timestamp,
)
from app.audio.capture import AudioCaptureError  # noqa: E402
from app.core.schemas import (  # noqa: E402
    AudioDeviceDto,
    AudioDevicesResponse,
    AudioProcessDto,
    AudioProcessesResponse,
    AudioSourceMode,
    GlossaryEntryDto,
    LanguageCode,
    SessionConfigDto,
    SessionState,
    SessionStatusResponse,
    SpeedMode,
    TelemetrySnapshotDto,
    TranscriptExportFormat,
    TtsVoiceDto,
)
from app.orchestrator import TranscriptRecord  # noqa: E402

EN = LanguageCode.EN
VI = LanguageCode.VI
ZH = LanguageCode.ZH
ANCHOR = datetime(2026, 12, 13, 7, 0, 0, tzinfo=UTC)


# --------------------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------------------


def _config(
    *,
    source_mode: AudioSourceMode = AudioSourceMode.MICROPHONE,
    target_process_pid: int | None = None,
    source_lang: LanguageCode = EN,
    target_lang: LanguageCode = VI,
    speed_mode: SpeedMode = SpeedMode.ULTRA_FAST,
    ducking_level: float = 0.3,
) -> SessionConfigDto:
    return SessionConfigDto(
        source_mode=source_mode,
        target_process_pid=target_process_pid,
        input_device_id=None,
        output_device_id=None,
        source_lang=source_lang,
        target_lang=target_lang,
        speed_mode=speed_mode,
        auto_ducking_enabled=True,
        ducking_level=ducking_level,
        adaptive_speed_enabled=True,
    )


class FakeOrchestrator:
    """Mirrors the real orchestrator's public REST-facing behaviour."""

    def __init__(self) -> None:
        self.state = SessionState.IDLE
        self.session_id = ""
        self.config = _config()
        self.started_at = ANCHOR
        self.error_message: str | None = None
        self.fail_start: Exception | None = None
        self.fail_update: Exception | None = None
        self.cancel_calls = 0
        self.glossary: list[GlossaryEntryDto] = []
        self.history: list[TranscriptRecord] = []

    def session_status(self) -> SessionStatusResponse:
        return SessionStatusResponse(
            state=self.state,
            session_id=self.session_id,
            config=self.config,
            started_at=self.started_at,
            error_message=self.error_message,
        )

    async def start_session(self, config: SessionConfigDto) -> SessionStatusResponse:
        if self.fail_start is not None:
            raise self.fail_start
        if self.state is SessionState.RUNNING:
            raise RuntimeError("Session already active")
        self.state = SessionState.RUNNING
        self.config = config
        self.session_id = "sess-test-0001"
        self.started_at = ANCHOR
        return self.session_status()

    async def stop_session(self) -> SessionStatusResponse:
        self.state = SessionState.IDLE
        return self.session_status()

    async def update_config(self, config: SessionConfigDto) -> SessionStatusResponse:
        if self.state is not SessionState.RUNNING:
            raise RuntimeError("No active session to update")
        if self.fail_update is not None:
            raise self.fail_update
        if config.source_mode != self.config.source_mode:
            raise ValueError(
                "source_mode cannot change while a session is running; stop and start again"
            )
        self.config = config
        return self.session_status()

    async def cancel_current_utterance(self) -> None:
        self.cancel_calls += 1

    def get_glossary(self) -> list[GlossaryEntryDto]:
        return list(self.glossary)

    def set_glossary(self, entries: Any) -> list[GlossaryEntryDto]:
        self.glossary = list(entries)
        return list(self.glossary)

    def get_transcript_history(self) -> list[TranscriptRecord]:
        return list(self.history)


class FakeTelemetry:
    def __init__(self, *, cpu_percent: float = 12.5) -> None:
        self._cpu_percent = cpu_percent

    def snapshot(self) -> TelemetrySnapshotDto:
        return TelemetrySnapshotDto(
            timestamp=ANCHOR,
            gpu_name="NVIDIA GeForce RTX 3050 6GB Laptop GPU",
            vram_used_mb=143.0,
            vram_total_mb=6144.0,
            vram_budget_mb=4800.0,
            cpu_percent=self._cpu_percent,
            ram_used_gb=7.4,
            ram_total_gb=15.71,
        )


class FakeDiscovery:
    def list_devices(self, *, prefer_wasapi: bool = True) -> AudioDevicesResponse:
        return AudioDevicesResponse(
            inputs=[
                AudioDeviceDto(
                    id=1,
                    name="Microphone Array",
                    host_api="Windows WASAPI",
                    channels=2,
                    default_sample_rate=48000,
                    is_default=True,
                )
            ],
            outputs=[
                AudioDeviceDto(
                    id=4,
                    name="Headphones (Realtek)",
                    host_api="Windows WASAPI",
                    channels=2,
                    default_sample_rate=48000,
                    is_default=True,
                )
            ],
        )

    def list_capturable_processes(
        self, *, include_all_audio_active: bool = True
    ) -> AudioProcessesResponse:
        return AudioProcessesResponse(
            processes=[
                AudioProcessDto(
                    pid=12345,
                    name="Zoom.exe",
                    display_name="Zoom Workplace",
                    is_audio_active=True,
                )
            ]
        )


class FakeLlamaServer:
    def __init__(self, *, healthy: bool = True, raises: bool = False) -> None:
        self._healthy = healthy
        self._raises = raises

    async def is_healthy(self) -> bool:
        if self._raises:
            raise RuntimeError("llama-server is unreachable")
        return self._healthy


class FakeAsrWorker:
    is_loaded = True


class FakeTtsRouter:
    def loaded_model_labels(self) -> tuple[str | None, str | None]:
        return (
            "sherpa-onnx:vits-piper-vi_VN-vais1000-medium",
            "sherpa-onnx:vits-piper-en_US-lessac-medium+vits-piper-zh_CN-huayan-medium",
        )

    def list_voices(self) -> list[TtsVoiceDto]:
        return [
            TtsVoiceDto(
                id="vi_piper_fast",
                language=VI,
                display_name="Vais1000 · Nữ chuẩn (Siêu nhanh)",
                engine="sherpa_piper",
                style="fast",
                is_default=True,
                available=True,
            ),
            TtsVoiceDto(
                id="vi_vieneu_xuantien",
                language=VI,
                display_name="Xuân Tiên · Nữ Bắc tin tức (Studio 24kHz)",
                engine="vieneu_tts",
                style="studio",
                is_default=False,
                available=True,
            ),
        ]


def _make_runtime(
    *,
    orchestrator: FakeOrchestrator | None = None,
    llama_server: Any = None,
    asr_worker: Any = None,
    tts_router: Any = None,
) -> tuple[SidecarRuntime, FakeOrchestrator]:
    orch = orchestrator if orchestrator is not None else FakeOrchestrator()
    runtime = SidecarRuntime(
        settings=object(),  # type: ignore[arg-type]  # the router never reads settings
        telemetry=FakeTelemetry(),  # type: ignore[arg-type]
        discovery=FakeDiscovery(),  # type: ignore[arg-type]
        orchestrator=orch,  # type: ignore[arg-type]
        llama_server=llama_server,
        asr_model_label="faster-whisper-large-v3-turbo",
        mt_model_label="HY-MT1.5-1.8B-Q4_K_M",
        asr_worker=FakeAsrWorker() if asr_worker is None else asr_worker,
        tts_router=FakeTtsRouter() if tts_router is None else tts_router,
    )
    return runtime, orch


def _client(runtime: SidecarRuntime) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(create_rest_router(runtime))
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://sidecar",
    )


def _assert_camel_case_keys(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            assert "_" not in key, f"snake_case key leaked into the wire payload: {key!r}"
            _assert_camel_case_keys(item)
    elif isinstance(value, list):
        for item in value:
            _assert_camel_case_keys(item)


def _record(
    sequence: int,
    start_seconds: float,
    end_seconds: float,
    source_text: str,
    translated_text: str,
) -> TranscriptRecord:
    return TranscriptRecord(
        utterance_id=f"utt-{sequence}",
        sequence=sequence,
        started_at=ANCHOR + timedelta(seconds=start_seconds),
        ended_at=ANCHOR + timedelta(seconds=end_seconds),
        source_lang=EN,
        target_lang=VI,
        source_text=source_text,
        translated_text=translated_text,
    )


# --------------------------------------------------------------------------------------
# Route inventory & health
# --------------------------------------------------------------------------------------


async def test_route_inventory_matches_frozen_contract() -> None:
    runtime, _ = _make_runtime()
    router = create_rest_router(runtime)

    routes = {
        (route.path, tuple(sorted(route.methods - {"HEAD"}))) for route in router.routes
    }
    assert len(routes) == 14
    assert routes == {
        ("/api/health", ("GET",)),
        ("/api/audio/devices", ("GET",)),
        ("/api/audio/processes", ("GET",)),
        ("/api/session/status", ("GET",)),
        ("/api/session/start", ("POST",)),
        ("/api/session/stop", ("POST",)),
        ("/api/session/config", ("PATCH",)),
        ("/api/session/cancel", ("POST",)),
        ("/api/glossary", ("GET",)),
        ("/api/glossary", ("PUT",)),
        ("/api/glossary/topics", ("GET",)),
        ("/api/glossary/topics/load", ("POST",)),
        ("/api/transcript/export", ("GET",)),
        ("/api/tts/voices", ("GET",)),
    }


async def test_health_returns_live_camel_case_payload() -> None:
    runtime, _ = _make_runtime(llama_server=FakeLlamaServer(healthy=True))
    async with _client(runtime) as client:
        response = await client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    _assert_camel_case_keys(payload)
    assert payload["status"] == "ok"
    assert payload["sidecarVersion"] == SIDECAR_VERSION
    assert payload["sessionState"] == "idle"
    assert payload["llamaServerReady"] is True
    assert payload["loadedModels"] == {
        "asr": "faster-whisper-large-v3-turbo",
        "mt": "HY-MT1.5-1.8B-Q4_K_M",
        "ttsVi": "sherpa-onnx:vits-piper-vi_VN-vais1000-medium",
        "ttsEnZh": (
            "sherpa-onnx:vits-piper-en_US-lessac-medium+vits-piper-zh_CN-huayan-medium"
        ),
    }
    assert payload["telemetry"]["gpuName"] == "NVIDIA GeForce RTX 3050 6GB Laptop GPU"
    assert payload["telemetry"]["vramBudgetMb"] == 4800.0
    assert payload["telemetry"]["cpuPercent"] == 12.5


async def test_health_reports_degraded_state_and_unhealthy_llama() -> None:
    orchestrator = FakeOrchestrator()
    orchestrator.state = SessionState.ERROR
    runtime, _ = _make_runtime(
        orchestrator=orchestrator,
        llama_server=FakeLlamaServer(raises=True),
    )
    async with _client(runtime) as client:
        response = await client.get("/api/health")

    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["sessionState"] == "error"
    assert payload["llamaServerReady"] is False
    assert payload["loadedModels"]["mt"] is None
    assert payload["loadedModels"]["asr"] == "faster-whisper-large-v3-turbo"


# --------------------------------------------------------------------------------------
# Audio discovery
# --------------------------------------------------------------------------------------


async def test_audio_devices_are_camel_case() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/audio/devices")

    assert response.status_code == 200
    payload = response.json()
    _assert_camel_case_keys(payload)
    assert payload["inputs"][0] == {
        "id": 1,
        "name": "Microphone Array",
        "hostApi": "Windows WASAPI",
        "channels": 2,
        "defaultSampleRate": 48000,
        "isDefault": True,
    }
    assert payload["outputs"][0]["name"] == "Headphones (Realtek)"


async def test_audio_processes_are_camel_case() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/audio/processes")

    payload = response.json()
    _assert_camel_case_keys(payload)
    assert payload["processes"][0] == {
        "pid": 12345,
        "name": "Zoom.exe",
        "displayName": "Zoom Workplace",
        "isAudioActive": True,
    }


# --------------------------------------------------------------------------------------
# Session lifecycle
# --------------------------------------------------------------------------------------


async def test_session_status_idle_contract() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/session/status")

    payload = response.json()
    _assert_camel_case_keys(payload)
    assert payload["state"] == "idle"
    assert payload["sessionId"] == ""
    assert payload["errorMessage"] is None
    assert payload["config"]["sourceMode"] == "microphone"
    assert payload["config"]["targetLang"] == "vi"
    assert payload["config"]["duckingLevel"] == 0.3
    assert payload["startedAt"].startswith("2026-12-13T")


async def test_session_start_runs_and_double_start_conflicts() -> None:
    runtime, orchestrator = _make_runtime()
    async with _client(runtime) as client:
        first = await client.post("/api/session/start", json=_config().model_dump(by_alias=True))
        second = await client.post("/api/session/start", json=_config().model_dump(by_alias=True))

    assert first.status_code == 200
    payload = first.json()
    _assert_camel_case_keys(payload)
    assert payload["state"] == "running"
    assert payload["sessionId"] == "sess-test-0001"
    assert second.status_code == 409
    assert "already active" in second.json()["detail"]
    assert orchestrator.state is SessionState.RUNNING


async def test_session_start_maps_value_error_400_and_audio_error_500() -> None:
    runtime, orchestrator = _make_runtime()
    orchestrator.fail_start = ValueError("source_mode=processLoopback requires target_process_pid")
    async with _client(runtime) as client:
        bad_config = await client.post(
            "/api/session/start", json=_config().model_dump(by_alias=True)
        )

        orchestrator.fail_start = AudioCaptureError("device busy")
        audio_error = await client.post(
            "/api/session/start", json=_config().model_dump(by_alias=True)
        )

    assert bad_config.status_code == 400
    assert "requires target_process_pid" in bad_config.json()["detail"]
    assert audio_error.status_code == 500
    assert "device busy" in audio_error.json()["detail"]


async def test_session_start_rejects_invalid_schema() -> None:
    runtime, _ = _make_runtime()
    auto_target = _config().model_dump(by_alias=True)
    auto_target["targetLang"] = "auto"
    low_ducking = _config().model_dump(by_alias=True)
    low_ducking["duckingLevel"] = 0.01
    async with _client(runtime) as client:
        bad_target = await client.post("/api/session/start", json=auto_target)
        bad_level = await client.post("/api/session/start", json=low_ducking)

    assert bad_target.status_code == 422
    assert bad_level.status_code == 422


async def test_session_config_hot_update() -> None:
    runtime, orchestrator = _make_runtime()
    async with _client(runtime) as client:
        await client.post("/api/session/start", json=_config().model_dump(by_alias=True))
        response = await client.patch(
            "/api/session/config",
            json=_config(target_lang=ZH, speed_mode=SpeedMode.BALANCED).model_dump(by_alias=True),
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["state"] == "running"
    assert payload["config"]["targetLang"] == "zh"
    assert payload["config"]["speedMode"] == "balanced"
    assert orchestrator.config.target_lang is ZH


async def test_session_config_rejects_source_mode_change() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        await client.post("/api/session/start", json=_config().model_dump(by_alias=True))
        response = await client.patch(
            "/api/session/config",
            json=_config(source_mode=AudioSourceMode.BROWSER_TAB).model_dump(by_alias=True),
        )
    assert response.status_code == 400
    assert "source_mode" in response.json()["detail"]


async def test_tts_voices_catalog_endpoint_is_camel_case() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/tts/voices")

    assert response.status_code == 200
    payload = response.json()
    _assert_camel_case_keys(payload)
    assert [voice["id"] for voice in payload["voices"]] == [
        "vi_piper_fast",
        "vi_vieneu_xuantien",
    ]
    assert payload["voices"][0] == {
        "id": "vi_piper_fast",
        "language": "vi",
        "displayName": "Vais1000 · Nữ chuẩn (Siêu nhanh)",
        "engine": "sherpa_piper",
        "style": "fast",
        "isDefault": True,
        "available": True,
    }


async def test_session_config_hot_switches_tts_voice_and_maps_unknown_voice_422() -> None:
    runtime, orchestrator = _make_runtime()
    async with _client(runtime) as client:
        await client.post("/api/session/start", json=_config().model_dump(by_alias=True))
        switched = await client.patch(
            "/api/session/config",
            json=_config().model_dump(by_alias=True) | {"ttsVoiceId": "vi_vieneu_xuantien"},
        )
        orchestrator.fail_update = ValueError("Unknown TTS voice id 'ghost_voice'")
        rejected = await client.patch(
            "/api/session/config",
            json=_config().model_dump(by_alias=True) | {"ttsVoiceId": "ghost_voice"},
        )

    assert switched.status_code == 200
    assert switched.json()["config"]["ttsVoiceId"] == "vi_vieneu_xuantien"
    assert rejected.status_code == 422
    assert "Unknown TTS voice" in rejected.json()["detail"]


async def test_session_config_conflicts_when_idle() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        response = await client.patch(
            "/api/session/config", json=_config().model_dump(by_alias=True)
        )
    assert response.status_code == 409
    assert "No active session" in response.json()["detail"]


async def test_session_cancel_and_stop_are_idempotent() -> None:
    runtime, orchestrator = _make_runtime()
    async with _client(runtime) as client:
        first_cancel = await client.post("/api/session/cancel")
        second_cancel = await client.post("/api/session/cancel")
        first_stop = await client.post("/api/session/stop")
        second_stop = await client.post("/api/session/stop")

    assert orchestrator.cancel_calls == 2
    assert first_cancel.status_code == second_cancel.status_code == 200
    assert first_cancel.json()["state"] == "idle"
    assert first_stop.status_code == second_stop.status_code == 200
    assert first_stop.json()["state"] == second_stop.json()["state"] == "idle"


# --------------------------------------------------------------------------------------
# Glossary
# --------------------------------------------------------------------------------------


async def test_glossary_round_trip_is_camel_case() -> None:
    runtime, orchestrator = _make_runtime()
    entry = GlossaryEntryDto(
        source_term="Kubernetes",
        target_term="Kubernetes",
        source_lang=EN,
        target_lang=VI,
        notes="Keep technical term",
    )
    async with _client(runtime) as client:
        empty = await client.get("/api/glossary")
        stored = await client.put(
            "/api/glossary",
            json={"entries": [entry.model_dump(by_alias=True)]},
        )
        fetched = await client.get("/api/glossary")

    assert empty.json() == {"entries": []}
    assert stored.status_code == 200
    payload = stored.json()
    _assert_camel_case_keys(payload)
    assert payload["entries"][0] == {
        "sourceTerm": "Kubernetes",
        "targetTerm": "Kubernetes",
        "sourceLang": "en",
        "targetLang": "vi",
        "notes": "Keep technical term",
    }
    assert fetched.json() == payload
    assert orchestrator.glossary == [entry]


async def test_glossary_rejects_invalid_payload() -> None:
    runtime, _ = _make_runtime()
    async with _client(runtime) as client:
        response = await client.put(
            "/api/glossary",
            json={
                "entries": [
                    {"targetTerm": "Kubernetes", "sourceLang": "en", "targetLang": "vi"}
                ]
            },
        )
    assert response.status_code == 422


async def test_glossary_topics_list_and_load_preserves_manual_and_proper_nouns() -> None:
    runtime, orchestrator = _make_runtime()
    pinned_name = GlossaryEntryDto(
        source_term="Somchai",
        target_term="Somchai",
        source_lang=LanguageCode.AUTO,
        target_lang=VI,
        notes="Tên riêng — giữ nguyên",
    )
    orchestrator.set_glossary([pinned_name])

    async with _client(runtime) as client:
        listed = await client.get("/api/glossary/topics")
        assert listed.status_code == 200
        topics_body = listed.json()
        _assert_camel_case_keys(topics_body)
        topic_ids = {item["id"] for item in topics_body["topics"]}
        assert {"cybersecurity", "economics", "education"}.issubset(topic_ids)
        assert all(item["termCount"] >= 10 for item in topics_body["topics"])

        loaded = await client.post(
            "/api/glossary/topics/load",
            json={"topic": "kinh tế", "merge": True},
        )
        assert loaded.status_code == 200
        loaded_body = loaded.json()
        _assert_camel_case_keys(loaded_body)
        assert loaded_body["topic"]["id"] == "economics"
        assert loaded_body["addedCount"] == loaded_body["topic"]["termCount"]
        terms = {entry["sourceTerm"] for entry in loaded_body["entries"]}
        assert "Somchai" in terms
        assert "Inflation" in terms

        # Replace mode swaps cleanly when requested.
        replaced = await client.post(
            "/api/glossary/topics/load",
            json={"topic": "cybersecurity", "merge": False},
        )
        assert replaced.status_code == 200
        replaced_body = replaced.json()
        assert replaced_body["topic"]["id"] == "cybersecurity"
        replaced_terms = {entry["sourceTerm"] for entry in replaced_body["entries"]}
        assert "Zero Trust" in replaced_terms
        assert "Somchai" not in replaced_terms

        missing = await client.post(
            "/api/glossary/topics/load",
            json={"topic": "nonexistent-topic"},
        )
        assert missing.status_code == 404

        blank = await client.post(
            "/api/glossary/topics/load",
            json={"topic": "   "},
        )
        assert blank.status_code == 400


async def test_export_md_appends_used_glossary_terms_while_txt_and_srt_stay_intact() -> None:
    runtime, orchestrator = _seeded_runtime()
    orchestrator.history = [
        _record(
            1,
            2.0,
            3.5,
            "We must adopt Zero Trust before deploying the new API.",
            (
                "Chúng ta cần áp dụng Kiến trúc Không tin cậy (Zero Trust) "
                "trước khi triển khai API mới."
            ),
        ),
        _record(
            2,
            4.0,
            5.0,
            "Zero Trust also helps mitigate Ransomware risk.",
            "Zero Trust cũng giúp giảm thiểu rủi ro Mã độc tống tiền (Ransomware).",
        ),
    ]
    orchestrator.set_glossary(
        [
            GlossaryEntryDto(
                source_term="Zero Trust",
                target_term="Kiến trúc Không tin cậy (Zero Trust)",
                source_lang=EN,
                target_lang=VI,
                notes="Xác thực mọi truy cập | không tin cậy mặc định.",
            ),
            GlossaryEntryDto(
                source_term="Ransomware",
                target_term="Mã độc tống tiền (Ransomware)",
                source_lang=EN,
                target_lang=VI,
                notes="Mã độc mã hóa dữ liệu đòi tiền chuộc.",
            ),
            GlossaryEntryDto(
                source_term="Phishing",
                target_term="Tấn công giả mạo (Phishing)",
                source_lang=EN,
                target_lang=VI,
                notes="Không xuất hiện trong phiên này.",
            ),
        ]
    )

    async with _client(runtime) as client:
        md = await client.get("/api/transcript/export", params={"format": "md"})
        txt = await client.get("/api/transcript/export", params={"format": "txt"})
        srt = await client.get("/api/transcript/export", params={"format": "srt"})

    assert md.status_code == txt.status_code == srt.status_code == 200
    assert "## Chú thích thuật ngữ" in md.text
    assert "| Thuật ngữ gốc | Bản dịch | Giải nghĩa / Ghi chú | Số lần |" in md.text
    assert (
        "| Zero Trust | Kiến trúc Không tin cậy (Zero Trust) | "
        "Xác thực mọi truy cập \\| không tin cậy mặc định. | 2 |"
    ) in md.text
    assert (
        "| Ransomware | Mã độc tống tiền (Ransomware) | "
        "Mã độc mã hóa dữ liệu đòi tiền chuộc. | 1 |"
    ) in md.text
    assert "Phishing" not in md.text

    # TXT and SRT must not append Markdown annotation sections or break formatting.
    assert "Chú thích thuật ngữ" not in txt.text
    assert "Chú thích thuật ngữ" not in srt.text
    assert "00:00:02,000 --> 00:00:03,500" in srt.text


# --------------------------------------------------------------------------------------
# Transcript export
# --------------------------------------------------------------------------------------


def _seeded_runtime() -> tuple[SidecarRuntime, FakeOrchestrator]:
    runtime, orchestrator = _make_runtime()
    orchestrator.session_id = "sess-test-0001"
    orchestrator.started_at = ANCHOR
    orchestrator.history = [
        _record(1, 2.0, 3.0, "Hello team.", "Xin chào cả nhóm."),
        _record(2, 4.0, 4.1, "Second line.", "Câu hai."),
    ]
    return runtime, orchestrator


async def test_export_txt_download() -> None:
    runtime, _ = _seeded_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/transcript/export", params={"format": "txt"})
        default_response = await client.get("/api/transcript/export")

    assert response.status_code == 200
    assert default_response.status_code == 200
    assert default_response.text == response.text
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.headers["content-disposition"] == (
        'attachment; filename="transcript-sess-test-0001.txt"'
    )
    body = response.text
    assert body.startswith("Bilingual Meeting Transcript\nSession: sess-test-0001\nUtterances: 2")
    assert "[00:00:02] [en->vi] Hello team.\n  => Xin chào cả nhóm." in body
    assert "[00:00:04] [en->vi] Second line.\n  => Câu hai." in body


async def test_export_md_escapes_table_pipes() -> None:
    runtime, orchestrator = _seeded_runtime()
    orchestrator.history[0] = _record(1, 2.0, 3.0, "Left | right", "Trái | phải")
    async with _client(runtime) as client:
        response = await client.get("/api/transcript/export", params={"format": "md"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    body = response.text
    assert body.startswith("# Bilingual Meeting Transcript")
    assert "- **Session ID:** sess-test-0001" in body
    assert "| # | Time | Languages | Source | Translation |" in body
    assert "| 1 | 00:00:02 | en->vi | Left \\| right | Trái \\| phải |" in body
    assert response.headers["content-disposition"].endswith(
        'filename="transcript-sess-test-0001.md"'
    )


async def test_export_srt_timestamps_and_minimum_cue() -> None:
    runtime, _ = _seeded_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/transcript/export", params={"format": "srt"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-subrip; charset=utf-8"
    assert response.headers["content-disposition"].endswith(
        'filename="transcript-sess-test-0001.srt"'
    )
    assert response.text == (
        "1\n"
        "00:00:02,000 --> 00:00:03,000\n"
        "Xin chào cả nhóm.\n"
        "Hello team.\n"
        "\n"
        "2\n"
        "00:00:04,000 --> 00:00:04,500\n"
        "Câu hai.\n"
        "Second line.\n"
    )


async def test_export_empty_history_all_formats() -> None:
    runtime, orchestrator = _make_runtime()
    orchestrator.session_id = ""
    async with _client(runtime) as client:
        txt = await client.get("/api/transcript/export", params={"format": "txt"})
        md = await client.get("/api/transcript/export", params={"format": "md"})
        srt = await client.get("/api/transcript/export", params={"format": "srt"})

    assert txt.status_code == md.status_code == srt.status_code == 200
    assert txt.text.startswith("Bilingual Meeting Transcript\nSession: session\nUtterances: 0")
    assert md.text.startswith("# Bilingual Meeting Transcript")
    assert srt.text == ""
    assert srt.headers["content-disposition"] == 'attachment; filename="transcript-session.srt"'


async def test_export_rejects_unknown_format() -> None:
    runtime, _ = _seeded_runtime()
    async with _client(runtime) as client:
        response = await client.get("/api/transcript/export", params={"format": "docx"})
    assert response.status_code == 422


def test_format_srt_timestamp_clamps_and_rounds() -> None:
    assert format_srt_timestamp(-3.5) == "00:00:00,000"
    assert format_srt_timestamp(0.5) == "00:00:00,500"
    assert format_srt_timestamp(59.9996) == "00:01:00,000"
    assert format_srt_timestamp(3661.25) == "01:01:01,250"


def test_export_filename_is_sanitized() -> None:
    payload = export_transcript(
        [],
        TranscriptExportFormat.TXT,
        session_id="../evil id",
    )
    assert payload.filename == "transcript-evil-id.txt"
    assert "/" not in payload.filename
    assert ".." not in payload.filename
    assert payload.media_type == "text/plain; charset=utf-8"
