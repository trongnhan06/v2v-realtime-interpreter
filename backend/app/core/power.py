"""Win32 power-state queries and P-core / Modern-Standby guards (``ADR-007``).

On a laptop the RTX 3050 drops from ``60 W`` to ``30 W`` the moment the charger
is unplugged, and Windows 11 additionally pushes background threads onto the
E-cores and can let the CPU/PCIe links enter deep sleep between utterances.
``P8-T02`` therefore needs three cheap Win32 primitives behind one small module:

* :func:`query_power_status` -- one ``GetSystemPowerStatus`` call (``~0.01 ms``,
  no WMI, no subprocess) that tells the Sidecar whether the machine is on AC,
  how much battery is left and whether Battery Saver is active.
* :func:`resolve_runtime_power_profile` -- turns the frozen ``auto | ac |
  battery`` setting into the concrete ``ac | battery`` profile that selects the
  ASR tier.
* :func:`disable_process_eco_qos` -- opts this process out of Windows
  ``ProcessPowerThrottling`` (EcoQoS) so the CPU TTS/VAD threads keep running on
  Intel P-cores even while the laptop is on battery.
* :func:`acquire_meeting_execution_state` /
  :func:`release_meeting_execution_state` -- keep the system awake
  (``ES_SYSTEM_REQUIRED``) for the duration of a meeting and restore the default
  idle behaviour on stop.

Every function is total: on a non-Windows host, or when a Win32 call fails, the
safe fallback is a no-op that reports ``False`` instead of raising, so importing
the Sidecar and running the tests never depends on the host OS.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import logging
import os
import struct
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

PowerProfile = Literal["ac", "battery"]
#: ``ADR-009`` hardware-elastic ladder: AC GPU, battery GPU and zero-GPU CPU edge.
ComputeTier = Literal["gpu_ac", "gpu_battery", "cpu_edge"]

_CONFIGURED_PROFILES: Final[frozenset[str]] = frozenset({"auto", "ac", "battery"})

_ACLINE_ONLINE: Final[int] = 1
_BATTERY_FLAG_NO_SYSTEM_BATTERY: Final[int] = 128
_UNKNOWN_BYTE: Final[int] = 255
_BATTERY_SAVER_ON: Final[int] = 1

_PROCESS_POWER_THROTTLING_CLASS: Final[int] = 4
_PROCESS_POWER_THROTTLING_CURRENT_VERSION: Final[int] = 1
_PROCESS_POWER_THROTTLING_EXECUTION_SPEED: Final[int] = 0x00000001

_ES_SYSTEM_REQUIRED: Final[int] = 0x00000001
_ES_CONTINUOUS: Final[int] = 0x80000000

_RELATION_PROCESSOR_CORE: Final[int] = 0
_P_CORE_MIN: Final[int] = 2
_P_CORE_MAX: Final[int] = 16
_CPU_EDGE_VRAM_MAX_MB: Final[float] = 2500.0
_GPU_AC_VRAM_MIN_MB: Final[float] = 4500.0
_DEVICE_PREFERENCES: Final[frozenset[str]] = frozenset({"auto", "cuda", "cpu"})


@dataclass(frozen=True, slots=True)
class PowerStatus:
    """Immutable snapshot of the Windows power state."""

    on_ac_power: bool
    battery_percent: int | None
    power_saver: bool


class _SystemPowerStatus(ctypes.Structure):
    """``SYSTEM_POWER_STATUS`` from ``winbase.h`` (64-bit safe, 12 bytes)."""

    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class _ProcessPowerThrottlingState(ctypes.Structure):
    """``PROCESS_POWER_THROTTLING_STATE`` (``Version`` 1 layout)."""

    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("ControlMask", ctypes.c_ulong),
        ("StateMask", ctypes.c_ulong),
    ]


def _is_windows() -> bool:
    return sys.platform == "win32"


def query_power_status() -> PowerStatus:
    """Return the current AC/battery state, falling back to ``AC`` on failure."""
    if not _is_windows():
        return PowerStatus(on_ac_power=True, battery_percent=None, power_saver=False)
    try:
        status = _SystemPowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            raise OSError(ctypes.get_last_error(), "GetSystemPowerStatus failed")
    except (AttributeError, OSError, ValueError):
        _LOGGER.debug("GetSystemPowerStatus unavailable; assuming AC power", exc_info=True)
        return PowerStatus(on_ac_power=True, battery_percent=None, power_saver=False)

    battery_flag = int(status.BatteryFlag)
    if battery_flag == _UNKNOWN_BYTE or battery_flag & _BATTERY_FLAG_NO_SYSTEM_BATTERY:
        battery_percent: int | None = None
    elif 0 <= int(status.BatteryLifePercent) <= 100:
        battery_percent = int(status.BatteryLifePercent)
    else:
        battery_percent = None

    return PowerStatus(
        on_ac_power=int(status.ACLineStatus) == _ACLINE_ONLINE,
        battery_percent=battery_percent,
        power_saver=int(status.SystemStatusFlag) == _BATTERY_SAVER_ON,
    )


def resolve_runtime_power_profile(
    configured: str = "auto",
    *,
    power_status: PowerStatus | None = None,
) -> PowerProfile:
    """Resolve ``auto | ac | battery`` into the concrete ``ac | battery`` tier."""
    value = str(configured).strip().lower()
    if value not in _CONFIGURED_PROFILES:
        raise ValueError(
            f"power_profile must be one of {sorted(_CONFIGURED_PROFILES)}, got {configured!r}"
        )
    if value != "auto":
        return cast(PowerProfile, value)
    status = query_power_status() if power_status is None else power_status
    return "ac" if status.on_ac_power else "battery"


def _query_win32_p_core_count() -> int | None:
    """Count the highest-:class:`EfficiencyClass` physical cores via Win32.

    ``GetLogicalProcessorInformationEx(RelationProcessorCore, ...)`` returns one
    record per physical core. Intel hybrid CPUs assign a higher ``EfficiencyClass``
    to P-cores than to E-cores, so counting the records that share the maximum
    class yields the P-core count. Returns ``None`` whenever the probe is
    unavailable or malformed, so the caller can fall back safely.
    """
    if not _is_windows():
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        query = kernel32.GetLogicalProcessorInformationEx
        query.argtypes = [
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        query.restype = ctypes.c_int
        length = ctypes.c_uint32(0)
        query(_RELATION_PROCESSOR_CORE, None, ctypes.byref(length))
        if length.value <= 0:
            return None
        buffer = ctypes.create_string_buffer(length.value)
        if not query(_RELATION_PROCESSOR_CORE, buffer, ctypes.byref(length)):
            return None
        raw = bytes(buffer)[: length.value]
        efficiency_counts: dict[int, int] = {}
        offset = 0
        while offset + 8 <= len(raw):
            relationship, entry_size = struct.unpack_from("<II", raw, offset)
            if entry_size < 8 or offset + entry_size > len(raw):
                break
            if relationship == _RELATION_PROCESSOR_CORE and offset + 10 <= len(raw):
                efficiency = raw[offset + 9]
                efficiency_counts[efficiency] = efficiency_counts.get(efficiency, 0) + 1
            offset += entry_size
        if not efficiency_counts:
            return None
        return efficiency_counts[max(efficiency_counts)]
    except (AttributeError, OSError, ValueError, struct.error):
        _LOGGER.debug("GetLogicalProcessorInformationEx unavailable", exc_info=True)
        return None


def _fallback_physical_core_count() -> int:
    """Best-effort physical-core estimate when the Win32 hybrid probe fails."""
    try:
        import psutil

        physical = psutil.cpu_count(logical=False)
    except Exception:  # pragma: no cover - psutil is a hard dependency but stay total
        physical = None
    if not physical:
        physical = (os.cpu_count() or 4) // 2
    return int(physical)


def detect_p_core_count() -> int:
    """Return the physical performance-core count, clamped to ``[2, 16]``.

    Never raises: non-Windows hosts, blocked Win32 calls and exotic topologies
    all degrade to :func:`_fallback_physical_core_count`.
    """
    detected = _query_win32_p_core_count()
    if detected is None:
        detected = _fallback_physical_core_count()
    return max(_P_CORE_MIN, min(_P_CORE_MAX, int(detected)))


def detect_cuda_device_count() -> int:
    """Return the number of usable CUDA devices, or ``0`` when CUDA is unavailable."""
    try:
        import ctranslate2

        count = int(ctranslate2.get_cuda_device_count())
    except Exception:
        _LOGGER.debug("ctranslate2 CUDA probe failed; assuming zero devices", exc_info=True)
        return 0
    return max(count, 0)


def detect_hardware_tier(
    *,
    power_profile: str = "auto",
    device_preference: str = "auto",
    power_status: PowerStatus | None = None,
    cuda_device_count: int | None = None,
    vram_total_mb: float | None = None,
) -> ComputeTier:
    """Resolve the ``ADR-009`` ``gpu_ac`` / ``gpu_battery`` / ``cpu_edge`` tier."""
    preference = str(device_preference).strip().lower()
    if preference not in _DEVICE_PREFERENCES:
        raise ValueError(
            f"device_preference must be one of {sorted(_DEVICE_PREFERENCES)}, "
            f"got {device_preference!r}"
        )
    if preference == "cpu":
        return "cpu_edge"

    cuda_count = (
        detect_cuda_device_count() if cuda_device_count is None else int(cuda_device_count)
    )
    if cuda_count <= 0:
        return "cpu_edge"
    if vram_total_mb is not None and vram_total_mb < _CPU_EDGE_VRAM_MAX_MB:
        return "cpu_edge"

    profile = resolve_runtime_power_profile(power_profile, power_status=power_status)
    if profile == "battery" or (
        vram_total_mb is not None and vram_total_mb < _GPU_AC_VRAM_MIN_MB
    ):
        return "gpu_battery"
    return "gpu_ac"


class PowerProfileWatcher:
    """Poll the live AC/battery state and notify on stable profile transitions.

    ``AC -> Battery`` switches immediately (every second on battery costs
    latency), while ``Battery -> AC`` waits ``ac_hysteresis_s`` so a briefly
    seated/removed charger plug can never flap the ASR model load. The callback
    may be synchronous or a coroutine function; failures are logged and never
    kill the polling loop.
    """

    def __init__(
        self,
        initial_profile: PowerProfile,
        on_change: Callable[[PowerProfile], Any],
        *,
        poll_interval_s: float = 2.0,
        ac_hysteresis_s: float = 5.0,
        query_fn: Callable[[], PowerStatus] = query_power_status,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if initial_profile not in ("ac", "battery"):
            raise ValueError(f"initial_profile must be 'ac' or 'battery', got {initial_profile!r}")
        if poll_interval_s <= 0.0:
            raise ValueError(f"poll_interval_s must be positive, got {poll_interval_s!r}")
        if ac_hysteresis_s < 0.0:
            raise ValueError(f"ac_hysteresis_s must not be negative, got {ac_hysteresis_s!r}")
        self._current: PowerProfile = initial_profile
        self._on_change = on_change
        self._poll_interval_s = float(poll_interval_s)
        self._ac_hysteresis_s = float(ac_hysteresis_s)
        self._query_fn = query_fn
        self._clock = clock
        self._ac_since: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._callback_tasks: set[asyncio.Task[Any]] = set()
        self._stop_event = asyncio.Event()

    @property
    def current_profile(self) -> PowerProfile:
        """The last profile this watcher confirmed."""
        return self._current

    @property
    def is_running(self) -> bool:
        """Whether :meth:`start` launched a live polling task."""
        task = self._task
        return task is not None and not task.done()

    def poll_once(self) -> PowerProfile | None:
        """Apply one poll; return the new profile when a transition fired."""
        try:
            status = self._query_fn()
        except Exception:
            _LOGGER.exception("power-status query failed; keeping profile %s", self._current)
            return None
        observed: PowerProfile = "ac" if status.on_ac_power else "battery"
        now = self._clock()

        if self._current == "ac" and observed == "battery":
            self._current = "battery"
            self._ac_since = None
            self._dispatch("battery")
            return "battery"

        if self._current == "battery" and observed == "ac":
            if self._ac_since is None:
                self._ac_since = now
            elif now - self._ac_since >= self._ac_hysteresis_s:
                self._current = "ac"
                self._ac_since = None
                self._dispatch("ac")
                return "ac"
            return None

        if observed == "battery":
            self._ac_since = None
        return None

    def _dispatch(self, profile: PowerProfile) -> None:
        try:
            result = self._on_change(profile)
        except Exception:
            _LOGGER.exception("power-profile callback failed for %s", profile)
            return
        if not inspect.isawaitable(result):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if inspect.iscoroutine(result):
                result.close()
            _LOGGER.debug("async power-profile callback ignored outside an event loop")
            return
        callback_task = loop.create_task(self._await_callback(cast(Awaitable[Any], result)))
        self._callback_tasks.add(callback_task)
        callback_task.add_done_callback(self._callback_tasks.discard)

    @staticmethod
    async def _await_callback(awaitable: Awaitable[Any]) -> None:
        try:
            await awaitable
        except Exception:
            _LOGGER.exception("async power-profile callback failed")

    async def run(self) -> None:
        """Poll every ``poll_interval_s`` until :meth:`stop` is called."""
        self._stop_event = asyncio.Event()
        while not self._stop_event.is_set():
            self.poll_once()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval_s)

    def start(self) -> asyncio.Task[None]:
        """Start (or restart) the background polling task."""
        if self.is_running:
            assert self._task is not None
            return self._task
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self.run(), name="power-profile-watcher")
        return self._task

    async def stop(self) -> None:
        """Cancel the background task and any in-flight callback; safe to call twice."""
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        pending = list(self._callback_tasks)
        self._callback_tasks.clear()
        for callback_task in pending:
            callback_task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def disable_process_eco_qos() -> bool:
    """Opt this process out of EcoQoS so its threads stay on P-cores on battery.

    Windows 11 throttles the execution speed of processes it considers
    background work (``ProcessPowerThrottling`` class ``4``). Clearing the
    ``PROCESS_POWER_THROTTLING_EXECUTION_SPEED`` control bit keeps Piper TTS,
    Silero VAD and the Python Sidecar at full clock while the laptop is
    unplugged. The call is idempotent and returns ``False`` when unsupported.
    """
    if not _is_windows():
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        process = ctypes.c_void_p(kernel32.GetCurrentProcess())
        state = _ProcessPowerThrottlingState(
            Version=_PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            ControlMask=_PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
            StateMask=0,
        )
        applied = kernel32.SetProcessInformation(
            process,
            _PROCESS_POWER_THROTTLING_CLASS,
            ctypes.byref(state),
            ctypes.sizeof(state),
        )
    except (AttributeError, OSError, ValueError):
        _LOGGER.debug("SetProcessInformation unavailable; EcoQoS stays default", exc_info=True)
        return False
    if not applied:
        _LOGGER.debug("EcoQoS opt-out refused (error=%s)", ctypes.get_last_error())
        return False
    _LOGGER.info("EcoQoS execution-speed throttling disabled for this process")
    return True


def _set_thread_execution_state(flags: int) -> bool:
    if not _is_windows():
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint
        previous = kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
    except (AttributeError, OSError, ValueError):
        _LOGGER.debug("SetThreadExecutionState unavailable", exc_info=True)
        return False
    return bool(previous)


def acquire_meeting_execution_state() -> bool:
    """Keep the system awake (``ES_CONTINUOUS | ES_SYSTEM_REQUIRED``) during a meeting."""
    return _set_thread_execution_state(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)


def release_meeting_execution_state() -> bool:
    """Restore the default idle behaviour with a bare ``ES_CONTINUOUS`` flag."""
    return _set_thread_execution_state(_ES_CONTINUOUS)


__all__ = [
    "ComputeTier",
    "PowerProfile",
    "PowerProfileWatcher",
    "PowerStatus",
    "acquire_meeting_execution_state",
    "detect_cuda_device_count",
    "detect_hardware_tier",
    "detect_p_core_count",
    "disable_process_eco_qos",
    "query_power_status",
    "release_meeting_execution_state",
    "resolve_runtime_power_profile",
]
