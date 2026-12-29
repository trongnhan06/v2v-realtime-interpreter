"""Contract and core tests for the P0-T03 Sidecar foundation.

Covers the typed ``AppSettings``, the frozen ``camelCase`` Pydantic contracts
(shared byte-for-byte with the C# suite in
``web/V2VInterpreter.Tests/SidecarContractsTests.cs``), the structured logging
setup and the ``pynvml`` + ``psutil`` telemetry collector. GPU readings come
from the live RTX 3050 through NVML; only the NVML failure paths are simulated.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c backend\\pyproject.toml
        tests\\test_core_contracts.py -v
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Final

import psutil
import pynvml
import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import telemetry as telemetry_module  # noqa: E402  (the path bootstrap must run before the backend package import)
from app.core.config import AppSettings  # noqa: E402
from app.core.logging_utils import configure_logging  # noqa: E402
from app.core.schemas import (  # noqa: E402
    AudioDeviceDto,
    AudioDevicesResponse,
    AudioProcessDto,
    AudioProcessesResponse,
    AudioSourceMode,
    GlossaryEntryDto,
    GlossaryPayload,
    GlossaryTopicDto,
    GlossaryTopicsResponse,
    HealthResponse,
    LanguageCode,
    LatencyBreakdownDto,
    LoadedModelsDto,
    LoadGlossaryTopicRequest,
    LoadGlossaryTopicResponse,
    SessionConfigDto,
    SessionState,
    SessionStatusResponse,
    SidecarEventDto,
    SidecarEventType,
    SpeakerSeparationMode,
    SpeedMode,
    TelemetrySnapshotDto,
    TranscriptExportFormat,
    TtsVoiceDto,
    TtsVoicesResponse,
    dump_camel_json,
)
from app.core.telemetry import HardwareTelemetryCollector, is_within_vram_budget  # noqa: E402

CSHARP_TEST_FILE = REPO_ROOT / "web" / "V2VInterpreter.Tests" / "SidecarContractsTests.cs"
EXPECTED_GPU_NAME_PREFIX = "NVIDIA GeForce RTX 3050"
EXPECTED_GPU_NAME = "NVIDIA GeForce RTX 3050 6GB Laptop GPU"
EXPECTED_VRAM_TOTAL_MB = 6144.0
VRAM_TOTAL_TOLERANCE_MB = 0.01
DEFAULT_VRAM_BUDGET_MB = 4800.0
BYTES_PER_MB = 1024.0 * 1024.0
BYTES_PER_GB = 1024.0 * 1024.0 * 1024.0
UNAVAILABLE_GPU_NAME = "Unavailable"
UTC_7: Final[timezone] = timezone(timedelta(hours=7))
HUMAN_LINE_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}"
    r" \| (?P<level>[A-Z]+)\s+\| (?P<logger>[\w.]+) \| (?P<message>.*)$"
)

# --- canonical contract fixtures: byte-identical to the C# suite in web/V2VInterpreter.Tests ---
CANONICAL_HEALTH_RESPONSE_JSON: Final[str] = """
{
  "status": "ok",
  "sidecarVersion": "0.1.0",
  "sessionState": "idle",
  "llamaServerReady": false,
  "loadedModels": {
    "asr": null,
    "mt": null,
    "ttsVi": null,
    "ttsEnZh": null
  },
  "telemetry": {
    "timestamp": "2026-12-12T12:30:00+07:00",
    "gpuName": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
    "vramUsedMb": 143.0,
    "vramTotalMb": 6144.0,
    "vramBudgetMb": 4800.0,
    "cpuPercent": 12.5,
    "ramUsedGb": 7.4,
    "ramTotalGb": 15.71
  }
}
"""

CANONICAL_SESSION_CONFIG_JSON: Final[str] = """
{
  "sourceMode": "processLoopback",
  "targetProcessPid": 12345,
  "inputDeviceId": null,
  "outputDeviceId": 4,
  "sourceLang": "en",
  "targetLang": "vi",
  "speedMode": "ultraFast",
  "autoDuckingEnabled": true,
  "duckingLevel": 0.30,
  "adaptiveSpeedEnabled": true
}
"""

CANONICAL_SIDECAR_EVENT_JSON: Final[str] = """
{
  "eventType": "finalMt",
  "timestamp": "2026-12-12T12:30:01+07:00",
  "utteranceId": "utt-0001",
  "sequence": 42,
  "sourceLang": "en",
  "targetLang": "vi",
  "sourceText": "Let's review the deployment timeline.",
  "translatedText": "Hãy cùng xem lại lịch trình triển khai.",
  "isFinal": true,
  "latency": {
    "captureMs": 45.0,
    "asrMs": 220.0,
    "mtTtftMs": 195.0,
    "ttsTtfaMs": 170.0,
    "totalTtfaMs": 630.0
  },
  "ttsSpeedMultiplier": 1.0,
  "ttsQueueSeconds": 0.4,
  "duckingActive": true,
  "telemetry": null,
  "errorMessage": null
}
"""
# --- end of canonical contract fixtures ---

HEALTH_RESPONSE_KEYS: Final[tuple[str, ...]] = (
    "status",
    "sidecarVersion",
    "sessionState",
    "llamaServerReady",
    "loadedModels",
    "telemetry",
)
LOADED_MODELS_KEYS: Final[tuple[str, ...]] = ("asr", "mt", "ttsVi", "ttsEnZh")
TELEMETRY_KEYS: Final[tuple[str, ...]] = (
    "timestamp",
    "gpuName",
    "vramUsedMb",
    "vramTotalMb",
    "vramBudgetMb",
    "cpuPercent",
    "ramUsedGb",
    "ramTotalGb",
)
SESSION_CONFIG_KEYS: Final[tuple[str, ...]] = (
    "sourceMode",
    "targetProcessPid",
    "inputDeviceId",
    "outputDeviceId",
    "sourceLang",
    "targetLang",
    "speedMode",
    "autoDuckingEnabled",
    "duckingLevel",
    "adaptiveSpeedEnabled",
)
#: ``ADR-011`` v1.1/v1.2/v1.4 additive extensions keep the canonical v1.0 fixture intact.
#: ``ADR-012`` v1.5 adds the optional speaker-separation config fields at the end.
SESSION_CONFIG_V15_KEYS: Final[tuple[str, ...]] = (
    *SESSION_CONFIG_KEYS,
    "ttsVoiceId",
    "ttsSpeed",
    "noiseSuppressionEnabled",
    "speakerSeparationMode",
    "focusedSpeakerId",
)
TTS_VOICE_KEYS: Final[tuple[str, ...]] = (
    "id",
    "language",
    "displayName",
    "engine",
    "style",
    "isDefault",
    "available",
)
SIDECAR_EVENT_KEYS: Final[tuple[str, ...]] = (
    "eventType",
    "timestamp",
    "utteranceId",
    "sequence",
    "sourceLang",
    "targetLang",
    "sourceText",
    "translatedText",
    "isFinal",
    "latency",
    "ttsSpeedMultiplier",
    "ttsQueueSeconds",
    "duckingActive",
    "telemetry",
    "errorMessage",
    "speakerId",
    "speakerLabel",
    "isOverlappingSpeech",
)
LATENCY_KEYS: Final[tuple[str, ...]] = (
    "captureMs",
    "asrMs",
    "mtTtftMs",
    "ttsTtfaMs",
    "totalTtfaMs",
)
SESSION_STATUS_KEYS: Final[tuple[str, ...]] = (
    "state",
    "sessionId",
    "config",
    "startedAt",
    "errorMessage",
)
GLOSSARY_ENTRY_KEYS: Final[tuple[str, ...]] = (
    "sourceTerm",
    "targetTerm",
    "sourceLang",
    "targetLang",
    "notes",
)
AUDIO_DEVICE_KEYS: Final[tuple[str, ...]] = (
    "id",
    "name",
    "hostApi",
    "channels",
    "defaultSampleRate",
    "isDefault",
)
AUDIO_PROCESS_KEYS: Final[tuple[str, ...]] = ("pid", "name", "displayName", "isAudioActive")
JSON_RECORD_KEYS: Final[tuple[str, ...]] = ("timestamp", "level", "logger", "message")

CANONICAL_HEALTH_PAYLOAD: Final[dict[str, Any]] = json.loads(CANONICAL_HEALTH_RESPONSE_JSON)
CANONICAL_SESSION_CONFIG_PAYLOAD: Final[dict[str, Any]] = json.loads(CANONICAL_SESSION_CONFIG_JSON)


@pytest.fixture(autouse=True)
def _clean_v2v_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop every real ``V2V_*`` variable so settings tests only see what they set themselves."""
    for name in list(os.environ):
        if name.upper().startswith("V2V_"):
            monkeypatch.delenv(name)


