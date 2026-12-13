"""Tests for the Phase 2 ``pycaw`` auto-ducking controller (``P2-T04``).

Covers the pure ramp/process-tree helpers, configuration validation, the
write-once baseline snapshot, smooth and interruptible ramps, live
``ducking_level`` changes, multi-session handling, every crash-safe restore path
(``stop``, ``__exit__``, ``atexit``, ``restore_now``), the non-blocking hook used
by ``HeadphoneOutputEngine``, a full engine→ducker integration test, and two live
non-destructive COM probes.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_audio_ducking.py -v
"""

from __future__ import annotations

import gc
import os
import subprocess
import sys
import threading
import time
import weakref
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.audio import ducking  # noqa: E402  (the path bootstrap must run first)
from app.audio.ducking import (  # noqa: E402
    DEFAULT_RAMP_STEP_MS,
    AutoDuckingController,
    DuckingStats,
    PycawVolumeBackend,
    compute_ramp_steps,
    resolve_process_tree_pids,
)
from app.audio.playback import HeadphoneOutputEngine  # noqa: E402

LIVE = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only audio stack")
TARGET_PID = 4242
_CREATED: list[AutoDuckingController] = []


class _FakeBackend:
    """In-memory mixer used by every non-live test."""

    def __init__(self, volumes: dict[int, float]) -> None:
        self._lock = threading.Lock()
        self.volumes = dict(volumes)
        self.set_calls: list[tuple[int, float]] = []
        self.fail_pids: set[int] = set()
        self.on_set: Any = None

    def get_volumes(self, pids: set[int]) -> dict[int, float]:
        with self._lock:
            return {pid: self.volumes[pid] for pid in pids if pid in self.volumes}

    def set_volume(self, pid: int, level: float) -> bool:
        with self._lock:
            self.set_calls.append((pid, level))
            if pid in self.fail_pids or pid not in self.volumes:
                return False
            self.volumes[pid] = level
        hook = self.on_set
        if hook is not None:
            hook(level)
        return True


class _MultiSessionBackend:
    """One PID owning several WASAPI sessions (Zoom opens more than one)."""

    def __init__(self, sessions: dict[int, list[float]]) -> None:
        self._lock = threading.Lock()
        self.sessions = {pid: list(levels) for pid, levels in sessions.items()}

    def get_volumes(self, pids: set[int]) -> dict[int, float]:
        with self._lock:
            return {
                pid: self.sessions[pid][0] for pid in pids if pid in self.sessions
            }

    def set_volume(self, pid: int, level: float) -> bool:
        with self._lock:
            if pid not in self.sessions:
                return False
            self.sessions[pid] = [level for _ in self.sessions[pid]]
            return True


class _FakeOutputStream:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.started = 0
        self.stopped = 0
        self.closed = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def close(self) -> None:
        self.closed += 1

    @property
    def callback(self) -> Any:
        return self.kwargs["callback"]


