"""Typed, environment-driven settings of the Python AI Engine Sidecar.

Every value can be overridden through an environment variable prefixed with
``V2V_`` (for example ``V2V_SIDECAR_PORT`` or ``V2V_VRAM_BUDGET_MB``). Unknown
``V2V_*`` variables are ignored, so unrelated tooling can share the prefix.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_PREFIX: Final[str] = "V2V_"

_PORT_MIN: Final[int] = 1024
_PORT_MAX: Final[int] = 65535
_VRAM_BUDGET_MAX_MB: Final[float] = 4800.0
_AUDIO_SAMPLE_RATE_HZ: Final[int] = 16000
_AUDIO_FRAME_SAMPLES: Final[int] = 512

_MODELS_DIR_NAME: Final[str] = "models"
_LLAMA_BIN_DIR_NAME: Final[str] = "llama-bin"
_LLAMA_SERVER_EXE_NAME: Final[str] = "llama-server.exe"
# config.py lives at <repo>/backend/app/core/, three levels below the repository root.
_REPO_ROOT_DEPTH: Final[int] = 3


def _default_repo_root() -> Path:
    """Resolve the repository root (``D:\\BTL``) from this file's own location."""
    return Path(__file__).resolve().parents[_REPO_ROOT_DEPTH]


def _default_models_dir() -> Path:
    return _default_repo_root() / _MODELS_DIR_NAME


def _default_llama_server_exe() -> Path:
    return _default_models_dir() / _LLAMA_BIN_DIR_NAME / _LLAMA_SERVER_EXE_NAME


class AppSettings(BaseSettings):
    """Runtime settings of the Sidecar, populated from ``V2V_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix=_ENV_PREFIX, extra="ignore")

    sidecar_host: str = "127.0.0.1"
    sidecar_port: int = Field(default=8001, ge=_PORT_MIN, le=_PORT_MAX)
    web_origin: str = "http://localhost:5000"
    llama_host: str = "127.0.0.1"
    llama_port: int = Field(default=8081, ge=_PORT_MIN, le=_PORT_MAX)

    repo_root: Path = Field(default_factory=_default_repo_root)
    models_dir: Path = Field(default_factory=_default_models_dir)
    llama_server_exe: Path = Field(default_factory=_default_llama_server_exe)

    audio_sample_rate: int = _AUDIO_SAMPLE_RATE_HZ
    audio_frame_samples: int = _AUDIO_FRAME_SAMPLES
    audio_channels: int = 1
    vram_budget_mb: float = Field(default=_VRAM_BUDGET_MAX_MB, gt=0.0, le=_VRAM_BUDGET_MAX_MB)
    llama_ctx_size: int = 1024
    sliding_context_sentences: int = 3
    power_profile: Literal["auto", "ac", "battery"] = "auto"
    device_preference: Literal["auto", "cuda", "cpu"] = "auto"

    log_level: str = "INFO"
    log_json: bool = False

    @field_validator("audio_sample_rate")
    @classmethod
    def _require_16khz_sample_rate(cls, value: int) -> int:
        if value != _AUDIO_SAMPLE_RATE_HZ:
            raise ValueError(
                f"audio_sample_rate must be exactly {_AUDIO_SAMPLE_RATE_HZ} Hz "
                f"(the 16 kHz mono Int16 pipeline is frozen), got {value}"
            )
        return value

    @field_validator("audio_frame_samples")
    @classmethod
    def _require_512_sample_frames(cls, value: int) -> int:
        if value != _AUDIO_FRAME_SAMPLES:
            raise ValueError(
                f"audio_frame_samples must be exactly {_AUDIO_FRAME_SAMPLES} samples "
                f"(1024-byte = 32 ms WebSocket PCM chunks), got {value}"
            )
        return value

    @model_validator(mode="after")
    def _derive_paths(self) -> Self:
        """Anchor ``models_dir`` / ``llama_server_exe`` to the settings they derive from.

        A path that was not supplied explicitly (neither by keyword nor by an
        environment variable) follows its parent, so overriding ``V2V_REPO_ROOT``
        or ``V2V_MODELS_DIR`` never leaves a stale default behind.
        """
        explicitly_set = self.model_fields_set
        if "models_dir" not in explicitly_set:
            self.models_dir = self.repo_root / _MODELS_DIR_NAME
        if "llama_server_exe" not in explicitly_set:
            self.llama_server_exe = self.models_dir / _LLAMA_BIN_DIR_NAME / _LLAMA_SERVER_EXE_NAME
        return self
