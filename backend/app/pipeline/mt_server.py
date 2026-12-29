"""Isolated ``llama-server.exe`` lifecycle manager for the streaming MT stage.

The MT engine (``HY-MT1.5-1.8B-Q4_K_M.gguf``) must run in its own child process
on ``127.0.0.1:8081`` (``ADR-004``): loading ``llama-cpp-python`` inside the
Python sidecar would collide with the CUDA/cuBLAS runtime of ``CTranslate2``.
This module owns that child process end to end:

* :class:`WindowsJobObject` is a pure ``ctypes`` wrapper around a Win32 Job
  Object configured with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``. Closing the
  last job handle makes Windows terminate every process still inside the job,
  so a crashed/reloaded sidecar can never leave a ``llama-server.exe`` holding
  GPU memory behind. No ``pywin32`` dependency is involved.
* :class:`LlamaServerManager` builds the frozen ``ADR-004`` command line,
  spawns the server with its own log file (never an unread pipe), waits for
  ``GET /health``, attaches the job object, re-registers an ``atexit`` safety
  hook, and exposes bounded auto-restart through :meth:`ensure_running`.
"""

from __future__ import annotations

import asyncio
import atexit
import ctypes
import ctypes.wintypes
import logging
import os
import subprocess
import tempfile
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