def _wait_until(predicate: Any, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _controller(backend: Any, **kwargs: Any) -> AutoDuckingController:
    kwargs.setdefault("target_pid", TARGET_PID)
    kwargs.setdefault("pid_resolver", lambda pid: {pid})
    kwargs.setdefault("sleep_fn", lambda seconds: None)
    controller = AutoDuckingController(backend=backend, **kwargs)
    _CREATED.append(controller)
    return controller


@pytest.fixture(autouse=True)
def _stop_controllers() -> Any:
    """Never leak a COM worker thread when an assertion fails mid-test."""
    yield
    while _CREATED:
        controller = _CREATED.pop()
        try:
            controller.stop()
        except Exception as exc:  # pragma: no cover - teardown must never raise
            print(f"controller teardown failed: {exc}")


# --------------------------------------------------------------- pure helpers


def test_pure_helpers_ramp_steps_and_process_tree() -> None:
    steps = compute_ramp_steps(0.65, 0.13, 80.0)
    assert len(steps) == round(80.0 / DEFAULT_RAMP_STEP_MS)
    assert steps[-1] == pytest.approx(0.13)
    assert all(later < earlier for earlier, later in zip(steps, steps[1:], strict=False))
    assert all(0.0 <= level <= 1.0 for level in steps)

    assert compute_ramp_steps(0.4, 0.7, 0.0) == [pytest.approx(0.7)]
    assert compute_ramp_steps(0.4, 0.4, 80.0) == [pytest.approx(0.4)]
    clamped = compute_ramp_steps(2.0, -1.0, 32.0)
    assert clamped == [pytest.approx(0.5), 0.0]
    with pytest.raises(ValueError, match="step_ms"):
        compute_ramp_steps(0.2, 0.8, 80.0, step_ms=0.0)

    assert resolve_process_tree_pids(4) == set()
    assert resolve_process_tree_pids(2, self_pid=99) == set()
    assert resolve_process_tree_pids(os.getpid()) == set()
    assert resolve_process_tree_pids(999_999) == {999_999}

    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(5)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        line = parent.stdout.readline() if parent.stdout is not None else ""
        grandchild_pid = int(line.strip())
        tree = resolve_process_tree_pids(parent.pid)
        assert parent.pid in tree
        assert grandchild_pid in tree
    finally:
        parent.terminate()
        parent.wait(timeout=5.0)


def test_configuration_validation_rejects_unsafe_values() -> None:
    backend = _FakeBackend({TARGET_PID: 0.5})
    with pytest.raises(ValueError, match="ducking_level"):
        AutoDuckingController(backend=backend, ducking_level=0.01)
    with pytest.raises(ValueError, match="ducking_level"):
        AutoDuckingController(backend=backend, ducking_level=1.5)
    with pytest.raises(ValueError, match="duck_ramp_ms"):
        AutoDuckingController(backend=backend, duck_ramp_ms=-1.0)
    with pytest.raises(ValueError, match="restore_ramp_ms"):
        AutoDuckingController(backend=backend, restore_ramp_ms=-1.0)
    with pytest.raises(ValueError, match="ramp_step_ms"):
        AutoDuckingController(backend=backend, ramp_step_ms=0.0)
    with pytest.raises(ValueError, match="own Sidecar PID"):
        AutoDuckingController(backend=backend, target_pid=os.getpid())
    with pytest.raises(ValueError, match="own Sidecar PID"):
        AutoDuckingController(backend=backend, target_pid=4)
    with pytest.raises(ValueError, match="ducking_level"):
        _controller(backend).set_ducking_level(0.01)

    controller = _controller(backend)
    with pytest.raises(ValueError, match="own Sidecar PID"):
        controller.set_target_pid(os.getpid())
    with pytest.raises(ValueError, match="timeout_s"):
        controller.wait_until_settled(-1.0)


# ----------------------------------------------------- duck / restore cycles


def test_duck_and_restore_returns_exact_original_volume() -> None:
    backend = _FakeBackend({TARGET_PID: 0.65})
    controller = _controller(backend)
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.13)
    stats = controller.stats()
    assert stats.is_ducked is True
    assert stats.saved_volumes == {TARGET_PID: pytest.approx(0.65)}
    assert stats.duck_count == 1
    assert stats.tracked_pids == (TARGET_PID,)

    controller.on_speaking_changed(False)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.65)
    stats = controller.stats()
    assert stats.is_ducked is False
    assert stats.saved_volumes == {}
    assert stats.restore_count == 1
    assert stats.duck_count == 1


def test_baseline_is_captured_once_across_repeated_cycles() -> None:
    backend = _FakeBackend({TARGET_PID: 0.65})
    controller = _controller(backend)
    controller.start()

    for _ in range(3):
        controller.on_speaking_changed(True)
        assert controller.wait_until_settled(2.0)
        assert controller.stats().saved_volumes == {TARGET_PID: pytest.approx(0.65)}
        assert backend.volumes[TARGET_PID] == pytest.approx(0.13)
        controller.on_speaking_changed(False)
        assert controller.wait_until_settled(2.0)
        assert backend.volumes[TARGET_PID] == pytest.approx(0.65)

    stats = controller.stats()
    assert stats.duck_count == 3
    assert stats.restore_count == 3
    assert stats.saved_volumes == {}