@pytest.fixture
def root_logger_guard() -> Iterator[None]:
    """Undo whatever a logging test installs on the root logger."""
    root = logging.getLogger()
    original_level = root.level
    yield
    for handler in list(root.handlers):
        if type(handler).__module__ == "app.core.logging_utils":
            root.removeHandler(handler)
            handler.close()
    root.setLevel(original_level)


def _session_config(**overrides: Any) -> dict[str, Any]:
    return {**CANONICAL_SESSION_CONFIG_PAYLOAD, **overrides}


def _telemetry_snapshot(**overrides: Any) -> dict[str, Any]:
    return {**CANONICAL_HEALTH_PAYLOAD["telemetry"], **overrides}


def _redirect_stderr(monkeypatch: pytest.MonkeyPatch, encoding: str) -> io.BytesIO:
    """Point ``sys.stderr`` at an in-memory stream that uses ``encoding``; return its bytes."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, write_through=True)
    monkeypatch.setattr(sys, "stderr", stream)
    return buffer


def _extract_fixture(source: str, constant_name: str) -> str:
    match = re.search(rf'{constant_name}\b[^=\n]*=\s*"""\n(.*?)\n"""', source, re.DOTALL)
    assert match is not None, f"canonical fixture {constant_name} was not found"
    return match.group(1)


def _snapshot_until_closed(
    collector: HardwareTelemetryCollector,
    succeeded: list[int],
    closed: list[int],
    failures: list[BaseException],
) -> None:
    """Keep sampling until ``close()`` makes the collector reject further snapshots."""
    while True:
        try:
            collector.snapshot()
        except RuntimeError:
            closed.append(1)
            return
        except BaseException as exc:
            failures.append(exc)
            return
        succeeded.append(1)


# --- AppSettings ---


def test_app_settings_defaults_match_the_frozen_stack() -> None:
    settings = AppSettings()

    assert settings.sidecar_host == "127.0.0.1"
    assert settings.sidecar_port == 8001
    assert settings.web_origin == "http://localhost:5000"
    assert settings.llama_host == "127.0.0.1"
    assert settings.llama_port == 8081
    assert settings.audio_sample_rate == 16000
    assert settings.audio_frame_samples == 512
    assert settings.audio_channels == 1
    assert settings.vram_budget_mb == 4800.0
    assert settings.llama_ctx_size == 1024
    assert settings.sliding_context_sentences == 3
    assert settings.log_level == "INFO"
    assert settings.log_json is False


def test_app_settings_resolve_repo_root_and_model_paths_from_the_file_location() -> None:
    settings = AppSettings()

    assert settings.repo_root == REPO_ROOT
    assert settings.models_dir == REPO_ROOT / "models"
    assert settings.llama_server_exe == REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
    assert settings.llama_server_exe.is_file()
    assert AppSettings(repo_root=REPO_ROOT).models_dir == REPO_ROOT / "models"


def test_app_settings_read_v2v_prefixed_environment_variables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    custom_models = tmp_path / "custom-models"
    monkeypatch.setenv("V2V_SIDECAR_PORT", "9001")
    monkeypatch.setenv("V2V_VRAM_BUDGET_MB", "4096.5")
    monkeypatch.setenv("V2V_LOG_LEVEL", "debug")
    monkeypatch.setenv("V2V_LOG_JSON", "true")
    monkeypatch.setenv("V2V_MODELS_DIR", str(custom_models))

    settings = AppSettings()

    assert settings.sidecar_port == 9001
    assert settings.llama_port == 8081
    assert settings.vram_budget_mb == 4096.5
    assert settings.log_level == "debug"
    assert settings.log_json is True
    assert settings.models_dir == custom_models
    assert settings.llama_server_exe == custom_models / "llama-bin" / "llama-server.exe"


def test_app_settings_follow_an_overridden_repo_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("V2V_REPO_ROOT", str(tmp_path))

    settings = AppSettings()

    assert settings.repo_root == tmp_path
    assert settings.models_dir == tmp_path / "models"
    assert settings.llama_server_exe == tmp_path / "models" / "llama-bin" / "llama-server.exe"


def test_app_settings_keep_an_explicit_llama_server_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    custom_exe = tmp_path / "engine" / "llama-server.exe"
    monkeypatch.setenv("V2V_LLAMA_SERVER_EXE", str(custom_exe))

    settings = AppSettings()

    assert settings.models_dir == REPO_ROOT / "models"
    assert settings.llama_server_exe == custom_exe


def test_app_settings_ignore_unprefixed_and_unknown_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIDECAR_PORT", "9999")
    monkeypatch.setenv("V2V_SOMETHING_UNRELATED", "42")

    settings = AppSettings()

    assert settings.sidecar_port == 8001
    assert "something_unrelated" not in settings.model_fields_set


@pytest.mark.parametrize("variable_name", ["V2V_SIDECAR_PORT", "V2V_LLAMA_PORT"])
@pytest.mark.parametrize("bad_port", ["1023", "80", "65536", "70000"])
def test_app_settings_reject_ports_outside_1024_to_65535(
    monkeypatch: pytest.MonkeyPatch, variable_name: str, bad_port: str
) -> None:
    monkeypatch.setenv(variable_name, bad_port)

    with pytest.raises(ValidationError):
        AppSettings()


def test_app_settings_reject_bad_ports_passed_by_keyword() -> None:
    with pytest.raises(ValidationError):
        AppSettings(sidecar_port=65536)
    with pytest.raises(ValidationError):
        AppSettings(llama_port=1023)
    assert AppSettings(sidecar_port=65535, llama_port=1024).sidecar_port == 65535


@pytest.mark.parametrize("bad_budget", ["0", "-1", "4800.01", "nan"])
def test_app_settings_reject_vram_budgets_outside_the_ceiling(
    monkeypatch: pytest.MonkeyPatch, bad_budget: str
) -> None:
    monkeypatch.setenv("V2V_VRAM_BUDGET_MB", bad_budget)

    with pytest.raises(ValidationError):
        AppSettings()


@pytest.mark.parametrize("budget", ["0.5", "4096", "4800.0"])
def test_app_settings_accept_vram_budgets_up_to_the_ceiling(
    monkeypatch: pytest.MonkeyPatch, budget: str
) -> None:
    monkeypatch.setenv("V2V_VRAM_BUDGET_MB", budget)

    assert AppSettings().vram_budget_mb == float(budget)


@pytest.mark.parametrize(
    ("variable_name", "bad_value"),
    [
        ("V2V_AUDIO_SAMPLE_RATE", "44100"),
        ("V2V_AUDIO_SAMPLE_RATE", "48000"),
        ("V2V_AUDIO_FRAME_SAMPLES", "256"),
        ("V2V_AUDIO_FRAME_SAMPLES", "1024"),
    ],
)
def test_app_settings_reject_audio_formats_other_than_16khz_and_512_samples(
    monkeypatch: pytest.MonkeyPatch, variable_name: str, bad_value: str
) -> None:
    monkeypatch.setenv(variable_name, bad_value)

    with pytest.raises(ValidationError):
        AppSettings()


# --- camelCase wire contracts ---


@pytest.mark.parametrize(
    ("enum_class", "wire_values"),
    [
        (
            LanguageCode,
            ["vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru", "auto"],
        ),
        (SpeakerSeparationMode, ["off", "diarize", "focusDominant"]),
        (AudioSourceMode, ["processLoopback", "browserTab", "microphone"]),
        (SpeedMode, ["ultraFast", "balanced", "stable2_3s"]),
        (SessionState, ["idle", "starting", "running", "stopping", "error"]),
        (
            SidecarEventType,
            [
                "partialAsr",
                "finalAsr",
                "partialMt",
                "finalMt",
                "ttsStatus",
                "telemetry",
                "duckingState",
                "sessionState",
                "error",
            ],
        ),
        (TranscriptExportFormat, ["txt", "md", "srt"]),
    ],
)
def test_enums_expose_exactly_the_contract_wire_values(
    enum_class: type[Enum], wire_values: list[str]
) -> None:
    assert [member.value for member in enum_class] == wire_values
    for wire_value in wire_values:
        assert isinstance(enum_class(wire_value), str)
        assert json.dumps(enum_class(wire_value)) == json.dumps(wire_value)


def test_health_response_parses_the_canonical_contract_fixture() -> None:
    health = HealthResponse.model_validate_json(CANONICAL_HEALTH_RESPONSE_JSON)

    assert health.status == "ok"
    assert health.sidecar_version == "0.1.0"
    assert health.session_state is SessionState.IDLE
    assert health.llama_server_ready is False
    assert health.loaded_models == LoadedModelsDto()
    assert health.telemetry.gpu_name == EXPECTED_GPU_NAME
    assert health.telemetry.vram_used_mb == 143.0
    assert health.telemetry.vram_total_mb == 6144.0
    assert health.telemetry.vram_budget_mb == 4800.0
    assert health.telemetry.cpu_percent == 12.5
    assert health.telemetry.ram_used_gb == 7.4
    assert health.telemetry.ram_total_gb == 15.71
    assert health.telemetry.timestamp.utcoffset() == timedelta(hours=7)


def test_health_response_serializes_back_to_the_exact_camel_case_keys() -> None:
    health = HealthResponse.model_validate_json(CANONICAL_HEALTH_RESPONSE_JSON)

    payload: dict[str, Any] = json.loads(dump_camel_json(health))

    assert list(payload) == list(HEALTH_RESPONSE_KEYS)
    assert list(payload["loadedModels"]) == list(LOADED_MODELS_KEYS)
    assert list(payload["telemetry"]) == list(TELEMETRY_KEYS)
    assert payload == CANONICAL_HEALTH_PAYLOAD


def test_session_config_parses_the_canonical_contract_fixture() -> None:
    config = SessionConfigDto.model_validate_json(CANONICAL_SESSION_CONFIG_JSON)

    assert config.source_mode is AudioSourceMode.PROCESS_LOOPBACK
    assert config.target_process_pid == 12345
    assert config.input_device_id is None
    assert config.output_device_id == 4
    assert config.source_lang is LanguageCode.EN
    assert config.target_lang is LanguageCode.VI
    assert config.speed_mode is SpeedMode.ULTRA_FAST
    assert config.auto_ducking_enabled is True
    assert config.ducking_level == pytest.approx(0.30)
    assert config.adaptive_speed_enabled is True
    assert config.tts_voice_id is None
    assert config.tts_speed is None
    assert config.noise_suppression_enabled is None
    assert config.speaker_separation_mode is None
    assert config.focused_speaker_id is None


def test_session_config_serializes_back_to_the_exact_camel_case_keys() -> None:
    config = SessionConfigDto.model_validate_json(CANONICAL_SESSION_CONFIG_JSON)

    payload: dict[str, Any] = json.loads(dump_camel_json(config))

    assert list(payload) == list(SESSION_CONFIG_V15_KEYS)
    assert payload == {
        **CANONICAL_SESSION_CONFIG_PAYLOAD,
        "ttsVoiceId": None,
        "ttsSpeed": None,
        "noiseSuppressionEnabled": None,
        "speakerSeparationMode": None,
        "focusedSpeakerId": None,
    }


def test_session_config_accepts_and_round_trips_the_optional_tts_voice_id() -> None:
    config = SessionConfigDto.model_validate(
        _session_config(ttsVoiceId="vi_vieneu_xuantien")
    )
    assert config.tts_voice_id == "vi_vieneu_xuantien"
    payload = json.loads(dump_camel_json(config))
    assert payload["ttsVoiceId"] == "vi_vieneu_xuantien"

    legacy = SessionConfigDto.model_validate(_session_config())
    assert legacy.tts_voice_id is None


@pytest.mark.parametrize("speed", [0.80, 0.85, 0.90, 1.0, 1.55])
def test_session_config_accepts_v1_2_stable_mode_and_tts_speed_range(speed: float) -> None:
    config = SessionConfigDto.model_validate(
        _session_config(
            speedMode="stable2_3s",
            adaptiveSpeedEnabled=False,
            ttsSpeed=speed,
        )
    )
    assert config.speed_mode is SpeedMode.STABLE_2_3S
    assert config.adaptive_speed_enabled is False
    assert config.tts_speed == pytest.approx(speed)
    payload = json.loads(dump_camel_json(config))
    assert payload["speedMode"] == "stable2_3s"
    assert payload["ttsSpeed"] == pytest.approx(speed)


@pytest.mark.parametrize("bad_speed", [0.79, 0.5, 1.56, 2.0, float("nan"), float("inf")])
def test_session_config_rejects_tts_speed_outside_v1_2_range(bad_speed: float) -> None:
    with pytest.raises(ValidationError):
        SessionConfigDto.model_validate(_session_config(ttsSpeed=bad_speed))


def test_session_config_round_trips_v1_4_noise_suppression_flag() -> None:
    enabled = SessionConfigDto.model_validate(
        _session_config(sourceMode="microphone", noiseSuppressionEnabled=True)
    )
    assert enabled.noise_suppression_enabled is True
    assert json.loads(dump_camel_json(enabled))["noiseSuppressionEnabled"] is True

    disabled = SessionConfigDto.model_validate(
        _session_config(sourceMode="microphone", noiseSuppressionEnabled=False)
    )
    assert disabled.noise_suppression_enabled is False
    assert json.loads(dump_camel_json(disabled))["noiseSuppressionEnabled"] is False


def test_tts_voice_catalog_dtos_round_trip_the_v1_1_contract() -> None:
    payload = {
        "voices": [
            {
                "id": "vi_piper_fast",
                "language": "vi",
                "displayName": "Vais1000 · Nữ chuẩn (Siêu nhanh)",
                "engine": "sherpa_piper",
                "style": "fast",
                "isDefault": True,
                "available": True,
            },
            {
                "id": "vi_vieneu_minhquan",
                "language": "vi",
                "displayName": "Minh Quân · Nam Bắc tự nhiên (Studio 24kHz)",
                "engine": "vieneu_tts",
                "style": "studio",
                "isDefault": False,
                "available": True,
            },
        ]
    }
    response = TtsVoicesResponse.model_validate(payload)
    assert isinstance(response.voices[0], TtsVoiceDto)
    assert response.voices[0].language is LanguageCode.VI
    assert response.voices[1].is_default is False
    wire = json.loads(dump_camel_json(response))
    assert wire == payload
    assert [list(voice) for voice in wire["voices"]] == [list(TTS_VOICE_KEYS)] * 2


def test_glossary_topic_dtos_round_trip_v1_3_contract() -> None:
    topics_payload = {
        "topics": [
            {
                "id": "cybersecurity",
                "name": "An ninh mạng (Cybersecurity)",
                "description": "Thuật ngữ an toàn thông tin.",
                "termCount": 12,
                "keywords": ["cybersecurity", "an ninh mang"],
            }
        ]
    }
    topics = GlossaryTopicsResponse.model_validate(topics_payload)
    assert isinstance(topics.topics[0], GlossaryTopicDto)
    assert json.loads(dump_camel_json(topics)) == topics_payload

    request = LoadGlossaryTopicRequest.model_validate({"topic": "cybersecurity"})
    assert request.merge is True
    assert json.loads(dump_camel_json(request)) == {"topic": "cybersecurity", "merge": True}

    loaded = LoadGlossaryTopicResponse(
        topic=topics.topics[0],
        entries=[
            GlossaryEntryDto(
                source_term="Zero Trust",
                target_term="Kiến trúc Không tin cậy (Zero Trust)",
                source_lang=LanguageCode.EN,
                target_lang=LanguageCode.VI,
                notes="Xác thực mọi truy cập.",
            )
        ],
        added_count=1,
    )
    loaded_wire = json.loads(dump_camel_json(loaded))
    assert loaded_wire["addedCount"] == 1
    assert loaded_wire["topic"]["termCount"] == 12
    assert loaded_wire["entries"][0]["sourceTerm"] == "Zero Trust"


def test_sidecar_event_parses_the_canonical_contract_fixture() -> None:
    event = SidecarEventDto.model_validate_json(CANONICAL_SIDECAR_EVENT_JSON)

    assert event.event_type is SidecarEventType.FINAL_MT
    assert event.utterance_id == "utt-0001"
    assert event.sequence == 42
    assert event.source_lang is LanguageCode.EN
    assert event.target_lang is LanguageCode.VI
    assert event.source_text == "Let's review the deployment timeline."
    assert event.translated_text == "Hãy cùng xem lại lịch trình triển khai."
    assert event.is_final is True
    assert event.latency == LatencyBreakdownDto(
        capture_ms=45.0, asr_ms=220.0, mt_ttft_ms=195.0, tts_ttfa_ms=170.0, total_ttfa_ms=630.0
    )
    assert event.tts_speed_multiplier == 1.0
    assert event.tts_queue_seconds == 0.4
    assert event.ducking_active is True
    assert event.telemetry is None
    assert event.error_message is None
    assert event.speaker_id is None
    assert event.speaker_label is None
    assert event.is_overlapping_speech is None


def test_sidecar_event_serializes_back_to_the_exact_camel_case_keys() -> None:
    event = SidecarEventDto.model_validate_json(CANONICAL_SIDECAR_EVENT_JSON)

    payload: dict[str, Any] = json.loads(dump_camel_json(event))

    assert list(payload) == list(SIDECAR_EVENT_KEYS)
    assert list(payload["latency"]) == list(LATENCY_KEYS)
    assert payload == {
        **json.loads(CANONICAL_SIDECAR_EVENT_JSON),
        "speakerId": None,
        "speakerLabel": None,
        "isOverlappingSpeech": None,
    }


@pytest.mark.parametrize(
    ("python_constant", "csharp_constant"),
    [
        ("CANONICAL_HEALTH_RESPONSE_JSON", "CanonicalHealthResponseJson"),
        ("CANONICAL_SESSION_CONFIG_JSON", "CanonicalSessionConfigJson"),
        ("CANONICAL_SIDECAR_EVENT_JSON", "CanonicalSidecarEventJson"),
    ],
)
def test_canonical_fixtures_are_byte_identical_to_the_csharp_suite(
    python_constant: str, csharp_constant: str
) -> None:
    python_source = Path(__file__).read_text(encoding="utf-8")
    csharp_source = CSHARP_TEST_FILE.read_text(encoding="utf-8")

    assert _extract_fixture(python_source, python_constant) == _extract_fixture(
        csharp_source, csharp_constant
    )


def test_session_config_rejects_auto_as_the_target_language() -> None:
    with pytest.raises(ValidationError, match="target_lang must not be 'auto'"):
        SessionConfigDto.model_validate(_session_config(targetLang="auto", sourceLang="auto"))


@pytest.mark.parametrize("language", ["vi", "en", "zh"])
def test_session_config_rejects_identical_source_and_target_languages(language: str) -> None:
    with pytest.raises(ValidationError, match="source_lang must differ from target_lang"):
        SessionConfigDto.model_validate(_session_config(sourceLang=language, targetLang=language))


def test_session_config_accepts_auto_as_the_source_language() -> None:
    config = SessionConfigDto.model_validate(_session_config(sourceLang="auto", targetLang="zh"))

    assert config.source_lang is LanguageCode.AUTO
    assert config.target_lang is LanguageCode.ZH


@pytest.mark.parametrize("ducking_level", [0.049, 0.0, -0.5, 1.01, 2.0])
def test_session_config_rejects_ducking_levels_outside_the_range(ducking_level: float) -> None:
    with pytest.raises(ValidationError):
        SessionConfigDto.model_validate(_session_config(duckingLevel=ducking_level))


@pytest.mark.parametrize("ducking_level", [0.05, 0.3, 1.0])
def test_session_config_accepts_ducking_levels_including_both_boundaries(
    ducking_level: float,
) -> None:
    config = SessionConfigDto.model_validate(_session_config(duckingLevel=ducking_level))

    assert config.ducking_level == ducking_level


def test_session_config_requires_every_non_optional_field() -> None:
    payload = _session_config()
    del payload["targetLang"]

    with pytest.raises(ValidationError):
        SessionConfigDto.model_validate(payload)


def test_camel_models_also_accept_the_python_field_names() -> None:
    config = SessionConfigDto(
        source_mode="processLoopback",
        source_lang="en",
        target_lang="vi",
        speed_mode="balanced",
        auto_ducking_enabled=False,
        ducking_level=1.0,
        adaptive_speed_enabled=False,
    )

    assert json.loads(dump_camel_json(config)) == _session_config(
        targetProcessPid=None,
        inputDeviceId=None,
        outputDeviceId=None,
        speedMode="balanced",
        autoDuckingEnabled=False,
        duckingLevel=1.0,
        adaptiveSpeedEnabled=False,
        ttsVoiceId=None,
        ttsSpeed=None,
        noiseSuppressionEnabled=None,
        speakerSeparationMode=None,
        focusedSpeakerId=None,
    )


def test_audio_dtos_round_trip_the_contract_examples() -> None:
    devices_payload: dict[str, Any] = {
        "inputs": [
            {
                "id": 1,
                "name": "Microphone Array",
                "hostApi": "Windows WASAPI",
                "channels": 2,
                "defaultSampleRate": 48000,
                "isDefault": True,
            }
        ],
        "outputs": [
            {
                "id": 4,
                "name": "Headphones (Realtek)",
                "hostApi": "Windows WASAPI",
                "channels": 2,
                "defaultSampleRate": 48000,
                "isDefault": True,
            }
        ],
    }
    processes_payload: dict[str, Any] = {
        "processes": [
            {
                "pid": 12345,
                "name": "Zoom.exe",
                "displayName": "Zoom Workplace",
                "isAudioActive": True,
            }
        ]
    }

    devices = AudioDevicesResponse.model_validate(devices_payload)
    processes = AudioProcessesResponse.model_validate(processes_payload)

    assert isinstance(devices.inputs[0], AudioDeviceDto)
    assert devices.outputs[0].is_default is True
    assert isinstance(processes.processes[0], AudioProcessDto)
    assert processes.processes[0].display_name == "Zoom Workplace"

    devices_wire: dict[str, Any] = json.loads(dump_camel_json(devices))
    processes_wire: dict[str, Any] = json.loads(dump_camel_json(processes))

    assert devices_wire == devices_payload
    assert processes_wire == processes_payload
    assert list(devices_wire) == ["inputs", "outputs"]
    assert [list(device) for device in devices_wire["inputs"]] == [list(AUDIO_DEVICE_KEYS)]
    assert [list(device) for device in devices_wire["outputs"]] == [list(AUDIO_DEVICE_KEYS)]
    assert list(processes_wire) == ["processes"]
    assert [list(process) for process in processes_wire["processes"]] == [list(AUDIO_PROCESS_KEYS)]


def test_session_status_and_glossary_round_trip_with_nested_camel_case() -> None:
    status_payload: dict[str, Any] = {
        "state": "running",
        "sessionId": "sess-20261212-123000",
        "config": CANONICAL_SESSION_CONFIG_PAYLOAD,
        "startedAt": "2026-12-12T12:30:00+07:00",
        "errorMessage": None,
    }
    glossary_payload: dict[str, Any] = {
        "entries": [
            {
                "sourceTerm": "Kubernetes",
                "targetTerm": "Kubernetes",
                "sourceLang": "en",
                "targetLang": "vi",
                "notes": "Keep technical term",
            }
        ]
    }

    status = SessionStatusResponse.model_validate(status_payload)
    glossary = GlossaryPayload.model_validate(glossary_payload)

    status_wire: dict[str, Any] = json.loads(dump_camel_json(status))
    glossary_wire: dict[str, Any] = json.loads(dump_camel_json(glossary))

    assert status.state is SessionState.RUNNING
    assert status.config.target_lang is LanguageCode.VI
    assert isinstance(glossary.entries[0], GlossaryEntryDto)
    assert status_wire == {
        **status_payload,
        "config": {
            **CANONICAL_SESSION_CONFIG_PAYLOAD,
            "ttsVoiceId": None,
            "ttsSpeed": None,
            "noiseSuppressionEnabled": None,
            "speakerSeparationMode": None,
            "focusedSpeakerId": None,
        },
    }
    assert glossary_wire == glossary_payload
    assert list(status_wire) == list(SESSION_STATUS_KEYS)
    assert list(status_wire["config"]) == list(SESSION_CONFIG_V15_KEYS)
    assert [list(entry) for entry in glossary_wire["entries"]] == [list(GLOSSARY_ENTRY_KEYS)]


def test_glossary_notes_are_optional() -> None:
    entry = GlossaryEntryDto.model_validate(
        {
            "sourceTerm": "sprint",
            "targetTerm": "chạy nước rút",
            "sourceLang": "en",
            "targetLang": "vi",
        }
    )

    assert entry.notes is None
    assert json.loads(dump_camel_json(entry)) == {
        "sourceTerm": "sprint",
        "targetTerm": "chạy nước rút",
        "sourceLang": "en",
        "targetLang": "vi",
        "notes": None,
    }


def test_telemetry_event_serializes_inapplicable_fields_as_null() -> None:
    event = SidecarEventDto(
        event_type="telemetry",
        timestamp="2026-12-12T12:34:00.500+07:00",
        sequence=7,
        telemetry=_telemetry_snapshot(),
    )

    payload: dict[str, Any] = json.loads(dump_camel_json(event))

    assert payload["eventType"] == "telemetry"
    assert payload["sequence"] == 7
    # Pydantic always writes six fractional digits; both languages read them as the same instant.
    assert payload["timestamp"] == "2026-12-12T12:34:00.500000+07:00"
    assert list(payload["telemetry"]) == list(TELEMETRY_KEYS)
    applicable = ("eventType", "timestamp", "sequence", "telemetry")
    assert [key for key in SIDECAR_EVENT_KEYS if key not in applicable] == [
        key for key in payload if payload[key] is None
    ]


def test_error_event_carries_the_error_message() -> None:
    event = SidecarEventDto(
        event_type="error",
        timestamp="2026-12-12T12:34:01+07:00",
        sequence=8,
        error_message="llama-server exited with code 1",
    )

    payload: dict[str, Any] = json.loads(dump_camel_json(event))

    assert payload["eventType"] == "error"
    assert payload["errorMessage"] == "llama-server exited with code 1"
    assert payload["telemetry"] is None


def test_contract_timestamps_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError):
        TelemetrySnapshotDto.model_validate(_telemetry_snapshot(timestamp="2026-12-12T12:30:00"))
    with pytest.raises(ValidationError):
        TelemetrySnapshotDto.model_validate(_telemetry_snapshot(timestamp="2026-12-12 12:30"))


@pytest.mark.parametrize(
    ("wire", "expected"),
    [
        # .NET 8 (System.Text.Json) writes the shortest fractional form and a zero offset as +00:00.
        ("2026-12-12T12:34:00.5+07:00", datetime(2026, 12, 12, 12, 34, 0, 500000, tzinfo=UTC_7)),
        ("2026-12-12T05:30:00+00:00", datetime(2026, 12, 12, 5, 30, tzinfo=UTC)),
        # Pydantic itself always writes six fractional digits and "Z" for UTC.
        (
            "2026-12-12T12:34:00.500000+07:00",
            datetime(2026, 12, 12, 12, 34, 0, 500000, tzinfo=UTC_7),
        ),
        ("2026-12-12T05:30:00Z", datetime(2026, 12, 12, 5, 30, tzinfo=UTC)),
    ],
)
def test_timestamps_of_both_languages_parse_in_python(wire: str, expected: datetime) -> None:
    snapshot = TelemetrySnapshotDto.model_validate(_telemetry_snapshot(timestamp=wire))

    assert snapshot.timestamp == expected


def test_dump_camel_json_emits_no_python_field_names_anywhere() -> None:
    event = SidecarEventDto.model_validate_json(CANONICAL_SIDECAR_EVENT_JSON)
    status = SessionStatusResponse.model_validate(
        {
            "state": "running",
            "sessionId": "sess-20261212-123000",
            "config": CANONICAL_SESSION_CONFIG_PAYLOAD,
            "startedAt": "2026-12-12T12:30:00+07:00",
            "errorMessage": None,
        }
    )
    health = HealthResponse.model_validate_json(CANONICAL_HEALTH_RESPONSE_JSON)

    for wire in (dump_camel_json(event), dump_camel_json(status), dump_camel_json(health)):
        assert re.search(r'"[a-z0-9]+_[a-z0-9_]+"\s*:', wire) is None


# --- structured logging ---


def test_configure_logging_emits_single_line_json_records(
    root_logger_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = _redirect_stderr(monkeypatch, "cp1252")

    configure_logging(level="debug", json_format=True)
    logging.getLogger("app.core.telemetry").warning("Xin chào %s / %s", "bạn", "你好")

    lines = stderr.getvalue().decode("cp1252").splitlines()
    assert len(lines) == 1
    payload: dict[str, Any] = json.loads(lines[0])
    assert list(payload) == list(JSON_RECORD_KEYS)
    assert payload["message"] == "Xin chào bạn / 你好"
    assert payload["level"] == "WARNING"
    assert payload["logger"] == "app.core.telemetry"
    assert payload["timestamp"].endswith("Z")
    assert datetime.fromisoformat(payload["timestamp"]).tzinfo is not None


def test_json_records_carry_logged_exceptions_without_breaking_the_line(
    root_logger_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = _redirect_stderr(monkeypatch, "utf-8")

    configure_logging(level="INFO", json_format=True)
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("app.core.telemetry").exception("GPU query failed")

    lines = stderr.getvalue().decode("utf-8").splitlines()
    assert len(lines) == 1
    payload: dict[str, Any] = json.loads(lines[0])
    assert list(payload) == [*JSON_RECORD_KEYS, "exception"]
    assert "Traceback (most recent call last)" in payload["exception"]
    assert "ValueError: boom" in payload["exception"]


def test_configure_logging_emits_timestamped_human_lines(
    root_logger_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = _redirect_stderr(monkeypatch, "utf-8")

    configure_logging(level="INFO")
    logging.getLogger("app.core.config").info("ready")
    logging.getLogger("app.core.config").debug("must stay hidden")

    lines = stderr.getvalue().decode("utf-8").splitlines()
    assert len(lines) == 1
    match = HUMAN_LINE_PATTERN.match(lines[0])
    assert match is not None
    assert match.group("level") == "INFO"
    assert match.group("logger") == "app.core.config"
    assert match.group("message") == "ready"
    assert datetime.fromisoformat(lines[0].split(" | ")[0]).tzinfo is not None


def test_configure_logging_never_duplicates_handlers(
    root_logger_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = _redirect_stderr(monkeypatch, "utf-8")
    root = logging.getLogger()
    foreign_handler = logging.NullHandler()
    root.addHandler(foreign_handler)
    try:
        for json_format in (False, True, False):
            assert configure_logging(level="info", json_format=json_format) is root
        assert foreign_handler in root.handlers

        logging.getLogger("app.core.telemetry").warning("single line")
    finally:
        root.removeHandler(foreign_handler)

    assert stderr.getvalue().decode("utf-8").count("\n") == 1


def test_configure_logging_rejects_unknown_levels_without_touching_the_root_logger(
    root_logger_guard: None,
) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    handlers_before = list(root.handlers)

    with pytest.raises(ValueError, match="Unknown log level"):
        configure_logging(level="LOUD")

    assert root.level == logging.INFO
    assert root.handlers == handlers_before


# --- hardware telemetry ---


def test_telemetry_collector_reads_the_real_rtx_3050_through_nvml() -> None:
    with HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB) as collector:
        first = collector.snapshot()
        second = collector.snapshot()

    assert first.gpu_name == EXPECTED_GPU_NAME
    assert first.gpu_name.startswith(EXPECTED_GPU_NAME_PREFIX)
    assert first.vram_total_mb == pytest.approx(EXPECTED_VRAM_TOTAL_MB, abs=VRAM_TOTAL_TOLERANCE_MB)
    assert 0.0 <= first.vram_used_mb <= first.vram_total_mb
    assert first.vram_budget_mb == DEFAULT_VRAM_BUDGET_MB
    assert first.timestamp.utcoffset() is not None
    assert 0.0 <= first.cpu_percent <= 100.0
    assert 0.0 < first.ram_used_gb <= first.ram_total_gb
    total_ram_gb = psutil.virtual_memory().total / BYTES_PER_GB
    assert first.ram_total_gb == pytest.approx(total_ram_gb, abs=0.01)
    assert second.timestamp >= first.timestamp

    # Independent cross-check straight against the raw binding: the collector must
    # convert bytes to MB and decode the device name without inventing anything.
    pynvml.nvmlInit()
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        raw_total_mb = pynvml.nvmlDeviceGetMemoryInfo(handle).total / BYTES_PER_MB
        raw_name = pynvml.nvmlDeviceGetName(handle)
    finally:
        pynvml.nvmlShutdown()
    assert first.vram_total_mb == pytest.approx(raw_total_mb, abs=VRAM_TOTAL_TOLERANCE_MB)
    assert first.gpu_name == raw_name


def test_telemetry_snapshot_serializes_to_the_contract_shape() -> None:
    with HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB) as collector:
        payload: dict[str, Any] = json.loads(dump_camel_json(collector.snapshot()))

    assert list(payload) == list(TELEMETRY_KEYS)
    assert payload["gpuName"] == EXPECTED_GPU_NAME
    assert datetime.fromisoformat(payload["timestamp"]).utcoffset() is not None


@pytest.mark.parametrize("bad_budget", [0.0, -1.0, float("nan")])
def test_telemetry_collector_rejects_invalid_vram_budgets(bad_budget: float) -> None:
    with pytest.raises(ValueError, match="vram_budget_mb"):
        HardwareTelemetryCollector(vram_budget_mb=bad_budget)


def test_telemetry_collector_rejects_a_negative_device_index() -> None:
    with pytest.raises(ValueError, match="device_index"):
        HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB, device_index=-1)


def test_telemetry_collector_close_is_idempotent_and_really_releases_nvml() -> None:
    collector = HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB)

    collector.close()
    collector.close()
    collector.__exit__(None, None, None)

    with pytest.raises(RuntimeError, match="closed"):
        collector.snapshot()
    with pytest.raises(RuntimeError, match="closed"), collector:
        raise AssertionError("entering a closed collector must fail")
    with pytest.raises(pynvml.NVMLError):
        pynvml.nvmlDeviceGetHandleByIndex(0)


def test_telemetry_collector_releases_nvml_when_the_with_block_raises() -> None:
    with pytest.raises(RuntimeError, match="deliberate"), HardwareTelemetryCollector(
        vram_budget_mb=DEFAULT_VRAM_BUDGET_MB
    ) as collector:
        assert collector.snapshot().gpu_name == EXPECTED_GPU_NAME
        raise RuntimeError("deliberate")

    with pytest.raises(pynvml.NVMLError):
        pynvml.nvmlDeviceGetHandleByIndex(0)


def test_nested_collectors_do_not_shut_nvml_down_under_each_other() -> None:
    with HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB) as outer:
        inner = HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB)
        inner.close()

        assert outer.snapshot().gpu_name == EXPECTED_GPU_NAME


def test_telemetry_collector_degrades_gracefully_when_nvml_init_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_shutdown = pynvml.nvmlShutdown
    shutdown_calls: list[int] = []

    def failing_init() -> None:
        raise pynvml.NVMLError_LibraryNotFound

    def tracking_shutdown() -> None:
        shutdown_calls.append(1)
        real_shutdown()

    monkeypatch.setattr(pynvml, "nvmlInit", failing_init)
    monkeypatch.setattr(pynvml, "nvmlShutdown", tracking_shutdown)

    with caplog.at_level(logging.WARNING, logger="app.core.telemetry"):
        collector = HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB)
        try:
            snapshot = collector.snapshot()
        finally:
            collector.close()

    assert snapshot.gpu_name == UNAVAILABLE_GPU_NAME
    assert snapshot.vram_used_mb == 0.0
    assert snapshot.vram_total_mb == 0.0
    assert snapshot.vram_budget_mb == DEFAULT_VRAM_BUDGET_MB
    assert snapshot.ram_total_gb > 0.0
    assert "GPU telemetry unavailable" in caplog.text
    assert shutdown_calls == []


def test_telemetry_collector_releases_nvml_exactly_once_when_no_gpu_is_present(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_shutdown = pynvml.nvmlShutdown
    shutdown_calls: list[int] = []

    def reporting_no_devices() -> int:
        return 0

    def tracking_shutdown() -> None:
        shutdown_calls.append(1)
        real_shutdown()

    monkeypatch.setattr(pynvml, "nvmlDeviceGetCount", reporting_no_devices)
    monkeypatch.setattr(pynvml, "nvmlShutdown", tracking_shutdown)

    with caplog.at_level(logging.WARNING, logger="app.core.telemetry"):
        collector = HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB)
        snapshot = collector.snapshot()
        collector.close()
        collector.close()

    assert snapshot.gpu_name == UNAVAILABLE_GPU_NAME
    assert snapshot.vram_used_mb == 0.0
    assert snapshot.vram_total_mb == 0.0
    assert "reports 0 GPU(s)" in caplog.text
    assert shutdown_calls == [1]


def test_telemetry_collector_degrades_when_the_nvml_binding_is_missing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    simulated_import_error = "NVMLError_LibraryNotFound: simulated"
    monkeypatch.setattr(telemetry_module, "pynvml", None)
    monkeypatch.setattr(telemetry_module, "_NVML_IMPORT_ERROR", simulated_import_error)

    with caplog.at_level(logging.WARNING, logger="app.core.telemetry"):
        collector = HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB)
        snapshot = collector.snapshot()
        collector.close()

    assert snapshot.gpu_name == UNAVAILABLE_GPU_NAME
    assert snapshot.vram_used_mb == 0.0
    assert snapshot.ram_total_gb > 0.0
    assert "simulated" in caplog.text


def test_telemetry_collector_reports_a_failed_memory_query_and_recovers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_query: Callable[[object], object] = pynvml.nvmlDeviceGetMemoryInfo
    queries: list[int] = []

    def flaky_query(handle: object) -> object:
        queries.append(1)
        if len(queries) == 1:
            raise pynvml.NVMLError_GpuIsLost
        return real_query(handle)

    monkeypatch.setattr(pynvml, "nvmlDeviceGetMemoryInfo", flaky_query)

    with caplog.at_level(logging.WARNING, logger="app.core.telemetry"), HardwareTelemetryCollector(
        vram_budget_mb=DEFAULT_VRAM_BUDGET_MB
    ) as collector:
        failed = collector.snapshot()
        recovered = collector.snapshot()

    assert failed.gpu_name == UNAVAILABLE_GPU_NAME
    assert failed.vram_used_mb == 0.0
    assert failed.vram_total_mb == 0.0
    assert recovered.gpu_name == EXPECTED_GPU_NAME
    recovered_total_mb = pytest.approx(EXPECTED_VRAM_TOTAL_MB, abs=VRAM_TOTAL_TOLERANCE_MB)
    assert recovered.vram_total_mb == recovered_total_mb
    assert "NVML memory query failed" in caplog.text


def test_telemetry_collector_survives_concurrent_snapshots_and_close() -> None:
    collector = HardwareTelemetryCollector(vram_budget_mb=DEFAULT_VRAM_BUDGET_MB)
    succeeded: list[int] = []
    closed: list[int] = []
    failures: list[BaseException] = []
    worker_args = (collector, succeeded, closed, failures)
    threads = [threading.Thread(target=_snapshot_until_closed, args=worker_args) for _ in range(4)]
    try:
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 10.0
        while not succeeded and time.monotonic() < deadline:
            time.sleep(0.01)
        collector.close()
    finally:
        for thread in threads:
            thread.join(timeout=10.0)

    assert succeeded
    assert len(closed) == len(threads)
    assert failures == []
    assert not any(thread.is_alive() for thread in threads)


@pytest.mark.parametrize(
    ("used_mb", "expected"),
    [(0.0, True), (4800.0, True), (4800.01, False), (6144.0, False)],
)
def test_is_within_vram_budget_compares_used_vram_against_the_budget(
    used_mb: float, expected: bool
) -> None:
    snapshot = TelemetrySnapshotDto.model_validate(
        _telemetry_snapshot(vramUsedMb=used_mb, vramBudgetMb=DEFAULT_VRAM_BUDGET_MB)
    )

    assert is_within_vram_budget(snapshot) is expected
