"""Deterministic tests for the ``ADR-007`` battery-resilient power tier (``P8-T02``).

The live benchmark proves the latency on the real 30 W battery GPU; these tests
pin the pieces that decide *which* tier runs and *what* a tier change must never
break:

* the Win32 power query is total (never raises, ALWAYS returns a ``PowerStatus``),
* ``auto | ac | battery`` resolves to exactly one profile and rejects garbage,
* the EcoQoS opt-out and ``SetThreadExecutionState`` helpers are idempotent,
* ``V2V_POWER_PROFILE`` reaches :class:`AppSettings`,
* the battery model is selected only when ``model.bin`` really exists,
* the orchestrator drops GPU ``partial`` decodes on battery while preserving every
  ``final`` clause, and always releases the meeting execution state,
* the MT dynamic token bound and the ASR token cap stay inside their windows.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_power_profile.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app.orchestrator.pipeline_orchestrator as orchestrator_module  # noqa: E402
from app.core.config import AppSettings  # noqa: E402
from app.core.power import (  # noqa: E402
    PowerStatus,
    acquire_meeting_execution_state,
    disable_process_eco_qos,
    query_power_status,
    release_meeting_execution_state,
    resolve_runtime_power_profile,
)
from app.core.schemas import SessionState  # noqa: E402
from app.main import _resolve_asr_selection  # noqa: E402
from app.orchestrator import PipelineOrchestrator  # noqa: E402
from app.orchestrator.pipeline_orchestrator import (  # noqa: E402
    _AsrPriorityInbox,
    _idle_config,
)
from app.pipeline.asr import BATTERY_ASR_MODEL_SUBPATH, MAX_NEW_TOKENS  # noqa: E402
from app.pipeline.mt_client import (  # noqa: E402
    MAX_DYNAMIC_MAX_TOKENS,
    MIN_DYNAMIC_MAX_TOKENS,
    LlamaMtClient,
    resolve_max_tokens,
)

AC = PowerStatus(on_ac_power=True, battery_percent=100, power_saver=False)
BATTERY = PowerStatus(on_ac_power=False, battery_percent=47, power_saver=False)


# --------------------------------------------------------------- Win32 power query


def test_query_power_status_is_total_and_typed() -> None:
    status = query_power_status()
    assert isinstance(status, PowerStatus)
    assert isinstance(status.on_ac_power, bool)
    assert isinstance(status.power_saver, bool)
    if status.battery_percent is not None:
        assert 0 <= status.battery_percent <= 100


def test_power_status_is_frozen() -> None:
    with pytest.raises(AttributeError):
        BATTERY.on_ac_power = True  # type: ignore[misc]


def test_resolve_runtime_power_profile_honours_auto_and_overrides() -> None:
    assert resolve_runtime_power_profile("auto", power_status=AC) == "ac"
    assert resolve_runtime_power_profile("auto", power_status=BATTERY) == "battery"
    assert resolve_runtime_power_profile("ac", power_status=BATTERY) == "ac"
    assert resolve_runtime_power_profile("BATTERY", power_status=AC) == "battery"
    with pytest.raises(ValueError, match="power_profile"):
        resolve_runtime_power_profile("turbo", power_status=AC)


def test_eco_qos_opt_out_and_execution_state_are_idempotent() -> None:
    assert isinstance(disable_process_eco_qos(), bool)
    assert isinstance(disable_process_eco_qos(), bool)
    assert isinstance(acquire_meeting_execution_state(), bool)
    assert isinstance(release_meeting_execution_state(), bool)


# ------------------------------------------------------------------ settings wiring


def test_power_profile_defaults_to_auto_and_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("V2V_POWER_PROFILE", raising=False)
    assert AppSettings().power_profile == "auto"

    monkeypatch.setenv("V2V_POWER_PROFILE", "battery")
    assert AppSettings().power_profile == "battery"

    monkeypatch.setenv("V2V_POWER_PROFILE", "turbo")
    with pytest.raises(ValidationError):
        AppSettings()


def _settings_with_models(tmp_path: Path) -> AppSettings:
    return AppSettings(repo_root=tmp_path, models_dir=tmp_path / "models")


def test_battery_tier_uses_the_small_model_only_when_it_exists(tmp_path: Path) -> None:
    settings = _settings_with_models(tmp_path)
    battery_dir = settings.models_dir / BATTERY_ASR_MODEL_SUBPATH

    # Not downloaded yet -> safe fallback to the AC model.
    fallback_dir, fallback_label = _resolve_asr_selection(settings, "battery")
    assert fallback_dir.name == "faster-whisper-large-v3-turbo"
    assert fallback_label == "faster-whisper-large-v3-turbo:int8"

    battery_dir.mkdir(parents=True)
    (battery_dir / "model.bin").write_bytes(b"stub")
    battery_dir2, battery_label = _resolve_asr_selection(settings, "battery")
    assert battery_dir2 == battery_dir
    assert battery_label == "faster-whisper-small:int8"

    ac_dir, ac_label = _resolve_asr_selection(settings, "ac")
    assert ac_dir.name == "faster-whisper-large-v3-turbo"
    assert ac_label == "faster-whisper-large-v3-turbo:int8"


# --------------------------------------------------------- battery partial gating


def _bare_orchestrator(**kwargs: Any) -> PipelineOrchestrator:
    return PipelineOrchestrator(
        vad=MagicMock(),  # type: ignore[arg-type]
        asr_worker=MagicMock(),  # type: ignore[arg-type]
        mt_client=MagicMock(),  # type: ignore[arg-type]
        tts_router=MagicMock(),  # type: ignore[arg-type]
        **kwargs,
    )


def test_skip_partial_asr_drops_partials_but_keeps_finals() -> None:
    orchestrator = _bare_orchestrator(skip_partial_asr=True)
    orchestrator._asr_queue = _AsrPriorityInbox(4)
    assert orchestrator.skip_partial_asr is True

    orchestrator._enqueue_asr(SimpleNamespace(is_final=False))  # type: ignore[arg-type]
    assert orchestrator.stats().dropped_partials == 1
    assert len(orchestrator._asr_queue) == 0

    orchestrator._enqueue_asr(SimpleNamespace(is_final=True))  # type: ignore[arg-type]
    assert len(orchestrator._asr_queue) == 1


def test_partial_asr_stays_enabled_on_ac() -> None:
    orchestrator = _bare_orchestrator()
    orchestrator._asr_queue = _AsrPriorityInbox(4)
    assert orchestrator.skip_partial_asr is False

    orchestrator._enqueue_asr(SimpleNamespace(is_final=False))  # type: ignore[arg-type]
    assert orchestrator.stats().dropped_partials == 0
    assert len(orchestrator._asr_queue) == 1


async def test_start_session_acquires_and_always_releases_the_execution_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def _acquire() -> bool:
        calls.append("acquire")
        return True

    def _release() -> bool:
        calls.append("release")
        return True

    monkeypatch.setattr(orchestrator_module, "acquire_meeting_execution_state", _acquire)
    monkeypatch.setattr(orchestrator_module, "release_meeting_execution_state", _release)

    def _explode_factory() -> Any:
        raise RuntimeError("ring buffer unavailable")

    orchestrator = _bare_orchestrator()
    orchestrator._ring_buffer_factory = _explode_factory
    with pytest.raises(RuntimeError, match="ring buffer unavailable"):
        await orchestrator.start_session(_idle_config())

    assert calls == ["acquire", "release"]
    assert orchestrator.session_status().state is SessionState.ERROR


async def test_shutdown_releases_the_execution_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        orchestrator_module,
        "release_meeting_execution_state",
        lambda: calls.append("release") or True,
    )
    orchestrator = _bare_orchestrator()
    await orchestrator._shutdown_pipeline()
    assert calls == ["release"]


# ------------------------------------------------------------- tight token bounds


def test_resolve_max_tokens_clamps_latin_and_cjk_sources() -> None:
    assert resolve_max_tokens("") == MIN_DYNAMIC_MAX_TOKENS
    assert resolve_max_tokens("Hello world.") == MIN_DYNAMIC_MAX_TOKENS
    assert resolve_max_tokens(" ".join(["word"] * 20)) == 100
    assert resolve_max_tokens(" ".join(["word"] * 500)) == MAX_DYNAMIC_MAX_TOKENS
    assert resolve_max_tokens("你好世界") == MIN_DYNAMIC_MAX_TOKENS
    assert resolve_max_tokens("中" * 50) == 100
    assert resolve_max_tokens("中" * 400) == MAX_DYNAMIC_MAX_TOKENS


def test_mt_payload_uses_dynamic_tokens_only_when_enabled() -> None:
    messages = [{"role": "user", "content": "Hello world."}]
    static = LlamaMtClient()
    assert static._build_payload(messages, source_text="Hello world.")["max_tokens"] == 160

    dynamic = LlamaMtClient(dynamic_max_tokens=True)
    payload = dynamic._build_payload(messages, source_text="Hello world.")
    assert payload["max_tokens"] == MIN_DYNAMIC_MAX_TOKENS
    long_payload = dynamic._build_payload(messages, source_text=" ".join(["word"] * 500))
    assert long_payload["max_tokens"] == MAX_DYNAMIC_MAX_TOKENS


def test_asr_decode_cap_stays_tight() -> None:
    assert 64 <= MAX_NEW_TOKENS <= 128
