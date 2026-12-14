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

import ctypes
import logging
import sys
from dataclasses import dataclass
from typing import Final, Literal, cast

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

PowerProfile = Literal["ac", "battery"]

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
    "PowerProfile",
    "PowerStatus",
    "acquire_meeting_execution_state",
    "disable_process_eco_qos",
    "query_power_status",
    "release_meeting_execution_state",
    "resolve_runtime_power_profile",
]