def test_ramp_writes_are_smooth_and_monotonic() -> None:
    backend = _FakeBackend({TARGET_PID: 0.60})
    controller = _controller(backend, duck_ramp_ms=64.0)
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)

    levels = [level for _, level in backend.set_calls]
    assert levels == pytest.approx(compute_ramp_steps(0.60, 0.12, 64.0))
    assert len(levels) == 4
    assert levels[-1] == pytest.approx(0.12)


def test_ducking_level_change_mid_duck_keeps_baseline() -> None:
    backend = _FakeBackend({TARGET_PID: 0.65})
    controller = _controller(backend, ducking_level=0.5)
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.325)

    controller.set_ducking_level(0.2)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.13)
    assert controller.stats().saved_volumes == {TARGET_PID: pytest.approx(0.65)}

    controller.on_speaking_changed(False)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.65)


def test_new_speech_interrupts_restore_ramp_and_re_ducks() -> None:
    backend = _FakeBackend({TARGET_PID: 0.60})
    controller = _controller(backend, duck_ramp_ms=0.0, restore_ramp_ms=96.0)
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.12)

    interrupt = threading.Event()

    def hook(level: float) -> None:
        if level > 0.13 and not interrupt.is_set():
            interrupt.set()
            controller.on_speaking_changed(True)  # TTS speaks again mid-restore

    backend.on_set = hook
    controller.on_speaking_changed(False)
    assert interrupt.wait(2.0)
    assert controller.wait_until_settled(3.0)

    assert backend.volumes[TARGET_PID] == pytest.approx(0.12)
    stats = controller.stats()
    assert stats.is_ducked is True
    assert stats.saved_volumes == {TARGET_PID: pytest.approx(0.60)}
    assert stats.restore_count == 0

    backend.on_set = None
    controller.on_speaking_changed(False)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.60)
    assert controller.stats().restore_count == 1


def test_on_speaking_changed_never_blocks_during_a_ramp() -> None:
    backend = _FakeBackend({TARGET_PID: 1.0})
    controller = _controller(backend, duck_ramp_ms=400.0, restore_ramp_ms=0.0)
    controller.start()

    controller.on_speaking_changed(True)
    time.sleep(0.05)  # mid-ramp: the worker sleeps 16 ms between steps

    started_at = time.perf_counter()
    controller.on_speaking_changed(False)
    elapsed = time.perf_counter() - started_at

    assert elapsed < 0.02
    assert controller.wait_until_settled(3.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(1.0)
    assert controller.stats().is_ducked is False


def test_enabled_toggle_blocks_and_releases_ducking() -> None:
    backend = _FakeBackend({TARGET_PID: 0.7})
    controller = _controller(backend, enabled=False)
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.7)
    assert backend.set_calls == []
    assert controller.stats().is_ducked is False

    controller.set_enabled(True)
    controller.on_speaking_changed(False)
    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.14)

    controller.set_enabled(False)  # disabling mid-speech restores smoothly
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.7)
    assert controller.stats().enabled is False


def test_multi_session_pid_and_restore_now_count() -> None:
    backend = _MultiSessionBackend({TARGET_PID: [0.5, 0.5], 5151: [0.8, 0.8]})
    controller = _controller(
        backend,
        pid_resolver=lambda pid: {TARGET_PID, 5151},
    )
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.sessions[TARGET_PID] == pytest.approx([0.10, 0.10])
    assert backend.sessions[5151] == pytest.approx([0.16, 0.16])
    assert controller.stats().tracked_pids == (TARGET_PID, 5151)

    restored = controller.restore_now()
    assert restored == 2
    assert backend.sessions[TARGET_PID] == pytest.approx([0.5, 0.5])
    assert backend.sessions[5151] == pytest.approx([0.8, 0.8])
    assert controller.stats().saved_volumes == {}
    assert controller.restore_now() == 0


