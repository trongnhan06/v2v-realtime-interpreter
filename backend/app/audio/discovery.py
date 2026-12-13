"""Windows audio endpoint and meeting-process discovery for the Sidecar.

Powers ``GET /api/audio/devices`` and ``GET /api/audio/processes``: it lists the
usable WASAPI endpoints (deduplicated from the four Windows host APIs), finds
processes whose audio can be captured through WASAPI per-process loopback and
never offers the Sidecar's own PID, which would create an echo loop.

Every Windows-specific call sits behind an injectable seam so the service stays
unit-testable without touching real devices, and every probe degrades
gracefully (an empty list) instead of crashing the Sidecar.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from app.core.schemas import (
    AudioDeviceDto,
    AudioDevicesResponse,
    AudioProcessDto,
    AudioProcessesResponse,
)

_LOGGER = logging.getLogger(__name__)

MIN_CAPTURABLE_PID: Final[int] = 4
_WASAPI_MARKER: Final[str] = "wasapi"
_AUDIO_SESSION_STATE_ACTIVE: Final[int] = 1

KNOWN_MEETING_APPS: Final[dict[str, str]] = {
    "zoom.exe": "Zoom",
    "ms-teams.exe": "Microsoft Teams",
    "teams.exe": "Microsoft Teams (Classic)",
    "chrome.exe": "Google Chrome",
    "msedge.exe": "Microsoft Edge",
    "firefox.exe": "Mozilla Firefox",
    "brave.exe": "Brave Browser",
    "opera.exe": "Opera",
    "discord.exe": "Discord",
    "slack.exe": "Slack",
    "webexhost.exe": "Cisco Webex",
    "ciscocollabhost.exe": "Cisco Webex",
    "skype.exe": "Skype",
    "zalo.exe": "Zalo",
    "telegram.exe": "Telegram",
    "vlc.exe": "VLC Media Player",
}

EXCLUDED_PROCESS_NAMES: Final[frozenset[str]] = frozenset(
    {
        "system",
        "system idle process",
        "registry",
        "svchost.exe",
        "audiodg.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "smss.exe",
    }
)


def query_active_audio_pids() -> set[int]:
    """Return the PIDs of processes with an *active* WASAPI audio session.

    COM is initialized per call because FastAPI serves requests from a worker
    thread pool, and ``pycaw`` raises ``COMError`` on threads that never called
    ``CoInitialize``. Any failure degrades to an empty set: activity flags are a
    UI hint, never a hard requirement.
    """
    com_initialized = False
    try:
        import comtypes

        comtypes.CoInitialize()
        com_initialized = True
    except Exception as exc:  # COM may already be initialized on this worker thread
        _LOGGER.debug("COM initialization skipped for the audio probe: %s", exc)

    try:
        from pycaw.pycaw import AudioUtilities

        active: set[int] = set()
        for session in AudioUtilities.GetAllSessions():
            process = getattr(session, "Process", None)
            if process is None:
                continue
            pid = getattr(process, "pid", None)
            state = getattr(session, "State", None)
            if (
                isinstance(pid, int)
                and pid > MIN_CAPTURABLE_PID
                and state == _AUDIO_SESSION_STATE_ACTIVE
            ):
                active.add(pid)
        return active
    except Exception as exc:
        _LOGGER.debug("Active WASAPI session probe unavailable (degrading gracefully): %s", exc)
        return set()
    finally:
        if com_initialized:
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception as exc:
                _LOGGER.debug("COM teardown failed for the audio probe: %s", exc)


def _entry_field(entry: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from a mapping-like (``sounddevice`` dict) or object entry."""
    try:
        return entry[key]
    except (KeyError, IndexError, TypeError):
        return getattr(entry, key, default)


def _device_name(device: Any) -> str:
    return str(_entry_field(device, "name", "") or "").strip()