_IS_WINDOWS: Final[bool] = os.name == "nt"
_LOG_TAIL_CHARS: Final[int] = 2_000
_LIVE_CHECK_TIMEOUT_S: Final[float] = 2.0
_KILL_WAIT_S: Final[float] = 5.0
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: Final[int] = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: Final[int] = 0x00002000
_PROCESS_TERMINATE: Final[int] = 0x0001
_PROCESS_SET_QUOTA: Final[int] = 0x0100
_DEFAULT_HOST: Final[str] = "127.0.0.1"
_DEFAULT_PORT: Final[int] = 8081
#: Hide every CUDA device from a zero-GPU-layer child so the CUDA build of
#: ``llama-server`` keeps ``0 MB`` of VRAM (no context, no reserved arena).
_CPU_ONLY_CUDA_VISIBILITY: Final[str] = "-1"


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 ``JOBOBJECT_BASIC_LIMIT_INFORMATION`` (64-bit layout)."""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.wintypes.DWORD),
        ("SchedulingClass", ctypes.wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    """Win32 ``IO_COUNTERS``."""

    _fields_ = [
        (name, ctypes.c_uint64)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 ``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""

    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class LlamaServerError(RuntimeError):
    """Raised when the isolated ``llama-server.exe`` cannot be started or kept alive."""


class WindowsJobObject:
    """Kill-on-close Win32 Job Object built from ``ctypes`` only.

    Assign the spawned server to the job, then keep the object for the whole
    server lifetime. :meth:`close` is idempotent and, being the last handle
    close, makes Windows kill every process still assigned to the job -- the
    zero-zombie-GPU guarantee required by ``CONSTITUTION.md``.
    """

    def __init__(self) -> None:
        if not _IS_WINDOWS:
            raise RuntimeError("WindowsJobObject is only available on Windows")
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateJobObjectW.restype = ctypes.wintypes.HANDLE
        self._kernel32.CreateJobObjectW.argtypes = [
            ctypes.wintypes.LPVOID,
            ctypes.wintypes.LPCWSTR,
        ]
        self._kernel32.SetInformationJobObject.restype = ctypes.wintypes.BOOL
        self._kernel32.SetInformationJobObject.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.c_int,
            ctypes.wintypes.LPVOID,
            ctypes.wintypes.DWORD,
        ]
        self._kernel32.AssignProcessToJobObject.restype = ctypes.wintypes.BOOL
        self._kernel32.AssignProcessToJobObject.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.wintypes.HANDLE,
        ]
        self._kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
        self._kernel32.OpenProcess.argtypes = [
            ctypes.wintypes.DWORD,
            ctypes.wintypes.BOOL,
            ctypes.wintypes.DWORD,
        ]
        self._kernel32.CloseHandle.restype = ctypes.wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]

        handle = self._kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        configured = self._kernel32.SetInformationJobObject(
            handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        )
        if not configured:
            error = ctypes.get_last_error()
            self._kernel32.CloseHandle(handle)
            raise ctypes.WinError(error)
        self._handle: int | None = handle

    @property
    def is_open(self) -> bool:
        """Whether the job handle is still held by this object."""
        return self._handle is not None

    def assign(self, target: int | subprocess.Popen[Any]) -> bool:
        """Assign a pid or ``Popen`` instance to the job.

        Returns ``False`` (with a warning) when Windows rejects the assignment,
        for example inside a restrictive nested-job environment. The server
        keeps running in that case; it is not treated as a fatal error.
        """
        job_handle = self._handle
        if job_handle is None:
            raise RuntimeError("WindowsJobObject is closed")
        process_handle, owned = self._process_handle(target)
        try:
            if not self._kernel32.AssignProcessToJobObject(job_handle, process_handle):
                _LOGGER.warning(
                    "AssignProcessToJobObject failed (WinError %s); "
                    "continuing without kill-on-close protection",
                    ctypes.get_last_error(),
                )
                return False
            return True
        finally:
            if owned:
                self._kernel32.CloseHandle(process_handle)

    def _process_handle(self, target: int | subprocess.Popen[Any]) -> tuple[int, bool]:
        if not isinstance(target, int):
            raw_handle = getattr(target, "_handle", None)
            if isinstance(raw_handle, int) and raw_handle > 0:
                return raw_handle, False
            pid = target.pid
        else:
            pid = target
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError(f"Cannot assign process {target!r}: invalid pid {pid!r}")
        handle = self._kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle, True

    def close(self) -> None:
        """Close the job handle; idempotent. Kills every process left in the job."""
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        self._kernel32.CloseHandle(handle)

    def __enter__(self) -> WindowsJobObject:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class LlamaServerConfig:
    """Frozen launch parameters of the isolated MT server (``ADR-004``)."""

    executable_path: Path
    model_path: Path
    host: str = _DEFAULT_HOST
    port: int = _DEFAULT_PORT
    ctx_size: int = 1024
    n_gpu_layers: int = 99
    parallel: int = 1
    cache_reuse: int = 256
    #: ``ADR-012`` Pillar 1: larger prompt batches cut prefill latency on long clauses.
    batch_size: int = 512
    ubatch_size: int = 256
    flash_attn: str = "on"
    cache_type_k: str = "q8_0"
    cache_type_v: str = "q8_0"
    threads: int | None = None
    health_timeout_s: float = 60.0
    health_poll_s: float = 0.2
    stop_grace_s: float = 5.0
    max_restarts: int = 2
    log_path: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.executable_path, Path):
            object.__setattr__(self, "executable_path", Path(self.executable_path))
        if not isinstance(self.model_path, Path):
            object.__setattr__(self, "model_path", Path(self.model_path))
        if self.log_path is not None and not isinstance(self.log_path, Path):
            object.__setattr__(self, "log_path", Path(self.log_path))
        if not 1024 <= self.port <= 65535:
            raise ValueError(f"port must be within 1024..65535, got {self.port!r}")
        if self.ctx_size < 256:
            raise ValueError(f"ctx_size must be at least 256, got {self.ctx_size!r}")
        if self.max_restarts < 0:
            raise ValueError(f"max_restarts must not be negative, got {self.max_restarts!r}")
        if not self.host.strip():
            raise ValueError("host must not be empty")
        if self.n_gpu_layers < 0:
            raise ValueError(f"n_gpu_layers must not be negative, got {self.n_gpu_layers!r}")
        if self.parallel < 1:
            raise ValueError(f"parallel must be at least 1, got {self.parallel!r}")
        if self.cache_reuse < 0:
            raise ValueError(f"cache_reuse must not be negative, got {self.cache_reuse!r}")
        if self.batch_size < 1:
            raise ValueError(f"batch_size must be at least 1, got {self.batch_size!r}")
        if self.ubatch_size < 1:
            raise ValueError(f"ubatch_size must be at least 1, got {self.ubatch_size!r}")
        if not self.cache_type_k.strip():
            raise ValueError("cache_type_k must not be empty")
        if not self.cache_type_v.strip():
            raise ValueError("cache_type_v must not be empty")
        if self.threads is not None and self.threads < 1:
            raise ValueError(f"threads must be at least 1 when set, got {self.threads!r}")
        if self.health_timeout_s <= 0.0:
            raise ValueError(f"health_timeout_s must be positive, got {self.health_timeout_s!r}")
        if self.health_poll_s <= 0.0:
            raise ValueError(f"health_poll_s must be positive, got {self.health_poll_s!r}")
        if self.stop_grace_s < 0.0:
            raise ValueError(f"stop_grace_s must not be negative, got {self.stop_grace_s!r}")


@dataclass(frozen=True, slots=True)
class LlamaServerStatus:
    """Point-in-time snapshot of the MT server process."""

    running: bool
    ready: bool
    pid: int | None
    base_url: str
    restart_count: int
    uptime_s: float
    job_assigned: bool
    last_error: str | None = None


PopenFactory = Callable[..., subprocess.Popen[Any]]
JobFactory = Callable[[], Any]


class LlamaServerManager:
    """Own the isolated ``llama-server.exe`` child process on ``127.0.0.1:8081``.

    ``popen_factory``, ``health_client`` and ``job_factory`` are injectable
    seams: the whole lifecycle, health-timeout, early-exit and auto-restart
    logic is testable in milliseconds without touching the GPU. Production
    callers omit them and get a real ``subprocess.Popen`` plus a real
    :class:`WindowsJobObject`.
    """

    def __init__(
        self,
        config: LlamaServerConfig,
        *,
        popen_factory: PopenFactory | None = None,
        health_client: httpx.AsyncClient | None = None,
        job_factory: JobFactory | None = None,
    ) -> None:
        self._config = config
        self._popen_factory: PopenFactory = popen_factory or subprocess.Popen
        self._job_factory = job_factory
        self._health_http_client = health_client
        self._owns_health_client = False
        self._proc: subprocess.Popen[Any] | None = None
        self._job: Any = None
        self._job_assigned = False
        self._log_handle: Any = None
        self._log_path: Path | None = None
        self._owns_log = False
        self._restart_count = 0
        self._started_at = 0.0
        self._last_error: str | None = None
        self._atexit_hook: Callable[[], None] | None = None

    @property
    def config(self) -> LlamaServerConfig:
        """The frozen launch configuration of this manager."""
        return self._config

    @property
    def base_url(self) -> str:
        """Root HTTP URL of the server, without a trailing slash."""
        return f"http://{self._config.host}:{self._config.port}"

    def build_command(self) -> list[str]:
        """Build the exact ``ADR-004`` / ``ADR-009`` argument vector."""
        config = self._config
        command = [
            str(config.executable_path),
            "--model",
            str(config.model_path),
            "--host",
            config.host,
            "--port",
            str(config.port),
            "--ctx-size",
            str(config.ctx_size),
            "--n-gpu-layers",
            str(config.n_gpu_layers),
            "--parallel",
            str(config.parallel),
            "--cache-reuse",
            str(config.cache_reuse),
            "--batch-size",
            str(config.batch_size),
            "--ubatch-size",
            str(config.ubatch_size),
            "--flash-attn",
            config.flash_attn,
        ]
        if config.flash_attn != "off":
            command.extend(["--cache-type-k", config.cache_type_k])
            command.extend(["--cache-type-v", config.cache_type_v])
        if config.threads is not None:
            command.extend(["--threads", str(config.threads)])
        return command

    def build_environment(self) -> dict[str, str] | None:
        """Environment overrides for the child, or ``None`` to inherit unchanged.

        A CUDA-enabled ``llama-server`` still creates a CUDA context (~150 MB)
        even with ``--n-gpu-layers 0``. Hiding the devices for the pure-CPU tier
        keeps the promised ``0 MB`` VRAM footprint without affecting GPU tiers.
        """
        if self._config.n_gpu_layers != 0:
            return None
        environment = dict(os.environ)
        environment["CUDA_VISIBLE_DEVICES"] = _CPU_ONLY_CUDA_VISIBILITY
        return environment

    async def start(self) -> None:
        """Launch the server and block until ``GET /health`` answers ``200``.

        Idempotent: when a healthy server is already running, this returns
        immediately without spawning a second process.
        """
        if self._proc is not None:
            if self._proc.poll() is None and await self.is_healthy():
                self._last_error = None
                return
            await self.stop()
        config = self._config
        if not config.executable_path.is_file():
            self._last_error = f"llama-server binary not found: {config.executable_path}"
            raise LlamaServerError(self._last_error)
        if not config.model_path.is_file():
            self._last_error = f"MT model not found: {config.model_path}"
            raise LlamaServerError(self._last_error)

        self._open_log()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if _IS_WINDOWS else 0
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": self._log_handle,
            "stderr": subprocess.STDOUT,
            "creationflags": creation_flags,
        }
        if config.n_gpu_layers == 0:
            popen_kwargs["env"] = self.build_environment()
        try:
            self._proc = self._popen_factory(self.build_command(), **popen_kwargs)
        except OSError as exc:
            self._proc = None
            self._last_error = f"failed to spawn llama-server: {exc}"
            self._release_log()
            raise LlamaServerError(self._last_error) from exc
        self._started_at = time.monotonic()
        self._attach_job()
        self._register_atexit()
        try:
            await self._await_health()
        except LlamaServerError as exc:
            self._last_error = str(exc)
            await self.stop()
            raise
        self._last_error = None

    async def _await_health(self) -> None:
        client = self._health_client()
        deadline = time.monotonic() + self._config.health_timeout_s
        while True:
            proc = self._proc
            if proc is None:
                raise LlamaServerError("llama-server process disappeared during startup")
            returncode = proc.poll()
            if returncode is not None:
                raise LlamaServerError(
                    f"llama-server exited with {returncode} during startup: {self._log_tail()}"
                )
            response: httpx.Response | None = None
            try:
                response = await client.get(f"{self.base_url}/health", timeout=2.0)
            except httpx.HTTPError:
                response = None
            if response is not None and response.status_code == 200:
                return
            if time.monotonic() >= deadline:
                raise LlamaServerError(
                    f"llama-server did not become healthy within "
                    f"{self._config.health_timeout_s:.1f} s: {self._log_tail()}"
                )
            await asyncio.sleep(self._config.health_poll_s)

    async def is_healthy(self) -> bool:
        """``True`` when the child is alive and ``GET /health`` returns ``200``."""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return False
        try:
            response = await self._health_client().get(f"{self.base_url}/health", timeout=2.0)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def ensure_running(self) -> bool:
        """Restart a dead/unhealthy server within the configured restart quota."""
        if await self.is_healthy():
            return True
        if self._restart_count >= self._config.max_restarts:
            self._last_error = (
                f"llama-server restart quota exhausted "
                f"({self._restart_count}/{self._config.max_restarts})"
            )
            raise LlamaServerError(self._last_error)
        self._restart_count += 1
        _LOGGER.warning(
            "llama-server unhealthy; restarting (%d/%d)",
            self._restart_count,
            self._config.max_restarts,
        )
        await self.stop()
        await self.start()
        return True

    async def stop(self) -> None:
        """Stop the server cleanly; idempotent. Kills after ``stop_grace_s``."""
        proc = self._proc
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, self._config.stop_grace_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    await asyncio.to_thread(proc.wait, _KILL_WAIT_S)
        finally:
            self._proc = None
            self._release_resources()

    def stop_sync(self) -> None:
        """Synchronous twin of :meth:`stop` for the ``atexit`` safety hook."""
        proc = self._proc
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(self._config.stop_grace_s)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(_KILL_WAIT_S)
        finally:
            self._proc = None
            self._release_resources()

    def status(self) -> LlamaServerStatus:
        """Snapshot of the process; ``ready`` means alive with no lifecycle error."""
        proc = self._proc
        running = proc is not None and proc.poll() is None
        uptime_s = time.monotonic() - self._started_at if running else 0.0
        return LlamaServerStatus(
            running=running,
            ready=running and self._last_error is None,
            pid=proc.pid if running and proc is not None else None,
            base_url=self.base_url,
            restart_count=self._restart_count,
            uptime_s=round(uptime_s, 3),
            job_assigned=self._job_assigned,
            last_error=self._last_error,
        )

    async def close(self) -> None:
        """Stop the server and release the owned health client."""
        await self.stop()
        client = self._health_http_client
        self._health_http_client = None
        if self._owns_health_client and client is not None:
            await client.aclose()
            self._owns_health_client = False

    async def __aenter__(self) -> LlamaServerManager:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    def _health_client(self) -> httpx.AsyncClient:
        client = self._health_http_client
        if client is None:
            client = httpx.AsyncClient(timeout=_LIVE_CHECK_TIMEOUT_S)
            self._health_http_client = client
            self._owns_health_client = True
        return client

    def _open_log(self) -> None:
        log_path = self._config.log_path
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_handle = log_path.open("ab")
            self._log_path = log_path
            self._owns_log = False
            return
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - lifetime spans the server run
            prefix=f"v2v-mt-server-{self._config.port}-",
            suffix=".log",
            delete=False,
        )
        self._log_handle = handle
        self._log_path = Path(handle.name)
        self._owns_log = True

    def _release_log(self) -> None:
        handle = self._log_handle
        self._log_handle = None
        if handle is not None:
            handle.close()
        log_path = self._log_path
        self._log_path = None
        if self._owns_log and log_path is not None:
            log_path.unlink(missing_ok=True)
        self._owns_log = False

    def _release_resources(self) -> None:
        job = self._job
        self._job = None
        self._job_assigned = False
        if job is not None:
            try:
                job.close()
            except OSError as exc:  # pragma: no cover - handle already invalid
                _LOGGER.warning("closing the Windows Job Object failed: %s", exc)
        self._release_log()
        hook = self._atexit_hook
        self._atexit_hook = None
        if hook is not None:
            atexit.unregister(hook)

    def _log_tail(self) -> str:
        log_path = self._log_path
        handle = self._log_handle
        if handle is not None:
            handle.flush()
        if log_path is None or not log_path.is_file():
            return "<no log>"
        text = log_path.read_text(encoding="utf-8", errors="replace")
        return text[-_LOG_TAIL_CHARS:]

    def _attach_job(self) -> None:
        if not _IS_WINDOWS:
            return
        proc = self._proc
        if proc is None:
            return
        try:
            job = self._job_factory() if self._job_factory is not None else WindowsJobObject()
        except OSError as exc:
            _LOGGER.warning("creating the Windows Job Object failed: %s", exc)
            return
        try:
            assigned = job.assign(proc)
        except (OSError, RuntimeError, ValueError) as exc:
            _LOGGER.warning("assigning llama-server to the Windows Job Object failed: %s", exc)
            job.close()
            return
        if not assigned:
            job.close()
            return
        self._job = job
        self._job_assigned = True

    def _register_atexit(self) -> None:
        if self._atexit_hook is not None:
            return
        manager_ref = weakref.ref(self)

        def _hook() -> None:
            manager = manager_ref()
            if manager is not None:
                try:
                    manager.stop_sync()
                except OSError:  # pragma: no cover - process already gone at exit
                    _LOGGER.exception("atexit llama-server cleanup failed")

        atexit.register(_hook)
        self._atexit_hook = _hook
