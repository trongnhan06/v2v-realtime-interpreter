"""Frozen ``camelCase`` wire contracts between the Python Sidecar and the Blazor Web App.

Every model mirrors ``.ai-ops/contracts/sidecar_contract.md`` (v1.0) field by
field and is shared with the C# records in
``web/V2VInterpreter.Contracts/SidecarContracts.cs``. Fields are snake_case in
Python and ``camelCase`` on the wire, so always serialize through
:func:`dump_camel_json`: a plain ``model_dump()`` would emit the Python names.
"""

from __future__ import annotations

from enum import Enum
from typing import Final, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

_DUCKING_LEVEL_MIN: Final[float] = 0.05
_DUCKING_LEVEL_MAX: Final[float] = 1.0
_TTS_SPEED_MIN: Final[float] = 0.80
_TTS_SPEED_MAX: Final[float] = 1.55


class CamelModel(BaseModel):
    """Base model: snake_case field names in Python, ``camelCase`` aliases on the wire."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        use_enum_values=False,
    )


# The contract enums deliberately stay plain ``str, Enum`` members (frozen by the
# P0-T03 spec). ``enum.StrEnum`` suggested by ruff UP042 changes ``str()`` output.
class LanguageCode(str, Enum):  # noqa: UP042
    """Language of an utterance; ``AUTO`` is allowed for ``sourceLang`` only."""

    VI = "vi"
    EN = "en"
    ZH = "zh"
    JA = "ja"
    KO = "ko"
    FR = "fr"
    DE = "de"
    ES = "es"
    IT = "it"
    RU = "ru"
    AUTO = "auto"


class SpeakerSeparationMode(str, Enum):  # noqa: UP042
    """Multi-speaker separation policy of one session (``ADR-012`` v1.5)."""

    OFF = "off"
    DIARIZE = "diarize"
    FOCUS_DOMINANT = "focusDominant"


class AudioSourceMode(str, Enum):  # noqa: UP042
    """Where the meeting audio is captured from."""

    PROCESS_LOOPBACK = "processLoopback"
    BROWSER_TAB = "browserTab"
    MICROPHONE = "microphone"


class SpeedMode(str, Enum):  # noqa: UP042
    """Latency / quality trade-off of the streaming pipeline."""

    ULTRA_FAST = "ultraFast"
    BALANCED = "balanced"
    STABLE_2_3S = "stable2_3s"


class SessionState(str, Enum):  # noqa: UP042
    """Lifecycle state of an interpretation session."""

    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


class SidecarEventType(str, Enum):  # noqa: UP042
    """Discriminator carried by every ``SidecarEventDto`` on ``/ws/events``."""

    PARTIAL_ASR = "partialAsr"
    FINAL_ASR = "finalAsr"
    PARTIAL_MT = "partialMt"
    FINAL_MT = "finalMt"
    TTS_STATUS = "ttsStatus"
    TELEMETRY = "telemetry"
    DUCKING_STATE = "duckingState"
    SESSION_STATE = "sessionState"
    ERROR = "error"


class TranscriptExportFormat(str, Enum):  # noqa: UP042
    """File format of an exported bilingual transcript."""

    TXT = "txt"
    MD = "md"
    SRT = "srt"


class LoadedModelsDto(CamelModel):
    """Model identifiers currently loaded by the Sidecar; ``None`` means "not loaded"."""

    asr: str | None = None
    mt: str | None = None
    tts_vi: str | None = None
    tts_en_zh: str | None = None


class TelemetrySnapshotDto(CamelModel):
    """One hardware sample: GPU VRAM from NVML plus CPU / RAM counters."""

    timestamp: AwareDatetime
    gpu_name: str
    vram_used_mb: float
    vram_total_mb: float
    vram_budget_mb: float
    cpu_percent: float
    ram_used_gb: float
    ram_total_gb: float


class HealthResponse(CamelModel):
    """Response of ``GET /api/health``."""

    status: str
    sidecar_version: str
    session_state: SessionState
    llama_server_ready: bool
    loaded_models: LoadedModelsDto
    telemetry: TelemetrySnapshotDto


class AudioDeviceDto(CamelModel):
    """One Windows audio endpoint as exposed by ``sounddevice``."""

    id: int
    name: str
    host_api: str
    channels: int
    default_sample_rate: int
    is_default: bool


class AudioDevicesResponse(CamelModel):
    """Response of ``GET /api/audio/devices``."""

    inputs: list[AudioDeviceDto]
    outputs: list[AudioDeviceDto]


class AudioProcessDto(CamelModel):
    """One process that can be captured through WASAPI per-process loopback."""

    pid: int
    name: str
    display_name: str
    is_audio_active: bool


class AudioProcessesResponse(CamelModel):
    """Response of ``GET /api/audio/processes``."""

    processes: list[AudioProcessDto]


class SessionConfigDto(CamelModel):
    """Body of ``POST /api/session/start`` and ``PATCH /api/session/config``."""

    source_mode: AudioSourceMode
    target_process_pid: int | None = None
    input_device_id: int | None = None
    output_device_id: int | None = None
    source_lang: LanguageCode
    target_lang: LanguageCode
    speed_mode: SpeedMode
    auto_ducking_enabled: bool
    ducking_level: float = Field(ge=_DUCKING_LEVEL_MIN, le=_DUCKING_LEVEL_MAX)
    adaptive_speed_enabled: bool
    # ``ADR-011`` v1.1 additive extension: ``None`` selects the Ultra-Fast Piper
    # default for ``target_lang``; otherwise a voice ID from ``GET /api/tts/voices``.
    tts_voice_id: str | None = None
    # ``v1.2`` additive extension: optional fixed TTS playback speed in ``[0.80, 1.55]``.
    # ``None`` defaults to ``1.0x`` when ``adaptive_speed_enabled`` is ``False``.
    tts_speed: float | None = Field(
        default=None, ge=_TTS_SPEED_MIN, le=_TTS_SPEED_MAX, allow_inf_nan=False
    )
    # ``v1.4`` additive extension: optional CPU active noise suppression for physical
    # microphones before Silero VAD v5 (``None`` defaults to ``False`` for legacy callers).
    noise_suppression_enabled: bool | None = None
    # ``ADR-012`` v1.5 additive extension: optional multi-speaker separation policy
    # (``None`` defaults to ``"off"`` for legacy callers).
    speaker_separation_mode: SpeakerSeparationMode | None = None
    # ``v1.5`` optional speaker id (e.g. ``"spk-1"``) pinning the voice to keep during
    # overlapped speech when ``speaker_separation_mode`` is ``"focusDominant"``.
    focused_speaker_id: str | None = None

    @model_validator(mode="after")
    def _validate_language_pair(self) -> Self:
        if self.target_lang is LanguageCode.AUTO:
            raise ValueError(
                "target_lang must not be 'auto': the target language has to be explicit"
            )
        if self.source_lang is not LanguageCode.AUTO and self.source_lang is self.target_lang:
            raise ValueError(
                "source_lang must differ from target_lang when source_lang is not 'auto'"
            )
        return self


class SessionStatusResponse(CamelModel):
    """Response of the session ``start`` / ``stop`` / ``config`` endpoints."""

    state: SessionState
    session_id: str
    config: SessionConfigDto
    started_at: AwareDatetime
    error_message: str | None = None


class GlossaryEntryDto(CamelModel):
    """One live glossary term mapping."""

    source_term: str
    target_term: str
    source_lang: LanguageCode
    target_lang: LanguageCode
    notes: str | None = None


class GlossaryPayload(CamelModel):
    """Body of ``PUT /api/glossary`` and response of ``GET /api/glossary``."""

    entries: list[GlossaryEntryDto]


class GlossaryTopicDto(CamelModel):
    """Summary of one curated domain glossary pack from ``GET /api/glossary/topics``."""

    id: str
    name: str
    description: str
    term_count: int
    keywords: list[str] = Field(default_factory=list)


class GlossaryTopicsResponse(CamelModel):
    """Response of ``GET /api/glossary/topics``."""

    topics: list[GlossaryTopicDto]


class LoadGlossaryTopicRequest(CamelModel):
    """Body of ``POST /api/glossary/topics/load``."""

    topic: str
    merge: bool = True


class LoadGlossaryTopicResponse(CamelModel):
    """Response of ``POST /api/glossary/topics/load``."""

    topic: GlossaryTopicDto
    entries: list[GlossaryEntryDto]
    added_count: int


class TtsVoiceDto(CamelModel):
    """One selectable local CPU TTS voice (``0 MB`` VRAM) from ``GET /api/tts/voices``."""

    id: str
    language: LanguageCode
    display_name: str
    engine: str
    style: str
    is_default: bool
    available: bool


class TtsVoicesResponse(CamelModel):
    """Response of ``GET /api/tts/voices``."""

    voices: list[TtsVoiceDto]


class LatencyBreakdownDto(CamelModel):
    """Stage latencies of one utterance in milliseconds."""

    capture_ms: float
    asr_ms: float
    mt_ttft_ms: float
    tts_ttfa_ms: float
    total_ttfa_ms: float


class SidecarEventDto(CamelModel):
    """Uniform envelope of every message on ``/ws/events``.

    Fields that do not apply to a given ``event_type`` are ``None`` and are
    serialized as JSON ``null`` (a ``telemetry`` event fills ``telemetry`` and
    leaves ``source_text`` / ``translated_text`` empty, for example).
    """

    event_type: SidecarEventType
    timestamp: AwareDatetime
    utterance_id: str | None = None
    sequence: int
    source_lang: LanguageCode | None = None
    target_lang: LanguageCode | None = None
    source_text: str | None = None
    translated_text: str | None = None
    is_final: bool | None = None
    latency: LatencyBreakdownDto | None = None
    tts_speed_multiplier: float | None = None
    tts_queue_seconds: float | None = None
    ducking_active: bool | None = None
    telemetry: TelemetrySnapshotDto | None = None
    error_message: str | None = None
    # ``ADR-012`` v1.5 additive multi-speaker attribution fields (all optional).
    speaker_id: str | None = None
    speaker_label: str | None = None
    is_overlapping_speech: bool | None = None


def dump_camel_json(model: CamelModel) -> str:
    """Serialize ``model`` to a compact JSON string using the frozen ``camelCase`` wire names."""
    return model.model_dump_json(by_alias=True)
