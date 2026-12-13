"""``pycaw`` per-application auto-ducking for the TTS playback path.

While translated speech plays through the headphones, the meeting application
(Zoom / Teams / Chrome / Edge) must get quieter — but the user's own mixer
levels must never be left altered. This module therefore provides:

* :class:`PycawVolumeBackend` — thin, COM-safe wrapper over
  ``AudioUtilities.GetAllSessions()`` volume interfaces.
* :func:`compute_ramp_steps` / :func:`resolve_process_tree_pids` — pure helpers
  for smooth volume ramps and process-tree expansion.
* :class:`AutoDuckingController` — owns a dedicated **STA COM worker thread**
  (``ducking-com-worker``) plus an interruptible ramp engine, a write-once
  baseline snapshot (``saved_volumes``), and three independent restore paths
  (``__exit__``, ``stop()``, ``atexit``) so a crash can never leave a meeting
  app muted.

The controller is non-blocking when driven from
:meth:`app.audio.playback.HeadphoneOutputEngine.set_playback_state_callback`:
``on_speaking_changed`` only bumps a generation counter and notifies the worker,
so COM calls never run on the ``playback-state-notifier`` thread.
"""

from __future__ import annotations

import atexit
import logging
import os
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Final, Protocol

import psutil

_LOGGER = logging.getLogger(__name__)

DUCKING_LEVEL_MIN: Final[float] = 0.05
DUCKING_LEVEL_MAX: Final[float] = 1.0
DEFAULT_DUCKING_LEVEL: Final[float] = 0.20
DEFAULT_DUCK_RAMP_MS: Final[float] = 80.0
DEFAULT_RESTORE_RAMP_MS: Final[float] = 220.0
DEFAULT_RAMP_STEP_MS: Final[float] = 16.0

MIN_DUCKABLE_PID: Final[int] = 4
WORKER_THREAD_NAME: Final[str] = "ducking-com-worker"

_WORKER_JOIN_TIMEOUT_S: Final[float] = 2.5
_WORKER_POLL_SECONDS: Final[float] = 0.25
_SETTLE_POLL_SECONDS: Final[float] = 0.002
_SETTLE_TIMEOUT_S: Final[float] = 2.0
_LEVEL_EPSILON: Final[float] = 1e-4

VolumeFn = Callable[[float], None]


def _clamp_level(value: float) -> float:
    """Clamp a mixer level into ``[0.0, 1.0]``."""
    return min(max(float(value), 0.0), 1.0)


def compute_ramp_steps(
    start: float,
    end: float,
    duration_ms: float,
    step_ms: float = DEFAULT_RAMP_STEP_MS,
) -> list[float]:
    """Return the linear intermediate levels from ``start`` to exactly ``end``.

    The list never contains ``start`` (the caller is already there) and always
    ends with ``clamp(end)`` so the final mixer write is exact. A non-positive
    duration or a negligible delta collapses to a single step.
    """
    if step_ms <= 0.0:
        raise ValueError(f"step_ms must be > 0, got {step_ms}")
    start_clamped = _clamp_level(start)
    end_clamped = _clamp_level(end)
    if duration_ms <= 0.0 or abs(end_clamped - start_clamped) < _LEVEL_EPSILON:
        return [end_clamped]

    steps = max(1, round(duration_ms / step_ms))
    values = [
        _clamp_level(start_clamped + (end_clamped - start_clamped) * index / steps)
        for index in range(1, steps + 1)
    ]
    values[-1] = end_clamped
    return values


def resolve_process_tree_pids(target_pid: int, *, self_pid: int | None = None) -> set[int]:
    """Expand ``target_pid`` into its process tree, excluding system/own PIDs.

    Meeting apps spawn renderer/helper children that own their own audio
    sessions, so ducking only the root PID would leak audio. Any ``psutil``
    failure degrades to the bare ``{target_pid}`` set.
    """
    own_pid = os.getpid() if self_pid is None else int(self_pid)
    pid = int(target_pid)
    if pid <= MIN_DUCKABLE_PID or pid == own_pid:
        return set()

    resolved: set[int] = {pid}
    try:
        for child in psutil.Process(pid).children(recursive=True):
            child_pid = int(child.pid)
            if child_pid > MIN_DUCKABLE_PID and child_pid != own_pid:
                resolved.add(child_pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess) as exc:
        _LOGGER.debug("Process tree for PID %s is unavailable: %s", pid, exc)
    resolved.discard(own_pid)
    return resolved


