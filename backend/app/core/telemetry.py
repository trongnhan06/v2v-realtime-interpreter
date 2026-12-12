"""Real hardware telemetry for the Sidecar: NVIDIA VRAM through NVML, CPU / RAM through psutil.

Nothing here is simulated: every snapshot is read from the live driver and the
OS counters. When NVML cannot be initialized, or no NVIDIA GPU is present, the
collector degrades to ``gpu_name="Unavailable"`` with zero VRAM readings and
keeps reporting real CPU / RAM values, so the rest of the Sidecar can still start.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from types import TracebackType
from typing import Final, Self

import psutil

from app.core.schemas import TelemetrySnapshotDto

_NVML_IMPORT_ERROR: str | None = None
try:
    import pynvml
except Exception as _exc:  # nvidia-ml-py raises NVMLError while importing when nvml.dll is missing
    pynvml = None  # type: ignore[assignment]
    _NVML_IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"

_logger: Final[logging.Logger] = logging.getLogger(__name__)

_BYTES_PER_MB: Final[float] = 1024.0 * 1024.0
_BYTES_PER_GB: Final[float] = 1024.0 * 1024.0 * 1024.0
_ROUNDING_DIGITS: Final[int] = 2
_UNAVAILABLE_GPU_NAME: Final[str] = "Unavailable"


def _decode_gpu_name(raw: bytes | str) -> str:
    """Accept both the ``str`` and the legacy ``bytes`` result of ``nvmlDeviceGetName``."""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


class HardwareTelemetryCollector:
    """Reads live GPU / CPU / RAM counters and returns them as :class:`TelemetrySnapshotDto`.

    The collector owns exactly one ``nvmlInit`` / ``nvmlShutdown`` pair: NVML is
    initialized in the constructor and released once by :meth:`close`, which is
    also used by the ``with`` statement. ``close`` is idempotent, so it is safe in
    ``finally`` blocks and signal handlers. All reads are serialized by a lock, so
    one collector can be shared by the telemetry loop and the health endpoint.
    """

    def __init__(self, vram_budget_mb: float, device_index: int = 0) -> None:
        if not vram_budget_mb > 0.0:
            raise ValueError(f"vram_budget_mb must be greater than 0, got {vram_budget_mb!r}")
        if device_index < 0:
            raise ValueError(f"device_index must not be negative, got {device_index}")
        self._vram_budget_mb = float(vram_budget_mb)
        self._device_index = device_index
        self._lock = threading.Lock()
        self._closed = False
        self._nvml_initialized = False
        self._device_handle: object | None = None
        self._device_name = _UNAVAILABLE_GPU_NAME
        # cpu_percent() reports the usage since its previous call, so this priming
        # call makes the first real snapshot a measurement instead of 0.0.
        psutil.cpu_percent(interval=None)
        self._open_nvml()

    def _open_nvml(self) -> None:
        """Initialize NVML and resolve the device handle, degrading on any failure."""
        if pynvml is None:
            self._warn_degraded(_NVML_IMPORT_ERROR or "pynvml is not importable")
            return
        try:
            pynvml.nvmlInit()
        except pynvml.NVMLError as exc:
            self._warn_degraded(f"nvmlInit failed: {exc}")
            return
        self._nvml_initialized = True
        try:
            device_count = pynvml.nvmlDeviceGetCount()
            if self._device_index >= device_count:
                self._warn_degraded(
                    f"NVML reports {device_count} GPU(s); "
                    f"device index {self._device_index} does not exist"
                )
                self._shutdown_nvml()
                return
            self._device_handle = pynvml.nvmlDeviceGetHandleByIndex(self._device_index)
            self._device_name = _decode_gpu_name(pynvml.nvmlDeviceGetName(self._device_handle))
        except pynvml.NVMLError as exc:
            self._device_handle = None
            self._device_name = _UNAVAILABLE_GPU_NAME
            self._warn_degraded(f"NVIDIA device query failed: {exc}")
            self._shutdown_nvml()

    def _warn_degraded(self, reason: str) -> None:
        _logger.warning(
            "GPU telemetry unavailable (%s); reporting gpu_name=%r with zero VRAM readings.",
            reason,
            _UNAVAILABLE_GPU_NAME,
        )

    def _shutdown_nvml(self) -> None:
        if not self._nvml_initialized or pynvml is None:
            return
        self._nvml_initialized = False
        try:
            pynvml.nvmlShutdown()
        except pynvml.NVMLError as exc:
            _logger.warning("nvmlShutdown failed: %s", exc)

    def _read_gpu(self) -> tuple[str, float, float]:
        """Return ``(gpu_name, vram_used_mb, vram_total_mb)`` read from the live device."""
        if self._device_handle is None or pynvml is None:
            return _UNAVAILABLE_GPU_NAME, 0.0, 0.0
        try:
            info = pynvml.nvmlDeviceGetMemoryInfo(self._device_handle)
        except pynvml.NVMLError as exc:
            _logger.warning("NVML memory query failed: %s; this snapshot reports zero VRAM.", exc)
            return _UNAVAILABLE_GPU_NAME, 0.0, 0.0
        return self._device_name, info.used / _BYTES_PER_MB, info.total / _BYTES_PER_MB

    def snapshot(self) -> TelemetrySnapshotDto:
        """Return one live sample. Raises ``RuntimeError`` once the collector is closed."""
        with self._lock:
            if self._closed:
                raise RuntimeError("HardwareTelemetryCollector is closed; create a new collector.")
            gpu_name, vram_used_mb, vram_total_mb = self._read_gpu()
            memory = psutil.virtual_memory()
            return TelemetrySnapshotDto(
                timestamp=datetime.now(UTC).astimezone(),
                gpu_name=gpu_name,
                vram_used_mb=round(vram_used_mb, _ROUNDING_DIGITS),
                vram_total_mb=round(vram_total_mb, _ROUNDING_DIGITS),
                vram_budget_mb=self._vram_budget_mb,
                cpu_percent=round(psutil.cpu_percent(interval=None), _ROUNDING_DIGITS),
                ram_used_gb=round(memory.used / _BYTES_PER_GB, _ROUNDING_DIGITS),
                ram_total_gb=round(memory.total / _BYTES_PER_GB, _ROUNDING_DIGITS),
            )

    def close(self) -> None:
        """Release NVML. Idempotent: repeated calls are no-ops."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._device_handle = None
            self._device_name = _UNAVAILABLE_GPU_NAME
            self._shutdown_nvml()

    def __enter__(self) -> Self:
        with self._lock:
            if self._closed:
                raise RuntimeError("HardwareTelemetryCollector is closed; create a new collector.")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def is_within_vram_budget(snapshot: TelemetrySnapshotDto) -> bool:
    """Return ``True`` while the measured VRAM stays inside the configured budget."""
    return snapshot.vram_used_mb <= snapshot.vram_budget_mb