def test_set_target_pid_restores_the_previous_target() -> None:
    backend = _FakeBackend({TARGET_PID: 0.6, 5151: 0.4})
    controller = _controller(backend)
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.12)

    controller.set_target_pid(5151)
    assert controller.wait_until_settled(2.0)

    assert backend.volumes[TARGET_PID] == pytest.approx(0.6)
    assert backend.volumes[5151] == pytest.approx(0.08)
    assert controller.stats().target_pid == 5151

    controller.on_speaking_changed(False)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[5151] == pytest.approx(0.4)


def test_state_change_callback_reports_transitions() -> None:
    backend = _FakeBackend({TARGET_PID: 0.5})
    snapshots: list[tuple[bool, bool, dict[int, float]]] = []
    controller = _controller(
        backend,
        on_state_change=lambda stats: snapshots.append(
            (stats.is_ducked, stats.running, dict(stats.saved_volumes))
        ),
    )
    controller.start()

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    controller.on_speaking_changed(False)
    assert controller.wait_until_settled(2.0)

    assert _wait_until(lambda: len(snapshots) == 2)
    assert snapshots[0][0] is True and snapshots[0][2] == {TARGET_PID: pytest.approx(0.5)}
    assert snapshots[1][0] is False and snapshots[1][2] == {}

    callback_error = AutoDuckingController(
        backend=_FakeBackend({TARGET_PID: 0.5}),
        target_pid=TARGET_PID,
        pid_resolver=lambda pid: {pid},
        sleep_fn=lambda seconds: None,
        on_state_change=lambda stats: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    _CREATED.append(callback_error)
    callback_error.start()
    callback_error.on_speaking_changed(True)
    assert callback_error.wait_until_settled(2.0)
    assert callback_error.stats().is_ducked is True


# ------------------------------------------------------- crash-safe restores


def test_stop_restores_and_joins_the_com_worker() -> None:
    backend = _FakeBackend({TARGET_PID: 0.75})
    controller = _controller(backend)
    controller.start()
    assert any(t.name == ducking.WORKER_THREAD_NAME for t in threading.enumerate())

    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.15)

    controller.stop()
    controller.stop()  # idempotent

    assert backend.volumes[TARGET_PID] == pytest.approx(0.75)
    assert controller.is_running is False
    assert controller.stats().saved_volumes == {}
    assert not any(t.name == ducking.WORKER_THREAD_NAME for t in threading.enumerate())


def test_exception_inside_with_block_still_restores() -> None:
    backend = _FakeBackend({TARGET_PID: 0.45})
    controller = _controller(backend)

    with pytest.raises(RuntimeError, match="session crashed"), controller:
        controller.on_speaking_changed(True)
        assert controller.wait_until_settled(2.0)
        assert backend.volumes[TARGET_PID] == pytest.approx(0.09)
        raise RuntimeError("session crashed")

    assert backend.volumes[TARGET_PID] == pytest.approx(0.45)
    assert not any(t.name == ducking.WORKER_THREAD_NAME for t in threading.enumerate())


def test_atexit_hook_restores_saved_volumes() -> None:
    backend = _FakeBackend({TARGET_PID: 0.55})
    controller = _controller(backend)
    controller.start()
    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)
    assert backend.volumes[TARGET_PID] == pytest.approx(0.11)

    ducking._atexit_restore(weakref.ref(controller))

    assert backend.volumes[TARGET_PID] == pytest.approx(0.55)
    assert controller.stats().saved_volumes == {}

    collector_target = AutoDuckingController(target_pid=None, sleep_fn=lambda seconds: None)
    dead_ref = weakref.ref(collector_target)
    del collector_target
    gc.collect()
    assert dead_ref() is None
    assert ducking._atexit_restore(dead_ref) is None


def test_partial_backend_failure_keeps_the_baseline_for_the_next_attempt() -> None:
    backend = _FakeBackend({TARGET_PID: 0.8})
    controller = _controller(backend)
    controller.start()
    controller.on_speaking_changed(True)
    assert controller.wait_until_settled(2.0)

    backend.fail_pids.add(TARGET_PID)
    controller.on_speaking_changed(False)
    assert controller.wait_until_settled(2.0)
    assert controller.stats().saved_volumes == {TARGET_PID: pytest.approx(0.8)}

    backend.fail_pids.discard(TARGET_PID)
    controller.restore_now()
    assert backend.volumes[TARGET_PID] == pytest.approx(0.8)
    assert controller.stats().saved_volumes == {}