def _device_default_rate(device: Any) -> float:
    try:
        return float(_entry_field(device, "default_samplerate", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _device_channel_count(device: Any, key: str) -> int:
    try:
        return max(int(_entry_field(device, key, 0) or 0), 0)
    except (TypeError, ValueError):
        return 0


def _is_usable_device(device: Any, host_api_index: int) -> bool:
    return (
        _entry_field(device, "hostapi", -1) == host_api_index
        and _device_name(device) != ""
        and _device_default_rate(device) > 0.0
    )


def _default_device_ids(defaults: Any) -> tuple[int, int]:
    """Normalize ``sounddevice.default.device`` into an ``(input, output)`` pair."""
    if isinstance(defaults, (tuple, list)) and len(defaults) >= 2:
        return int(defaults[0]), int(defaults[1])
    if isinstance(defaults, int):
        return defaults, defaults
    return -1, -1


def _sort_device(dto: AudioDeviceDto) -> tuple[int, str, int]:
    return (0 if dto.is_default else 1, dto.name.lower(), dto.id)


def _clean_display_name(name: str) -> str:
    stem = name.lower().removesuffix(".exe").replace("_", " ").replace("-", " ")
    return " ".join(part.capitalize() for part in stem.split()) or name


def _display_name(name_lower: str) -> str:
    known = KNOWN_MEETING_APPS.get(name_lower)
    if known is not None:
        return known
    return _clean_display_name(name_lower)


@dataclass(frozen=True, slots=True)
class _ProcessCandidate:
    pid: int
    ppid: int
    name: str
    name_lower: str


class AudioDiscoveryService:
    """Discover Windows capture/playback endpoints and capturable meeting processes.

    Every collaborator is injectable (``sounddevice`` queries, ``psutil`` process
    iteration, the ``pycaw`` active-session probe and the Sidecar PID) so the
    service can be tested deterministically and stays free of module-level side
    effects.
    """

    def __init__(
        self,
        *,
        device_querier: Callable[[], Sequence[Any]] | None = None,
        hostapi_querier: Callable[[], Sequence[Any]] | None = None,
        default_device_getter: Callable[[], Any] | None = None,
        process_iter_fn: Callable[..., Iterable[Any]] | None = None,
        active_audio_pids_fn: Callable[[], set[int]] | None = None,
        self_pid: int | None = None,
    ) -> None:
        self._device_querier = device_querier or self._query_sounddevice_devices
        self._hostapi_querier = hostapi_querier or self._query_sounddevice_hostapis
        self._default_device_getter = default_device_getter or self._query_sounddevice_default
        self._process_iter_fn = process_iter_fn or self._query_psutil_processes
        self._active_audio_pids_fn = active_audio_pids_fn or query_active_audio_pids
        self._self_pid = os.getpid() if self_pid is None else self_pid

    @staticmethod
    def _query_sounddevice_devices() -> Sequence[Any]:
        import sounddevice

        return sounddevice.query_devices()

    @staticmethod
    def _query_sounddevice_hostapis() -> Sequence[Any]:
        import sounddevice

        return sounddevice.query_hostapis()

    @staticmethod
    def _query_sounddevice_default() -> Any:
        import sounddevice

        return sounddevice.default.device

    @staticmethod
    def _query_psutil_processes(attrs: Sequence[str]) -> Iterable[Any]:
        import psutil

        return psutil.process_iter(attrs)

    def list_devices(self, *, prefer_wasapi: bool = True) -> AudioDevicesResponse:
        """Return the usable input/output endpoints, preferring the WASAPI host API."""
        try:
            devices = list(self._device_querier())
            host_apis = list(self._hostapi_querier())
            defaults = self._default_device_getter()
        except Exception as exc:
            _LOGGER.warning("Audio device enumeration failed (degrading gracefully): %s", exc)
            return AudioDevicesResponse(inputs=[], outputs=[])

        selected = self._select_host_apis(host_apis, devices, prefer_wasapi)
        default_input_id, default_output_id = self._resolve_default_ids(
            host_apis, selected, defaults
        )

        inputs: list[AudioDeviceDto] = []
        outputs: list[AudioDeviceDto] = []
        for index, device in enumerate(devices):
            host_api_index = _entry_field(device, "hostapi", -1)
            if host_api_index not in selected or not _is_usable_device(device, host_api_index):
                continue
            host_api_name = (
                str(_entry_field(host_apis[host_api_index], "name", ""))
                if isinstance(host_api_index, int) and 0 <= host_api_index < len(host_apis)
                else ""
            )
            name = _device_name(device)
            rate = int(round(_device_default_rate(device)))
            input_channels = _device_channel_count(device, "max_input_channels")
            output_channels = _device_channel_count(device, "max_output_channels")
            if input_channels > 0:
                inputs.append(
                    AudioDeviceDto(
                        id=index,
                        name=name,
                        host_api=host_api_name,
                        channels=input_channels,
                        default_sample_rate=rate,
                        is_default=index == default_input_id,
                    )
                )
            if output_channels > 0:
                outputs.append(
                    AudioDeviceDto(
                        id=index,
                        name=name,
                        host_api=host_api_name,
                        channels=output_channels,
                        default_sample_rate=rate,
                        is_default=index == default_output_id,
                    )
                )

        inputs.sort(key=_sort_device)
        outputs.sort(key=_sort_device)
        return AudioDevicesResponse(inputs=inputs, outputs=outputs)

    def list_capturable_processes(
        self, *, include_all_audio_active: bool = True
    ) -> AudioProcessesResponse:
        """Return meeting apps and (optionally) any other audible process.

        Multi-process apps such as Chrome or Teams expose dozens of PIDs; only
        the PIDs with an active audio session are kept (those are the ones
        WASAPI loopback can attach to). When an app is silent, a single root
        process represents it so the UI dropdown stays readable.
        """
        try:
            active_pids = set(self._active_audio_pids_fn() or ())
        except Exception as exc:
            _LOGGER.debug("Active audio probe failed (degrading gracefully): %s", exc)
            active_pids = set()

        try:
            processes = self._process_iter_fn(["pid", "ppid", "name"])
        except Exception as exc:
            _LOGGER.warning("Process enumeration failed (degrading gracefully): %s", exc)
            return AudioProcessesResponse(processes=[])

        groups: dict[str, list[_ProcessCandidate]] = {}
        try:
            for process in processes:
                candidate = self._candidate_from_process(
                    process, active_pids, include_all_audio_active
                )
                if candidate is not None:
                    groups.setdefault(candidate.name_lower, []).append(candidate)
        except Exception as exc:
            _LOGGER.warning("Process enumeration aborted early (degrading gracefully): %s", exc)

        selected: list[_ProcessCandidate] = []
        for group in groups.values():
            active = [candidate for candidate in group if candidate.pid in active_pids]
            if active:
                selected.extend(active)
                continue
            group_pids = {candidate.pid for candidate in group}
            roots = [candidate for candidate in group if candidate.ppid not in group_pids]
            selected.append(min(roots or group, key=lambda candidate: candidate.pid))

        selected.sort(
            key=lambda candidate: (
                0 if candidate.pid in active_pids else 1,
                0 if candidate.name_lower in KNOWN_MEETING_APPS else 1,
                _display_name(candidate.name_lower).lower(),
                candidate.pid,
            )
        )
        return AudioProcessesResponse(
            processes=[
                AudioProcessDto(
                    pid=candidate.pid,
                    name=candidate.name,
                    display_name=_display_name(candidate.name_lower),
                    is_audio_active=candidate.pid in active_pids,
                )
                for candidate in selected
            ]
        )

    def _candidate_from_process(
        self,
        process: Any,
        active_pids: set[int],
        include_all_audio_active: bool,
    ) -> _ProcessCandidate | None:
        info = getattr(process, "info", None)
        if not isinstance(info, Mapping):
            return None
        pid = info.get("pid")
        name = info.get("name")
        if not isinstance(pid, int) or pid <= MIN_CAPTURABLE_PID or pid == self._self_pid:
            return None
        if not isinstance(name, str) or not name.strip():
            return None
        name_lower = name.strip().lower()
        if name_lower in EXCLUDED_PROCESS_NAMES:
            return None
        if name_lower not in KNOWN_MEETING_APPS and not (
            include_all_audio_active and pid in active_pids
        ):
            return None
        ppid = info.get("ppid")
        return _ProcessCandidate(
            pid=pid,
            ppid=ppid if isinstance(ppid, int) else -1,
            name=name.strip(),
            name_lower=name_lower,
        )

    @staticmethod
    def _select_host_apis(
        host_apis: Sequence[Any], devices: Sequence[Any], prefer_wasapi: bool
    ) -> set[int]:
        all_indices = set(range(len(host_apis)))
        if not prefer_wasapi:
            return all_indices
        wasapi_indices = {
            index
            for index, api in enumerate(host_apis)
            if _WASAPI_MARKER in str(_entry_field(api, "name", "")).lower()
        }
        if not wasapi_indices:
            return all_indices
        usable = {
            index
            for index in wasapi_indices
            if any(_is_usable_device(device, index) for device in devices)
        }
        return usable or all_indices

    @staticmethod
    def _resolve_default_ids(
        host_apis: Sequence[Any], selected: set[int], defaults: Any
    ) -> tuple[int, int]:
        for index in sorted(selected):
            api = host_apis[index]
            input_id = _entry_field(api, "default_input_device", -1)
            output_id = _entry_field(api, "default_output_device", -1)
            if (isinstance(input_id, int) and input_id >= 0) or (
                isinstance(output_id, int) and output_id >= 0
            ):
                return (
                    input_id if isinstance(input_id, int) else -1,
                    output_id if isinstance(output_id, int) else -1,
                )
        return _default_device_ids(defaults)
