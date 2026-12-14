"""Hardware-elastic, charger-free tests for ``ADR-009`` (``P10-T01``).

The deterministic half pins the 3-tier ladder, the Win32 P-core probe, the
mid-session power watcher, the Q8_0 KV command vector, the lock-safe ASR
hot-swap and the ``cpu_edge`` wiring without touching the GPU. Two live cases
then prove the real machine: a ``llama-server`` with ``-fa on -ctk q8_0 -ctv
q8_0 --threads <p_cores>`` keeps the KV cache warm, and the full ``cpu_edge``
path (CPU Whisper + ``-ngl 0`` llama-server) runs with ~``0 MB`` GPU VRAM.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_elastic_edge.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import psutil
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app.core.power as power_module  # noqa: E402
import app.main as main_module  # noqa: E402
from app.api.runtime import SidecarRuntime  # noqa: E402
from app.audio.ring_buffer import compute_rms_dbfs  # noqa: E402
from app.core.config import AppSettings  # noqa: E402
from app.core.power import (  # noqa: E402
    PowerProfileWatcher,
    PowerStatus,
    detect_hardware_tier,
    detect_p_core_count,
)
from app.core.telemetry import HardwareTelemetryCollector  # noqa: E402
from app.orchestrator import PipelineOrchestrator  # noqa: E402
from app.orchestrator.pipeline_orchestrator import _AsrPriorityInbox  # noqa: E402
from app.pipeline.asr import (  # noqa: E402
    BATTERY_ASR_MODEL_SUBPATH,
    FasterWhisperBackend,
    StreamingAsrWorker,
)
from app.pipeline.mt_client import LlamaMtClient  # noqa: E402
from app.pipeline.mt_server import LlamaServerConfig, LlamaServerManager  # noqa: E402
from app.pipeline.vad import VAD_FRAME_SAMPLES, VadSpeechSegment  # noqa: E402

from benchmarks.harness import (  # noqa: E402
    VramPeakMonitor,
    load_golden_manifest,
    load_wav_pcm16,
)

AC = PowerStatus(on_ac_power=True, battery_percent=100, power_saver=False)
BATTERY = PowerStatus(on_ac_power=False, battery_percent=47, power_saver=False)

LLAMA_SERVER_BIN = REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"
SMALL_MODEL_DIR = REPO_ROOT / "models" / "asr" / "faster-whisper-small"
MANIFEST_PATH = REPO_ROOT / "benchmarks" / "golden_manifest.json"
_INT16_SCALE = 32768.0

_LIVE_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()
_CPU_EDGE_READY = _LIVE_READY and (SMALL_MODEL_DIR / "model.bin").is_file()


# ----------------------------------------------------------------- P-core probing


def test_detect_p_core_count_is_clamped_and_total(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(power_module, "_query_win32_p_core_count", lambda: 0)
    assert detect_p_core_count() == 2

    monkeypatch.setattr(power_module, "_query_win32_p_core_count", lambda: 99)
    assert detect_p_core_count() == 16

    monkeypatch.setattr(power_module, "_query_win32_p_core_count", lambda: None)
    monkeypatch.setattr(power_module, "_fallback_physical_core_count", lambda: 5)
    assert detect_p_core_count() == 5


def test_detect_p_core_count_on_this_workstation_is_plausible() -> None:
    count = detect_p_core_count()
    assert 2 <= count <= 16


# -------------------------------------------------------------- 3-tier ladder


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"device_preference": "cpu", "cuda_device_count": 2, "power_status": AC}, "cpu_edge"),
        ({"cuda_device_count": 0, "power_status": AC}, "cpu_edge"),
        (
            {"cuda_device_count": 1, "vram_total_mb": 2000.0, "power_status": AC},
            "cpu_edge",
        ),
        (
            {"cuda_device_count": 1, "vram_total_mb": 4000.0, "power_status": AC},
            "gpu_battery",
        ),
        (
            {"cuda_device_count": 1, "vram_total_mb": 6000.0, "power_status": AC},
            "gpu_ac",
        ),
        (
            {"cuda_device_count": 1, "vram_total_mb": 6000.0, "power_status": BATTERY},
            "gpu_battery",
        ),
        (
            {
                "cuda_device_count": 1,
                "power_profile": "battery",
                "power_status": AC,
            },
            "gpu_battery",
        ),
        (
            {
                "cuda_device_count": 1,
                "power_profile": "ac",
                "power_status": BATTERY,
            },
            "gpu_ac",
        ),
    ],
)
def test_detect_hardware_tier_ladder(kwargs: dict[str, Any], expected: str) -> None:
    assert detect_hardware_tier(**kwargs) == expected


def test_detect_hardware_tier_rejects_bad_device_preference() -> None:
    with pytest.raises(ValueError, match="device_preference"):
        detect_hardware_tier(
            device_preference="tpu", cuda_device_count=1, power_status=AC
        )


# ----------------------------------------------------------- power watcher


def test_power_watcher_switches_to_battery_immediately() -> None:
    transitions: list[str] = []
    watcher = PowerProfileWatcher("ac", transitions.append, query_fn=lambda: BATTERY)
    assert watcher.poll_once() == "battery"
    assert transitions == ["battery"]
    assert watcher.current_profile == "battery"
    assert watcher.poll_once() is None


def test_power_watcher_requires_five_stable_seconds_on_ac() -> None:
    transitions: list[str] = []
    now = [100.0]
    state = {"status": BATTERY}
    watcher = PowerProfileWatcher(
        "battery",
        transitions.append,
        ac_hysteresis_s=5.0,
        query_fn=lambda: state["status"],
        clock=lambda: now[0],
    )

    state["status"] = AC
    assert watcher.poll_once() is None  # starts the AC timer

    now[0] = 102.5
    state["status"] = BATTERY
    assert watcher.poll_once() is None  # flap cancels the pending switch

    state["status"] = AC
    assert watcher.poll_once() is None  # timer restarts at 102.5
    now[0] = 107.4
    assert watcher.poll_once() is None  # only 4.9 s stable

    now[0] = 107.5
    assert watcher.poll_once() == "ac"
    assert transitions == ["ac"]
    assert watcher.current_profile == "ac"


def test_power_watcher_isolates_callback_and_query_failures() -> None:
    def _boom(_profile: str) -> None:
        raise RuntimeError("callback exploded")

    failing_callback = PowerProfileWatcher("ac", _boom, query_fn=lambda: BATTERY)
    assert failing_callback.poll_once() == "battery"

    def _raise() -> PowerStatus:
        raise RuntimeError("Win32 unavailable")

    failing_query = PowerProfileWatcher("ac", lambda _profile: None, query_fn=_raise)
    assert failing_query.poll_once() is None
    assert failing_query.current_profile == "ac"


async def test_power_watcher_background_loop_notifies_and_stops() -> None:
    seen: list[str] = []
    notified = asyncio.Event()

    async def _on_change(profile: str) -> None:
        seen.append(profile)
        notified.set()

    watcher = PowerProfileWatcher(
        "ac", _on_change, poll_interval_s=0.01, query_fn=lambda: BATTERY
    )
    watcher.start()
    await asyncio.wait_for(notified.wait(), timeout=2.0)
    await watcher.stop()
    assert seen == ["battery"]
    assert watcher.is_running is False


# ------------------------------------------------------- llama-server arguments


def _llama_config(tmp_path: Path, **overrides: Any) -> LlamaServerConfig:
    params: dict[str, Any] = {
        "executable_path": tmp_path / "llama-server.exe",
        "model_path": tmp_path / "model.gguf",
        "port": 18081,
        "ctx_size": 1024,
        "threads": 6,
    }
    params.update(overrides)
    return LlamaServerConfig(**params)


def test_llama_command_enables_q8_0_kv_and_p_core_threads(tmp_path: Path) -> None:
    command = LlamaServerManager(_llama_config(tmp_path)).build_command()
    assert command[command.index("--flash-attn") + 1] == "on"
    assert command[command.index("--cache-type-k") + 1] == "q8_0"
    assert command[command.index("--cache-type-v") + 1] == "q8_0"
    assert command[command.index("--threads") + 1] == "6"
    assert command[command.index("--n-gpu-layers") + 1] == "99"


def test_llama_command_cpu_edge_uses_zero_gpu_layers_and_no_kv_flags_without_flash(
    tmp_path: Path,
) -> None:
    command = LlamaServerManager(
        _llama_config(tmp_path, n_gpu_layers=0, threads=4)
    ).build_command()
    assert command[command.index("--n-gpu-layers") + 1] == "0"
    assert command[command.index("--threads") + 1] == "4"

    no_flash = LlamaServerManager(
        _llama_config(tmp_path, flash_attn="off")
    ).build_command()
    assert "--cache-type-k" not in no_flash
    assert "--cache-type-v" not in no_flash


def test_cpu_edge_hides_cuda_devices_from_the_child(tmp_path: Path) -> None:
    cpu_manager = LlamaServerManager(
        _llama_config(tmp_path, n_gpu_layers=0, threads=4)
    )
    environment = cpu_manager.build_environment()
    assert environment is not None
    assert environment["CUDA_VISIBLE_DEVICES"] == "-1"
    assert environment["PATH"] == os.environ["PATH"]

    gpu_manager = LlamaServerManager(_llama_config(tmp_path, n_gpu_layers=99, threads=4))
    assert gpu_manager.build_environment() is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"threads": 0},
        {"cache_type_k": ""},
        {"cache_type_v": " "},
    ],
)
def test_llama_config_rejects_invalid_low_power_flags(
    tmp_path: Path, overrides: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        _llama_config(tmp_path, **overrides)


# ------------------------------------------------------------ mid-session swap


def _bare_orchestrator() -> PipelineOrchestrator:
    return PipelineOrchestrator(
        vad=MagicMock(),  # type: ignore[arg-type]
        asr_worker=MagicMock(),  # type: ignore[arg-type]
        mt_client=MagicMock(),  # type: ignore[arg-type]
        tts_router=MagicMock(),  # type: ignore[arg-type]
    )


def test_orchestrator_toggles_partial_asr_mid_session() -> None:
    orchestrator = _bare_orchestrator()
    orchestrator._asr_queue = _AsrPriorityInbox(4)
    assert orchestrator.skip_partial_asr is False

    orchestrator.set_skip_partial_asr(True)
    orchestrator._enqueue_asr(SimpleNamespace(is_final=False))  # type: ignore[arg-type]
    assert orchestrator.stats().dropped_partials == 1
    assert len(orchestrator._asr_queue) == 0

    orchestrator.set_skip_partial_asr(False)
    orchestrator._enqueue_asr(SimpleNamespace(is_final=False))  # type: ignore[arg-type]
    assert len(orchestrator._asr_queue) == 1


class _SwitchingBackend:
    def __init__(self, *, supported: bool = True) -> None:
        self.supported = supported
        self.calls: list[tuple[Path, str | None, int | None]] = []

    @property
    def is_loaded(self) -> bool:
        return True

    def load(self) -> None:
        return None

    def unload(self) -> None:
        return None

    def transcribe(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("transcribe is not part of this contract test")

    def switch_model(self, model_path: Path | str, **kwargs: Any) -> bool:
        if not self.supported:
            raise AssertionError("switch_model must not be called")
        self.calls.append((Path(model_path), kwargs.get("device"), kwargs.get("cpu_threads")))
        return True


def test_worker_switch_model_delegates_and_clears_rolling_context(tmp_path: Path) -> None:
    backend = _SwitchingBackend()
    worker = StreamingAsrWorker(backend=backend)  # type: ignore[arg-type]
    worker.set_recent_context("the previous clean sentence")
    assert worker._recent_context is not None

    swapped = worker.switch_model(tmp_path / "faster-whisper-small", device="cpu", cpu_threads=6)
    assert swapped is True
    assert backend.calls == [(tmp_path / "faster-whisper-small", "cpu", 6)]
    assert worker._recent_context is None


def test_worker_switch_model_returns_false_for_backends_without_support() -> None:
    class _PlainBackend:
        is_loaded = True

        def load(self) -> None:
            return None

        def unload(self) -> None:
            return None

        def transcribe(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("not used")

    worker = StreamingAsrWorker(backend=_PlainBackend())  # type: ignore[arg-type]
    assert worker.switch_model("ignored") is False


def test_faster_whisper_backend_switch_model_reloads_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    backend = FasterWhisperBackend(tmp_path / "large-v3-turbo")
    reloads: list[bool] = []
    monkeypatch.setattr(backend, "_load_model_locked", lambda: reloads.append(True))
    backend._model = object()

    assert backend.switch_model(tmp_path / "small") is True
    assert backend._model_path == tmp_path / "small"
    assert reloads == [True]
    assert backend.switch_model(tmp_path / "small") is False
    assert reloads == [True]


def test_cpu_backend_skips_cuda_registration_and_pins_p_core_threads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app as app_package
    import faster_whisper

    registered: list[bool] = []
    monkeypatch.setattr(
        app_package, "register_cuda_dll_dirs", lambda: registered.append(True) or []
    )
    captured: dict[str, Any] = {}

    class FakeWhisperModel:
        def __init__(self, model_path: str, **kwargs: Any) -> None:
            captured["model_path"] = model_path
            captured["kwargs"] = kwargs

        def transcribe(self, audio: np.ndarray, **kwargs: Any) -> tuple[Any, Any]:
            return iter(()), types.SimpleNamespace(language="en", language_probability=0.9)

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    backend = FasterWhisperBackend(
        tmp_path, device="cpu", compute_type="int8", cpu_threads=6
    )
    backend.load()

    assert registered == []
    assert captured["kwargs"] == {"device": "cpu", "compute_type": "int8", "cpu_threads": 6}


# --------------------------------------------------------------- runtime wiring


def test_runtime_set_asr_model_label_updates_the_health_label() -> None:
    runtime = SidecarRuntime(
        settings=AppSettings(),
        telemetry=MagicMock(),
        discovery=MagicMock(),
        orchestrator=MagicMock(),
        asr_model_label="faster-whisper-large-v3-turbo:int8",
    )
    runtime.set_asr_model_label("faster-whisper-small:int8")
    assert runtime._asr_model_label == "faster-whisper-small:int8"


async def test_shutdown_stops_the_power_watcher_before_unloading_models() -> None:
    order: list[str] = []

    class FakeWatcher:
        async def stop(self) -> None:
            order.append("watcher")

    async def _stop_session() -> None:
        order.append("session")

    runtime = SidecarRuntime(
        settings=AppSettings(),
        telemetry=None,  # type: ignore[arg-type]
        discovery=MagicMock(),
        orchestrator=SimpleNamespace(stop_session=_stop_session),
    )
    runtime.power_watcher = FakeWatcher()  # type: ignore[attr-defined]
    await main_module._shutdown_runtime(runtime)
    assert order == ["watcher", "session"]
    assert runtime.power_watcher is None  # type: ignore[attr-defined]


def test_build_production_runtime_wires_the_cpu_edge_tier(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    small_dir = tmp_path / "models" / BATTERY_ASR_MODEL_SUBPATH
    small_dir.mkdir(parents=True)
    (small_dir / "model.bin").write_bytes(b"stub")

    monkeypatch.setattr(main_module, "query_power_status", lambda: BATTERY)
    monkeypatch.setattr(main_module, "detect_p_core_count", lambda: 6)
    monkeypatch.setattr(main_module, "detect_hardware_tier", lambda **_: "cpu_edge")
    monkeypatch.setattr(main_module, "disable_process_eco_qos", lambda: True)
    monkeypatch.setattr(
        HardwareTelemetryCollector,
        "snapshot",
        lambda self: SimpleNamespace(vram_total_mb=2000.0),
    )
    settings = AppSettings(
        repo_root=tmp_path,
        models_dir=tmp_path / "models",
        power_profile="auto",
        device_preference="cpu",
    )
    runtime = main_module.build_production_runtime(settings)

    state = runtime.power_state  # type: ignore[attr-defined]
    assert state["compute_tier"] == "cpu_edge"
    assert state["p_cores"] == 6
    assert state["llama_kv_cache_type"] == "q8_0"
    assert state["hot_swaps"] == 0
    assert state["skip_partial_asr"] is True
    assert state["asr_model"] == "faster-whisper-small:int8"

    assert runtime.llama_server.config.n_gpu_layers == 0
    assert runtime.llama_server.config.threads == 6
    assert runtime.tts_router.num_threads == 4
    backend = runtime.asr_worker._backend
    assert (backend.device, backend.compute_type, backend.cpu_threads) == ("cpu", "int8", 6)


def test_committed_report_records_the_elastic_edge_fields() -> None:
    report_path = REPO_ROOT / "benchmarks" / "continuous_realtime_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    power = report["power_state"]
    assert power["compute_tier"] in {"gpu_ac", "gpu_battery", "cpu_edge"}
    assert isinstance(power["p_cores"], int) and 2 <= power["p_cores"] <= 16
    assert power["llama_kv_cache_type"] == "q8_0"
    assert isinstance(power["hot_swaps"], int) and power["hot_swaps"] >= 0
    assert report["continuous_gates"]["all_passed"] is True


# ---------------------------------------------------------------- live proofs


def _llama_server_pids() -> list[int]:
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        if str(proc.info.get("name") or "").lower() == "llama-server.exe":
            pids.append(int(proc.info["pid"]))
    return pids


def _golden_segment(clip: Any) -> VadSpeechSegment:
    pcm, rate = load_wav_pcm16(clip.wav_path)
    samples = pcm.astype(np.float32) / _INT16_SCALE
    return VadSpeechSegment(
        segment_id=1,
        audio=samples,
        sample_rate_hz=rate,
        is_final=True,
        commit_reason="flush",
        duration_ms=samples.size * 1000.0 / rate,
        speech_frames=max(samples.size // VAD_FRAME_SAMPLES, 1),
        mean_speech_prob=0.90,
        max_speech_prob=0.98,
        rms_dbfs=compute_rms_dbfs(samples),
        commit_timestamp_s=700.0,
    )


@pytest.mark.skipif(not _LIVE_READY, reason="llama-server binary or MT GGUF not found")
async def test_live_llama_server_q8_0_kv_cache(tmp_path: Path) -> None:
    p_cores = detect_p_core_count()
    config = LlamaServerConfig(
        executable_path=LLAMA_SERVER_BIN,
        model_path=MT_MODEL_PATH,
        log_path=tmp_path / "live-q8-kv.log",
        health_timeout_s=120.0,
        cache_type_k="q8_0",
        cache_type_v="q8_0",
        threads=p_cores,
    )
    manager = LlamaServerManager(config)
    monitor = VramPeakMonitor(vram_budget_mb=1800.0, interval_s=0.05)
    try:
        with monitor:
            await manager.start()
            status = manager.status()
            async with LlamaMtClient(server_manager=manager) as client:
                first = await client.translate("Good morning, everyone.", "vi")
                second = await client.translate("Chào mọi người, chúng ta bắt đầu.", "en")
        summary = monitor.summary()
        assert status.running is True
        assert status.ready is True
        assert status.job_assigned is True
        assert first.text.strip()
        assert second.text.strip()
        assert second.prompt_cache_hit is True
        assert second.cache_n > 0
        assert summary.delta_vram_mb <= 1800.0
    finally:
        await manager.close()
    assert _llama_server_pids() == []


@pytest.mark.skipif(
    not _CPU_EDGE_READY, reason="small ASR model, llama-server binary or MT GGUF missing"
)
async def test_live_cpu_edge_runs_without_gpu_vram(tmp_path: Path) -> None:
    p_cores = detect_p_core_count()
    clips = {clip.clip_id: clip for clip in load_golden_manifest(MANIFEST_PATH)}
    segment = _golden_segment(clips["en_01"])

    backend = FasterWhisperBackend(
        SMALL_MODEL_DIR, device="cpu", compute_type="int8", cpu_threads=p_cores
    )
    manager = LlamaServerManager(
        LlamaServerConfig(
            executable_path=LLAMA_SERVER_BIN,
            model_path=MT_MODEL_PATH,
            log_path=tmp_path / "live-cpu-edge.log",
            health_timeout_s=120.0,
            n_gpu_layers=0,
            cache_type_k="q8_0",
            cache_type_v="q8_0",
            threads=p_cores,
        )
    )
    monitor = VramPeakMonitor(vram_budget_mb=512.0, interval_s=0.05)
    try:
        with monitor:
            backend.load()
            result = backend.transcribe(
                segment.audio, language="en", initial_prompt=None, hotwords=None
            )
            transcript = " ".join(item.text.strip() for item in result.segments).strip()
            await manager.start()
            async with LlamaMtClient(server_manager=manager) as client:
                translation = await client.translate("Good morning, everyone.", "vi")
        summary = monitor.summary()
        assert transcript
        assert translation.text.strip()
        assert summary.delta_vram_mb <= 64.0
    finally:
        backend.unload()
        await manager.close()
    assert _llama_server_pids() == []