def test_ducking_stats_snapshot_is_immutable() -> None:
    stats = DuckingStats(
        running=True,
        enabled=True,
        is_ducked=False,
        target_pid=TARGET_PID,
        ducking_level=0.2,
        tracked_pids=(TARGET_PID,),
        saved_volumes={TARGET_PID: 0.5},
        duck_count=0,
        restore_count=0,
        last_error=None,
    )
    with pytest.raises(FrozenInstanceError):
        stats.is_ducked = True  # type: ignore[misc]


# ------------------------------------------------- engine → ducker integration


def test_playback_engine_drives_ducking_end_to_end() -> None:
    backend = _FakeBackend({TARGET_PID: 0.65})
    ducker = _controller(backend, duck_ramp_ms=0.0, restore_ramp_ms=0.0)
    ducker.start()

    created: list[_FakeOutputStream] = []

    def factory(**kwargs: Any) -> _FakeOutputStream:
        stream = _FakeOutputStream(**kwargs)
        created.append(stream)
        return stream

    engine = HeadphoneOutputEngine(
        device_info_fn=lambda device: {
            "default_samplerate": 48000.0,
            "max_output_channels": 2,
        },
        stream_factory=factory,
        idle_debounce_ms=30.0,
    )
    engine.start()
    engine.set_playback_state_callback(ducker.on_speaking_changed)
    stream = created[0]

    try:
        engine.enqueue(np.full(2400, 0.2, dtype=np.float32), sample_rate_hz=48000)
        assert _wait_until(lambda: backend.volumes[TARGET_PID] == pytest.approx(0.13))
        assert ducker.is_ducked is True

        deadline = time.monotonic() + 3.0
        while ducker.is_ducked and time.monotonic() < deadline:
            stream.callback(np.zeros((1024, 1), dtype=np.float32), 1024, None, None)
            time.sleep(0.01)

        assert _wait_until(lambda: backend.volumes[TARGET_PID] == pytest.approx(0.65))
        assert ducker.is_ducked is False
        assert ducker.stats().duck_count == 1
    finally:
        engine.stop()
        ducker.stop()

    assert not any(t.name == "playback-state-notifier" for t in threading.enumerate())
    assert not any(t.name == ducking.WORKER_THREAD_NAME for t in threading.enumerate())


# --------------------------------------------------------------- live Windows


@LIVE
def test_live_pycaw_backend_is_com_safe_and_non_destructive() -> None:
    backend = PycawVolumeBackend()
    result: dict[str, Any] = {}

    def probe() -> None:
        import comtypes

        comtypes.CoInitialize()
        try:
            result["own"] = backend.get_volumes({os.getpid()})
            result["unknown"] = backend.set_volume(2_000_000_000, 0.5)
            result["empty"] = backend.get_volumes(set())
        finally:
            comtypes.CoUninitialize()

    thread = threading.Thread(target=probe, name="ducking-live-probe")
    thread.start()
    thread.join(10.0)

    assert thread.is_alive() is False
    assert result["unknown"] is False
    assert result["empty"] == {}
    assert all(0.0 <= level <= 1.0 for level in result["own"].values())


@LIVE
def test_live_controller_owns_com_worker_and_stops_clean() -> None:
    controller = AutoDuckingController(target_pid=None, ducking_level=0.2)
    _CREATED.append(controller)
    controller.start()

    assert any(t.name == ducking.WORKER_THREAD_NAME for t in threading.enumerate())
    controller.on_speaking_changed(True)  # no target: nothing may be ducked
    assert controller.wait_until_settled(1.0)
    assert controller.stats().saved_volumes == {}

    controller.stop()

    assert not any(t.name == ducking.WORKER_THREAD_NAME for t in threading.enumerate())
    assert controller.stats().running is False