@dataclass(frozen=True, slots=True)
class DuckingStats:
    """Snapshot of one auto-ducking controller's configuration and counters."""

    running: bool
    enabled: bool
    is_ducked: bool
    target_pid: int | None
    ducking_level: float
    tracked_pids: tuple[int, ...]
    saved_volumes: dict[int, float]
    duck_count: int
    restore_count: int
    last_error: str | None


class VolumeSessionBackend(Protocol):
    """Per-PID mixer volume access; implementations must be COM-thread aware."""

    def get_volumes(self, pids: set[int]) -> dict[int, float]: ...

    def set_volume(self, pid: int, level: float) -> bool: ...


class PycawVolumeBackend:
    """Windows per-application volume through ``pycaw``.

    Every method is exception-safe: a vanished session or a ``COMError`` is
    logged and skipped so the ``ducking-com-worker`` thread never dies. Volume
    interfaces are cached per PID so a 5-step ramp costs **one** session
    enumeration instead of five (~45 ms each on this workstation). The cache is
    bound to the COM thread that filled it and is dropped automatically when the
    backend is used from another apartment (e.g. the ``atexit`` restore path).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[int, list[Any]] = {}
        self._cache_thread: int | None = None

    def get_volumes(self, pids: set[int]) -> dict[int, float]:
        volumes: dict[int, float] = {}
        if not pids:
            return volumes
        self._refresh_cache()
        with self._lock:
            snapshot = {pid: list(items) for pid, items in self._cache.items()}
        for pid in sorted(pids):
            for volume in snapshot.get(pid, ()):
                try:
                    volumes[pid] = _clamp_level(volume.GetMasterVolume())
                except Exception as exc:  # COMError / device removed
                    _LOGGER.warning("Reading volume for PID %s failed: %s", pid, exc)
        return volumes

    def set_volume(self, pid: int, level: float) -> bool:
        clamped = _clamp_level(level)
        if self._write_all(self._interfaces(pid), clamped):
            return True
        # A cached interface can die when the app restarts its audio session.
        self._drop_pid(pid)
        return self._write_all(self._interfaces(pid), clamped)

    def _interfaces(self, pid: int) -> list[Any]:
        thread_id = threading.get_ident()
        with self._lock:
            if self._cache_thread != thread_id:
                self._cache.clear()
                self._cache_thread = thread_id
            cached = self._cache.get(pid)
        if cached is None:
            self._refresh_cache()
            with self._lock:
                cached = self._cache.get(pid)
        return list(cached or ())

    def _refresh_cache(self) -> None:
        grouped: dict[int, list[Any]] = {}
        for pid, volume in self._sessions():
            grouped.setdefault(pid, []).append(volume)
        with self._lock:
            self._cache = grouped
            self._cache_thread = threading.get_ident()

    def _drop_pid(self, pid: int) -> None:
        with self._lock:
            self._cache.pop(pid, None)

    def _write_all(self, interfaces: list[Any], level: float) -> bool:
        updated = False
        for volume in interfaces:
            try:
                volume.SetMasterVolume(level, None)
                updated = True
            except Exception as exc:  # COMError / session closed mid-ramp
                _LOGGER.warning("Setting volume failed: %s", exc)
        return updated

    @staticmethod
    def _sessions() -> list[tuple[int, Any]]:
        try:
            from pycaw.pycaw import AudioUtilities

            sessions = AudioUtilities.GetAllSessions()
        except Exception as exc:
            _LOGGER.debug("pycaw session enumeration unavailable: %s", exc)
            return []

        found: list[tuple[int, Any]] = []
        for session in sessions:
            process = getattr(session, "Process", None)
            pid = getattr(process, "pid", None)
            volume = getattr(session, "SimpleAudioVolume", None)
            if isinstance(pid, int) and volume is not None:
                found.append((pid, volume))
        return found


def _atexit_restore(ref: weakref.ReferenceType[AutoDuckingController]) -> None:
    """Restore every ducked app when the interpreter exits, even on crash."""
    controller = ref()
    if controller is None:
        return
    try:
        controller.restore_now()
    except Exception as exc:
        _LOGGER.warning("atexit ducking restore failed: %s", exc)


class AutoDuckingController:
    """Duck the meeting app's volume while TTS speaks, then restore it exactly.

    The public API is non-blocking; all COM work happens on
    ``ducking-com-worker``. Volume baselines are captured once per PID and never
    overwritten, so repeated ducking cycles and live ``ducking_level`` changes
    always restore the user's original mixer position.
    """

    def __init__(
        self,
        *,
        target_pid: int | None = None,
        enabled: bool = True,
        ducking_level: float = DEFAULT_DUCKING_LEVEL,
        duck_ramp_ms: float = DEFAULT_DUCK_RAMP_MS,
        restore_ramp_ms: float = DEFAULT_RESTORE_RAMP_MS,
        ramp_step_ms: float = DEFAULT_RAMP_STEP_MS,
        on_state_change: Callable[[DuckingStats], None] | None = None,
        backend: VolumeSessionBackend | None = None,
        pid_resolver: Callable[[int], set[int]] | None = None,
        self_pid: int | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if not DUCKING_LEVEL_MIN <= ducking_level <= DUCKING_LEVEL_MAX:
            raise ValueError(
                f"ducking_level must be in [{DUCKING_LEVEL_MIN}, {DUCKING_LEVEL_MAX}], "
                f"got {ducking_level}"
            )
        if duck_ramp_ms < 0.0:
            raise ValueError(f"duck_ramp_ms must be >= 0, got {duck_ramp_ms}")
        if restore_ramp_ms < 0.0:
            raise ValueError(f"restore_ramp_ms must be >= 0, got {restore_ramp_ms}")
        if ramp_step_ms <= 0.0:
            raise ValueError(f"ramp_step_ms must be > 0, got {ramp_step_ms}")

        own_pid = os.getpid() if self_pid is None else int(self_pid)
        if target_pid is not None and (target_pid <= MIN_DUCKABLE_PID or target_pid == own_pid):
            raise ValueError("Cannot duck own Sidecar PID or system PID")

        self._self_pid = own_pid
        self._target_pid = target_pid
        self._enabled = bool(enabled)
        self._ducking_level = float(ducking_level)
        self._duck_ramp_ms = float(duck_ramp_ms)
        self._restore_ramp_ms = float(restore_ramp_ms)
        self._ramp_step_ms = float(ramp_step_ms)
        self._on_state_change = on_state_change
        self._owns_com = backend is None
        self._backend: VolumeSessionBackend = backend or PycawVolumeBackend()
        self._pid_resolver = pid_resolver
        self._sleep = sleep_fn or time.sleep

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._worker: threading.Thread | None = None
        self._running = False
        self._stop_requested = False
        self._atexit_hook: Callable[[], None] | None = None

        self._speaking = False
        self._desired_ducked = False
        self._generation = 0
        self._handled_generation = 0
        self._ramping = False
        self._immediate_restore = False

        self._saved_volumes: dict[int, float] = {}
        self._tracked_pids: tuple[int, ...] = ()
        self._is_ducked = False
        self._duck_count = 0
        self._restore_count = 0
        self._last_error: str | None = None

    # ----------------------------------------------------------- lifecycle

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def is_ducked(self) -> bool:
        with self._lock:
            return self._is_ducked

    def start(self) -> None:
        """Launch the STA COM worker thread and register the exit guard."""
        with self._cond:
            if self._running:
                return
            self._stop_requested = False
            thread = threading.Thread(
                target=self._worker_loop,
                name=WORKER_THREAD_NAME,
                daemon=True,
            )
            self._worker = thread
            self._running = True
            if self._atexit_hook is None:
                hook = partial(_atexit_restore, weakref.ref(self))
                self._atexit_hook = hook
                atexit.register(hook)
            self._cond.notify_all()
        thread.start()

    def stop(self) -> None:
        """Restore every ducked app, join the worker and unregister ``atexit``."""
        with self._cond:
            thread = self._worker
            self._stop_requested = True
            self._desired_ducked = False
            self._speaking = False
            self._generation += 1
            self._cond.notify_all()

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_WORKER_JOIN_TIMEOUT_S)

        if self._has_saved_volumes():
            self._restore_inline(initialize_com=True)
        self._unregister_atexit()

        with self._cond:
            self._worker = None
            self._running = False
            self._is_ducked = False
            self._tracked_pids = ()
            self._stop_requested = False
            self._handled_generation = self._generation
            stats = self._stats_locked()
        self._emit(stats)

    def __enter__(self) -> AutoDuckingController:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        self.stop()
        return False

    # ------------------------------------------------------- public controls

    def on_speaking_changed(self, is_speaking: bool) -> None:
        """Non-blocking hook for ``HeadphoneOutputEngine`` state transitions."""
        with self._cond:
            self._speaking = bool(is_speaking)
            self._refresh_desired_locked()

    def set_enabled(self, enabled: bool) -> None:
        """Enable/disable ducking; disabling mid-speech restores smoothly."""
        with self._cond:
            self._enabled = bool(enabled)
            self._refresh_desired_locked()

    def set_ducking_level(self, level: float) -> None:
        """Change the ducking ratio without touching the saved baselines."""
        if not DUCKING_LEVEL_MIN <= level <= DUCKING_LEVEL_MAX:
            raise ValueError(
                f"ducking_level must be in [{DUCKING_LEVEL_MIN}, {DUCKING_LEVEL_MAX}], "
                f"got {level}"
            )
        with self._cond:
            changed = abs(float(level) - self._ducking_level) > _LEVEL_EPSILON
            self._ducking_level = float(level)
            if changed and self._desired_ducked:
                self._generation += 1
                self._cond.notify_all()

    def set_target_pid(self, pid: int | None) -> None:
        """Re-target ducking, retiring the previous target's baseline first."""
        if pid is not None and (pid <= MIN_DUCKABLE_PID or pid == self._self_pid):
            raise ValueError("Cannot duck own Sidecar PID or system PID")
        with self._lock:
            if pid == self._target_pid:
                return
            had_saved = bool(self._saved_volumes)
        if had_saved:
            self.restore_now()
        with self._cond:
            self._target_pid = pid
            self._tracked_pids = ()
            self._refresh_desired_locked()

    def restore_now(self) -> int:
        """Restore every saved baseline immediately; return how many PIDs were fixed."""
        with self._lock:
            pending = len(self._saved_volumes)
        if pending == 0:
            return 0

        if self._running:
            with self._cond:
                self._desired_ducked = False
                self._immediate_restore = True
                self._generation += 1
                self._cond.notify_all()
            self.wait_until_settled(_SETTLE_TIMEOUT_S)
            if not self._has_saved_volumes():
                return pending

        self._restore_inline(initialize_com=True)
        return max(0, pending - self._saved_count())

    def wait_until_settled(self, timeout_s: float = 2.0) -> bool:
        """Block until the worker finished the latest duck/restore request."""
        if timeout_s < 0.0:
            raise ValueError(f"timeout_s must be >= 0, got {timeout_s}")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._cond:
                if self._generation == self._handled_generation and not self._ramping:
                    return True
            time.sleep(_SETTLE_POLL_SECONDS)
        with self._cond:
            return self._generation == self._handled_generation and not self._ramping

    def stats(self) -> DuckingStats:
        with self._lock:
            return self._stats_locked()

    # ---------------------------------------------------------- STA worker

    def _worker_loop(self) -> None:
        com_ready = self._com_initialize() if self._owns_com else False
        try:
            while True:
                with self._cond:
                    while (
                        not self._stop_requested
                        and self._generation == self._handled_generation
                    ):
                        self._cond.wait(timeout=_WORKER_POLL_SECONDS)
                    if self._stop_requested:
                        break
                    generation = self._generation
                    desired = self._desired_ducked
                    self._ramping = True

                if desired:
                    self._duck(generation)
                else:
                    self._restore(generation)

                with self._cond:
                    self._ramping = False
                    if self._generation == generation:
                        self._handled_generation = generation
                    self._cond.notify_all()
        except Exception as exc:  # keep the crash-safe restore path reachable
            self._record_error(f"Ducking worker crashed: {exc}")
        finally:
            self._restore_inline(initialize_com=False)
            if com_ready:
                self._com_uninitialize()

    def _duck(self, generation: int) -> None:
        with self._lock:
            target = self._target_pid
            level = self._ducking_level
            resolver = self._pid_resolver
        if target is None:
            return

        pids = resolver(target) if resolver is not None else resolve_process_tree_pids(
            target, self_pid=self._self_pid
        )
        pids = {
            pid
            for pid in (pids or {target})
            if pid > MIN_DUCKABLE_PID and pid != self._self_pid
        }
        if not pids:
            return

        with self._cond:
            if generation != self._generation or self._stop_requested:
                return
            self._tracked_pids = tuple(sorted(pids))

        current = self._backend.get_volumes(pids)

        with self._cond:
            if generation != self._generation or self._stop_requested:
                return
            for pid, volume in current.items():
                self._saved_volumes.setdefault(pid, _clamp_level(volume))
            saved = dict(self._saved_volumes)
            starts = {pid: _clamp_level(current[pid]) for pid in current}
            targets = {
                pid: _clamp_level(saved[pid] * level) for pid in current if pid in saved
            }

        if targets:
            plans = {
                pid: compute_ramp_steps(
                    starts[pid], targets[pid], self._duck_ramp_ms, self._ramp_step_ms
                )
                for pid in targets
            }
            if not self._apply_plans(generation, plans):
                with self._lock:
                    if generation == self._generation and not self._stop_requested:
                        self._last_error = "Ducking ramp aborted by a rejected volume write"
                return

        with self._cond:
            if generation != self._generation or self._stop_requested:
                return
            self._is_ducked = True
            self._duck_count += 1
            stats = self._stats_locked()
        self._emit(stats)

    def _restore(self, generation: int) -> None:
        with self._lock:
            saved = dict(self._saved_volumes)
            immediate = self._immediate_restore
        if not saved:
            with self._cond:
                if generation != self._generation:
                    return
                self._immediate_restore = False
                self._is_ducked = False
                stats = self._stats_locked()
            self._emit(stats)
            return

        current = self._backend.get_volumes(set(saved))
        with self._cond:
            if generation != self._generation or self._stop_requested:
                return
            self._immediate_restore = False

        duration_ms = 0.0 if immediate else self._restore_ramp_ms
        plans = {
            pid: compute_ramp_steps(
                _clamp_level(current.get(pid, saved[pid])),
                saved[pid],
                duration_ms,
                self._ramp_step_ms,
            )
            for pid in saved
            if pid in current
        }
        if plans and not self._apply_plans(generation, plans):
            return

        with self._cond:
            if generation != self._generation or self._stop_requested:
                return
            self._saved_volumes.clear()
            self._is_ducked = False
            self._restore_count += 1
            stats = self._stats_locked()
        self._emit(stats)

    def _apply_plans(self, generation: int, plans: dict[int, list[float]]) -> bool:
        """Write ramp steps in lockstep; abort on request change or rejected write."""
        if not plans:
            return True
        longest = max(len(steps) for steps in plans.values())
        step_seconds = self._ramp_step_ms / 1000.0
        for index in range(longest):
            with self._cond:
                if self._stop_requested or generation != self._generation:
                    return False
            for pid, steps in plans.items():
                if not self._backend.set_volume(pid, steps[min(index, len(steps) - 1)]):
                    return False
            if index < longest - 1:
                self._sleep(step_seconds)
        return True

    def _restore_inline(self, *, initialize_com: bool) -> int:
        """Write every saved baseline back with no ramp (crash/stop path)."""
        with self._lock:
            saved = dict(self._saved_volumes)
        if not saved:
            return 0

        com_ready = self._com_initialize() if initialize_com and self._owns_com else False
        restored = 0
        try:
            for pid, level in saved.items():
                try:
                    if self._backend.set_volume(pid, level):
                        restored += 1
                        with self._cond:
                            self._saved_volumes.pop(pid, None)
                except Exception as exc:
                    self._record_error(f"Inline volume restore failed for PID {pid}: {exc}")
        finally:
            if com_ready:
                self._com_uninitialize()

        with self._cond:
            if not self._saved_volumes:
                self._is_ducked = False
                self._restore_count += 1
            stats = self._stats_locked()
        if restored:
            self._emit(stats)
        return restored

    # -------------------------------------------------------------- helpers

    def _refresh_desired_locked(self) -> None:
        desired = self._speaking and self._enabled and self._target_pid is not None
        if desired != self._desired_ducked:
            self._desired_ducked = desired
            self._generation += 1
            self._cond.notify_all()

    def _stats_locked(self) -> DuckingStats:
        return DuckingStats(
            running=self._running,
            enabled=self._enabled,
            is_ducked=self._is_ducked,
            target_pid=self._target_pid,
            ducking_level=self._ducking_level,
            tracked_pids=tuple(self._tracked_pids),
            saved_volumes=dict(self._saved_volumes),
            duck_count=self._duck_count,
            restore_count=self._restore_count,
            last_error=self._last_error,
        )

    def _emit(self, stats: DuckingStats) -> None:
        callback = self._on_state_change
        if callback is None:
            return
        try:
            callback(stats)
        except Exception as exc:
            _LOGGER.debug("on_state_change callback failed: %s", exc)

    def _record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message
        _LOGGER.warning("%s", message)

    def _has_saved_volumes(self) -> bool:
        with self._lock:
            return bool(self._saved_volumes)

    def _saved_count(self) -> int:
        with self._lock:
            return len(self._saved_volumes)

    def _unregister_atexit(self) -> None:
        with self._lock:
            hook = self._atexit_hook
            self._atexit_hook = None
        if hook is not None:
            atexit.unregister(hook)

    @staticmethod
    def _com_initialize() -> bool:
        try:
            import comtypes

            comtypes.CoInitialize()
            return True
        except Exception as exc:  # already initialized on this thread
            _LOGGER.debug("COM init skipped for ducking worker: %s", exc)
            return False

    @staticmethod
    def _com_uninitialize() -> None:
        try:
            import comtypes

            comtypes.CoUninitialize()
        except Exception as exc:
            _LOGGER.debug("COM teardown failed for ducking worker: %s", exc)
