"""Workstation environment audit for the Realtime V2V Interpreter (P0-T01).

Collects real, read-only facts about the workstation and writes them as JSON so
the Control Plane can plan Phase 1 benchmarks on evidence instead of guesses:

* Windows build number and WASAPI Per-Process Loopback eligibility (build >= 20348)
* CPU, logical cores, physical RAM and free disk space on the repository volume
* NVIDIA GPUs with VRAM, driver version and CUDA level (``nvidia-smi``)
* Installed toolchains (python, pip, uv, node, npm, git, ffmpeg, cmake, msvc, winget)
* Active Windows audio endpoints (``Win32_SoundDevice``)
* Whether ZCode exposes a non-interactive CLI (``zcode`` / ``zcode-cli``)

Design rules:

* Python standard library only, so it runs before the project ``.venv`` exists.
* Strictly read-only: the single write is the output JSON file.
* Every child process goes through :func:`run_command`, which captures output as
  UTF-8 with undecodable bytes replaced and bounds the total wait, so a hung or
  Unicode-noisy tool can never crash or stall the audit.
* Executables whose PE subsystem is ``WINDOWS_GUI`` are never executed: they are
  desktop shells rather than non-interactive CLIs, and starting one would have
  visible side effects on the user's session.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from io import TextIOWrapper
from pathlib import Path
from typing import Final, cast

if sys.platform == "win32":
    import winreg

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

# --- Hard limits, exit codes and units ------------------------------------------
SUBPROCESS_TIMEOUT_S: Final[float] = 8.0
SUBPROCESS_GRACE_S: Final[float] = 2.0
EXIT_OK: Final[int] = 0
EXIT_CRITICAL_CHECKS_FAILED: Final[int] = 1
EXIT_AUDIT_FAILED: Final[int] = 2
EXIT_CODE_TIMEOUT: Final[int] = 124
EXIT_CODE_LAUNCH_FAILED: Final[int] = 127
BYTES_PER_GB: Final[int] = 1024**3
MAX_VERSION_LENGTH: Final[int] = 160

# --- Locations ------------------------------------------------------------------
DEFAULT_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_PATH: Final[Path] = DEFAULT_REPO_ROOT / "benchmarks" / "env_audit.json"
GIT_FALLBACK_PATH: Final[Path] = Path(r"C:\Program Files\Git\cmd\git.exe")

# --- PE image header layout -----------------------------------------------------
IMAGE_SUBSYSTEM_WINDOWS_GUI: Final[int] = 2
_DOS_HEADER_SIZE: Final[int] = 64
_PE_OFFSET_FIELD_OFFSET: Final[int] = 0x3C
_COFF_HEADER_SIZE: Final[int] = 20
_SUBSYSTEM_OFFSET_IN_OPTIONAL_HEADER: Final[int] = 68

# --- Patterns -------------------------------------------------------------------
_ANSI_ESCAPE_PATTERN: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_WHITESPACE_RUN_PATTERN: Final[re.Pattern[str]] = re.compile(r"\s+")
_WINDOWS_BUILD_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)(?:\.\d+)?\s*$")
_PYTHON_VERSION_PATTERN: Final[re.Pattern[str]] = re.compile(r"\bPython\s+(\d+)\.(\d+)")
# Legacy drivers print "CUDA Version: 12.8"; newer drivers print "CUDA UMD Version: 13.3".
_CUDA_VERSION_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\bCUDA Version:\s*(\d+\.\d+)"),
    re.compile(r"\bCUDA UMD Version:\s*(\d+\.\d+)"),
)
_PROCESSOR_NAME_KEY: Final[str] = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
_PROCESSOR_NAME_VALUE: Final[str] = "ProcessorNameString"


@dataclass(frozen=True, slots=True)
class AuditThresholds:
    """Gate values applied by the probes and by :func:`evaluate_critical_checks`."""

    wasapi_loopback_min_build: int = 20348
    windows_11_min_build: int = 22000
    min_python_version: tuple[int, int] = (3, 10)
    min_free_disk_gb: float = 15.0
    vram_budget_mb: int = 4800
    vram_os_reserve_mb: int = 1200


DEFAULT_THRESHOLDS: Final[AuditThresholds] = AuditThresholds()

CRITICAL_CHECK_LABELS: Final[tuple[str, ...]] = (
    "Windows OS",
    "NVIDIA GPU detected",
    f"Python >= {DEFAULT_THRESHOLDS.min_python_version[0]}.{DEFAULT_THRESHOLDS.min_python_version[1]}",
    f"free disk >= {DEFAULT_THRESHOLDS.min_free_disk_gb:g} GB",
)


# ================================================================================
# Subprocess plumbing
# ================================================================================
def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _env_path(variable: str) -> Path | None:
    """Return an environment variable as a ``Path``, or ``None`` when unset/empty."""
    value = os.environ.get(variable)
    return Path(value) if value else None


def _with_disk_casing(path: Path) -> Path:
    """Return ``path`` with its file name in the casing stored on disk.

    ``shutil.which`` appends upper-cased ``PATHEXT`` extensions on Windows and
    would otherwise report ``python.EXE`` for a file that is named ``python.exe``.
    """
    try:
        matches = [entry.name for entry in os.scandir(path.parent) if entry.name.lower() == path.name.lower()]
    except OSError:
        matches = []
    return path.with_name(matches[0]) if matches else path


def _which(name: str, search_path: str | None = None) -> str | None:
    """Resolve an executable through ``shutil.which``, keeping its on-disk file name casing."""
    resolved = shutil.which(name, path=search_path)
    return None if resolved is None else str(_with_disk_casing(Path(resolved)))


def run_command(args: list[str], timeout: float = SUBPROCESS_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    """Run ``args`` and always return a result instead of raising.

    Output is captured and decoded as UTF-8 with undecodable bytes replaced.
    Failures are reported through the exit code: ``124`` when the command did
    not finish within *timeout* seconds, ``127`` when it could not be started.

    ``subprocess.run`` kills the child on timeout, but on Windows the child of a
    ``.cmd`` wrapper can keep the output pipes open and stall the cleanup read.
    The command therefore runs on a helper thread that is abandoned after a
    short grace period, which keeps the total wait bounded.
    """
    result: subprocess.CompletedProcess[str] | None = None

    def execute() -> None:
        nonlocal result
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            result = subprocess.CompletedProcess(
                args,
                EXIT_CODE_TIMEOUT,
                stdout=_as_text(exc.stdout),
                stderr=f"timed out after {timeout:g} s and was killed",
            )
        except OSError as exc:
            result = subprocess.CompletedProcess(args, EXIT_CODE_LAUNCH_FAILED, stdout="", stderr=str(exc))

    worker = threading.Thread(target=execute, name=f"env-audit:{os.path.basename(args[0])}", daemon=True)
    worker.start()
    worker.join(timeout + SUBPROCESS_GRACE_S)
    if result is None:
        _LOGGER.warning(
            "Abandoned '%s': no result within %.0f s (a child process may still hold the output pipes).",
            args[0],
            timeout,
        )
        return subprocess.CompletedProcess(args, EXIT_CODE_TIMEOUT, stdout="", stderr=f"abandoned after {timeout:g} s")
    return result


def _first_output_line(stdout: str, stderr: str) -> str | None:
    """Return the first meaningful line of a command's output, stdout first."""
    for stream_text in (stdout, stderr):
        for line in stream_text.splitlines():
            cleaned = _ANSI_ESCAPE_PATTERN.sub("", line)
            cleaned = _WHITESPACE_RUN_PATTERN.sub(" ", cleaned).strip()
            if cleaned:
                return cleaned[:MAX_VERSION_LENGTH]
    return None


# ================================================================================
# OS
# ================================================================================
def parse_windows_build(version_text: str) -> int | None:
    """Return the build number in a Windows version string such as ``10.0.22631``."""
    match = _WINDOWS_BUILD_PATTERN.match(version_text)
    return int(match.group(3)) if match else None


def probe_os(thresholds: AuditThresholds = DEFAULT_THRESHOLDS) -> dict[str, object]:
    """Describe the operating system and its WASAPI Per-Process Loopback support.

    An unparseable build number yields ``build_number = None`` and
    ``supports_wasapi_process_loopback = False`` instead of an exception.
    """
    system = platform.system() or "Unknown"
    version = platform.version()
    build_number = parse_windows_build(version)
    if system.lower() == "windows" and build_number is not None:
        release = "11" if build_number >= thresholds.windows_11_min_build else "10"
        supports_loopback = build_number >= thresholds.wasapi_loopback_min_build
    else:
        release = platform.release() or "Unknown"
        supports_loopback = False
    return {
        "system": system,
        "release": release,
        "version": version,
        "build_number": build_number,
        "supports_wasapi_process_loopback": supports_loopback,
    }


# ================================================================================
# CPU / memory / disk
# ================================================================================
class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def read_total_physical_memory_bytes() -> int | None:
    """Return the total physical memory reported by Windows, or ``None``."""
    if sys.platform != "win32":
        return None
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullTotalPhys)


def read_processor_name() -> str:
    """Return the CPU's marketing name, falling back to ``platform`` data."""
    if sys.platform == "win32":
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _PROCESSOR_NAME_KEY) as key:
                value, _ = winreg.QueryValueEx(key, _PROCESSOR_NAME_VALUE)
        except OSError:
            _LOGGER.warning("CPU name is not readable from the registry; falling back to platform.processor().")
        else:
            if isinstance(value, str) and value.strip():
                return value.strip()
    return platform.processor() or "Unknown"


def read_free_disk_gb(repo_root: Path) -> float | None:
    """Return free space in GB on the volume that hosts ``repo_root``."""
    volume = Path(repo_root).resolve().anchor
    try:
        usage = shutil.disk_usage(volume)
    except OSError as exc:
        _LOGGER.warning("Free disk space on '%s' is not readable: %s", volume, exc)
        return None
    return round(usage.free / BYTES_PER_GB, 2)


def _bytes_to_gb(value: int | None) -> float | None:
    return None if value is None else round(value / BYTES_PER_GB, 2)


def probe_cpu_memory(repo_root: Path) -> dict[str, object]:
    """Collect the CPU name, logical core count, physical RAM and free disk space.

    GB values are binary gigabytes (1024^3 bytes). ``disk_d_free_gb`` is the free
    space of the volume that hosts ``repo_root`` (``D:\\`` in this project).
    """
    return {
        "processor": read_processor_name(),
        "logical_cores": int(os.cpu_count() or 0),
        "ram_total_gb": _bytes_to_gb(read_total_physical_memory_bytes()),
        "disk_d_free_gb": read_free_disk_gb(repo_root),
    }


# ================================================================================
# NVIDIA GPU
# ================================================================================
_NVIDIA_SMI_QUERY_ARGS: Final[tuple[str, ...]] = (
    "--query-gpu=name,memory.total,memory.used,memory.free,driver_version",
    "--format=csv,noheader,nounits",
)


def _nvidia_smi_executable() -> str | None:
    resolved = _which("nvidia-smi")
    if resolved is not None:
        return resolved
    windows_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    program_files = _env_path("ProgramFiles")
    fallbacks = [windows_dir / "System32" / "nvidia-smi.exe"]
    if program_files is not None:
        fallbacks.append(program_files / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
    for fallback in fallbacks:
        if fallback.is_file():
            return str(fallback)
    return None


def parse_nvidia_smi_csv(csv_text: str) -> list[dict[str, object]]:
    """Parse ``nvidia-smi --query-gpu=... --format=csv,noheader,nounits`` output.

    Each line must hold ``name, memory.total, memory.used, memory.free,
    driver_version`` with plain integer MiB values. Blank lines are skipped and
    malformed lines are logged and dropped so one odd row cannot sink the audit.
    """
    devices: list[dict[str, object]] = []
    for raw_line in csv_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != 5:
            _LOGGER.warning("Skipping malformed nvidia-smi line (expected 5 fields): %r", raw_line[:120])
            continue
        name, total, used, free, driver_version = fields
        try:
            vram_total_mb, vram_used_mb, vram_free_mb = int(total), int(used), int(free)
        except ValueError:
            _LOGGER.warning("Skipping nvidia-smi line with non-integer memory values: %r", raw_line[:120])
            continue
        devices.append(
            {
                "name": name,
                "vram_total_mb": vram_total_mb,
                "vram_used_mb": vram_used_mb,
                "vram_free_mb": vram_free_mb,
                "driver_version": driver_version,
            }
        )
    return devices


def parse_cuda_version(nvidia_smi_banner: str) -> str | None:
    """Extract the CUDA level advertised in an ``nvidia-smi`` banner.

    Legacy drivers print ``CUDA Version: 12.8``; recent drivers print
    ``CUDA UMD Version: 13.3`` instead. Both labels advertise the CUDA level
    provided by the installed NVIDIA driver, so both are accepted, with the
    legacy label winning when a banner contains both.
    """
    for pattern in _CUDA_VERSION_PATTERNS:
        match = pattern.search(nvidia_smi_banner)
        if match:
            return match.group(1)
    return None


def probe_nvidia_gpu(thresholds: AuditThresholds = DEFAULT_THRESHOLDS) -> dict[str, object]:
    """Inventory NVIDIA GPUs through ``nvidia-smi``.

    ``vram_headroom_ok`` means at least one GPU has enough total VRAM for the
    project's peak VRAM budget plus the reserve kept free for Windows DWM and
    the meeting apps.
    """
    empty: dict[str, object] = {
        "nvidia_smi_found": False,
        "cuda_version": None,
        "devices": [],
        "vram_headroom_ok": False,
    }
    executable = _nvidia_smi_executable()
    if executable is None:
        return dict(empty)
    query = run_command([executable, *_NVIDIA_SMI_QUERY_ARGS])
    if query.returncode != 0:
        _LOGGER.warning("nvidia-smi GPU query failed (exit code %d): %s", query.returncode, query.stderr.strip()[:200])
        return dict(empty)
    banner = run_command([executable])
    cuda_version = parse_cuda_version(banner.stdout) if banner.returncode == 0 else None
    devices = parse_nvidia_smi_csv(query.stdout)
    required_total_mb = thresholds.vram_budget_mb + thresholds.vram_os_reserve_mb
    vram_headroom_ok = any(int(device["vram_total_mb"]) >= required_total_mb for device in devices)
    return {
        "nvidia_smi_found": True,
        "cuda_version": cuda_version,
        "devices": devices,
        "vram_headroom_ok": vram_headroom_ok,
    }


# ================================================================================
# Toolchains
# ================================================================================
def probe_command(
    name: str,
    version_args: list[str],
    fallback_paths: list[Path] | None = None,
) -> dict[str, object]:
    """Resolve ``name`` via ``PATH`` (then ``fallback_paths``) and read its version banner.

    Returns ``{"found": bool, "path": str | None, "version": str | None}``. The
    version is the first meaningful output line and is only trusted when the
    version command exits with code ``0``.
    """
    executable = _which(name)
    if executable is None:
        for fallback in fallback_paths or []:
            if fallback.is_file():
                executable = str(_with_disk_casing(fallback))
                break
    if executable is None:
        return {"found": False, "path": None, "version": None}
    result = run_command([executable, *version_args])
    if result.returncode != 0:
        _LOGGER.warning(
            "Version probe of '%s' failed (exit code %d): %s",
            name,
            result.returncode,
            result.stderr.strip()[:200],
        )
        return {"found": True, "path": executable, "version": None}
    return {"found": True, "path": executable, "version": _first_output_line(result.stdout, result.stderr)}


def parse_python_version(version_output: str) -> tuple[int, int] | None:
    """Return ``(major, minor)`` from a ``Python 3.14.6`` style banner, or ``None``."""
    match = _PYTHON_VERSION_PATTERN.search(version_output)
    return (int(match.group(1)), int(match.group(2))) if match else None


_VSWHERE_VC_TOOLS_COMPONENT: Final[str] = "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"


def _vswhere_executable() -> Path | None:
    program_files_x86 = _env_path("ProgramFiles(x86)")
    if program_files_x86 is None:
        return None
    candidate = program_files_x86 / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    return candidate if candidate.is_file() else None


def _query_vswhere(vswhere: Path, filter_args: Sequence[str]) -> list[object]:
    result = run_command([str(vswhere), *filter_args, "-format", "json"])
    return _load_json_list(result.stdout) if result.returncode == 0 else []


def _install_descriptions(installs: list[object]) -> list[str]:
    """Describe each Visual Studio installer product as ``<display name> <version>``."""
    descriptions: list[str] = []
    for install in installs:
        if not isinstance(install, dict):
            continue
        catalog = install.get("catalog")
        version = catalog.get("productDisplayVersion") if isinstance(catalog, dict) else None
        descriptions.append(f"{install.get('displayName', 'Visual Studio')} {version or ''}".strip())
    return descriptions


def probe_msvc() -> dict[str, object]:
    """Detect the MSVC C++ build tools through ``vswhere``, then ``cl`` on ``PATH``.

    ``found`` is ``True`` only when the MSVC C++ build tools component is
    installed. ``path`` is then the Visual Studio installation directory (or the
    ``cl`` path in the fallback case, where no version banner is available).
    """
    vswhere = _vswhere_executable()
    if vswhere is not None:
        installs = _query_vswhere(vswhere, ("-latest", "-products", "*", "-requires", _VSWHERE_VC_TOOLS_COMPONENT))
        first = installs[0] if installs else None
        if isinstance(first, dict):
            install_path = first.get("installationPath")
            catalog = first.get("catalog")
            version = catalog.get("productDisplayVersion") if isinstance(catalog, dict) else None
            return {
                "found": True,
                "path": str(install_path) if install_path else str(vswhere),
                "version": str(version) if version else None,
            }
        installed = _query_vswhere(vswhere, ("-all", "-products", "*"))
        if installed:
            _LOGGER.warning(
                "None of the products registered with the Visual Studio installer has the MSVC C++ build"
                " tools (%s); add the 'Desktop development with C++' workload to build packages that need"
                " a C++ compiler.",
                "; ".join(_install_descriptions(installed)),
            )
    compiler = _which("cl")
    if compiler is not None:
        return {"found": True, "path": compiler, "version": None}
    return {"found": False, "path": None, "version": None}


def _load_json_list(text: str) -> list[object]:
    """Parse a JSON document that must be a list; anything else becomes ``[]``."""
    try:
        payload = json.loads(text.strip().lstrip("\ufeff") or "[]")
    except json.JSONDecodeError:
        _LOGGER.warning("Ignoring a response that is not valid JSON.")
        return []
    return payload if isinstance(payload, list) else []


def collect_toolchains() -> dict[str, object]:
    """Probe every toolchain the Phase 1 benchmarks depend on."""
    python_scripts_dir = Path(sys.executable).parent / "Scripts"
    return {
        "python": probe_command("python", ["--version"], [Path(sys.executable)]),
        "pip": probe_command("pip", ["--version"], [python_scripts_dir / "pip.exe"]),
        "uv": probe_command("uv", ["--version"]),
        "node": probe_command("node", ["--version"]),
        "npm": probe_command("npm", ["--version"]),
        "git": probe_command("git", ["--version"], [GIT_FALLBACK_PATH]),
        "ffmpeg": probe_command("ffmpeg", ["-version"]),
        "cmake": probe_command("cmake", ["--version"]),
        "msvc": probe_msvc(),
        "winget": probe_command("winget", ["--version"]),
    }


# ================================================================================
# Windows audio endpoints
# ================================================================================
_AUDIO_ENDPOINT_QUERY: Final[str] = (
    "Get-CimInstance Win32_SoundDevice | Select-Object Name,Status,Manufacturer | ConvertTo-Json -Compress"
)
# PowerShell writes to pipes in the console code page; force UTF-8 so the
# mandated UTF-8 decoding keeps Unicode device names intact.
_POWERSHELL_UTF8_PREFIX: Final[str] = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
_UNKNOWN_FIELD: Final[str] = "Unknown"


def _powershell_executable() -> str | None:
    for name in ("powershell", "pwsh"):
        resolved = _which(name)
        if resolved is not None:
            return resolved
    fallback = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    return str(fallback) if fallback.is_file() else None


def _endpoint_field(record: dict[str, object], key: str) -> str:
    for actual_key, value in record.items():
        if str(actual_key).lower() == key.lower():
            if isinstance(value, str) and value.strip():
                return value.strip()
            break
    return _UNKNOWN_FIELD


def parse_audio_endpoints_json(raw_json: str) -> list[dict[str, object]]:
    """Normalize ``ConvertTo-Json`` output into a list of endpoint records.

    Windows PowerShell 5.1 emits a bare object for a single device and an array
    for two or more. Empty, blank, malformed or unexpected payloads yield ``[]``.
    """
    text = raw_json.strip().lstrip("\ufeff")
    if not text:
        return []
    try:
        payload: object = json.loads(text)
    except json.JSONDecodeError:
        _LOGGER.warning("Ignoring audio endpoint output that is not valid JSON.")
        return []
    records = payload if isinstance(payload, list) else [payload]
    endpoints: list[dict[str, object]] = []
    for record in records:
        if isinstance(record, dict):
            endpoints.append(
                {
                    "name": _endpoint_field(record, "Name"),
                    "status": _endpoint_field(record, "Status"),
                    "manufacturer": _endpoint_field(record, "Manufacturer"),
                }
            )
    return endpoints


def probe_windows_audio_endpoints() -> list[dict[str, object]]:
    """List the sound devices Windows reports as present and active."""
    if sys.platform != "win32":
        return []
    executable = _powershell_executable()
    if executable is None:
        _LOGGER.warning("PowerShell was not found; audio endpoints cannot be enumerated.")
        return []
    result = run_command(
        [executable, "-NoProfile", "-NonInteractive", "-Command", _POWERSHELL_UTF8_PREFIX + _AUDIO_ENDPOINT_QUERY]
    )
    if result.returncode != 0:
        _LOGGER.warning("Audio endpoint query failed (exit code %d): %s", result.returncode, result.stderr.strip()[:200])
        return []
    return parse_audio_endpoints_json(result.stdout)


# ================================================================================
# ZCode CLI
# ================================================================================
_ZCODE_EXECUTABLE_NAMES: Final[tuple[str, ...]] = ("zcode", "zcode-cli")
_ZCODE_INSTALL_DIR_NAMES: Final[tuple[str, ...]] = ("ZCode", "zcode", "zcode-cli")


def read_pe_subsystem(path: Path) -> int | None:
    """Return the PE subsystem code of ``path``, or ``None`` when it is not a PE image.

    ``IMAGE_SUBSYSTEM_WINDOWS_GUI`` marks a windowed desktop application, which
    cannot serve as a non-interactive console CLI.
    """
    try:
        with path.open("rb") as stream:
            dos_header = stream.read(_DOS_HEADER_SIZE)
            if len(dos_header) < _DOS_HEADER_SIZE or dos_header[:2] != b"MZ":
                return None
            pe_offset = struct.unpack_from("<I", dos_header, _PE_OFFSET_FIELD_OFFSET)[0]
            stream.seek(pe_offset)
            subsystem_offset = 4 + _COFF_HEADER_SIZE + _SUBSYSTEM_OFFSET_IN_OPTIONAL_HEADER
            pe_header = stream.read(subsystem_offset + 2)
            if len(pe_header) < subsystem_offset + 2 or pe_header[:4] != b"PE\0\0":
                return None
            return struct.unpack_from("<H", pe_header, subsystem_offset)[0]
    except OSError as exc:
        _LOGGER.warning("PE header of '%s' is not readable: %s", path, exc)
        return None


def _zcode_search_roots() -> list[Path]:
    """Common Windows install locations that may hold a ``zcode`` executable."""
    roots: list[Path] = []
    for variable in ("LOCALAPPDATA", "APPDATA"):
        base = _env_path(variable)
        if base is not None:
            roots.extend(base / "Programs" / name for name in _ZCODE_INSTALL_DIR_NAMES)
            roots.extend(base / name for name in _ZCODE_INSTALL_DIR_NAMES)
            roots.extend((base / "npm", base))
    for variable in ("ProgramFiles", "ProgramW6432"):
        base = _env_path(variable)
        if base is not None:
            roots.extend(base / name for name in _ZCODE_INSTALL_DIR_NAMES)
            roots.append(base)
    return roots


def _zcode_candidate_paths() -> list[Path]:
    """List ``zcode`` / ``zcode-cli`` executables on ``PATH``, then in the install roots.

    Duplicates are removed case-insensitively so a case-insensitive filesystem
    cannot report the same file twice.
    """
    lookups: list[tuple[str, str | None]] = [(name, None) for name in _ZCODE_EXECUTABLE_NAMES]
    for root in _zcode_search_roots():
        lookups.extend((name, str(root)) for name in _ZCODE_EXECUTABLE_NAMES)
    unique: list[Path] = []
    seen: set[str] = set()
    for name, search_path in lookups:
        resolved = _which(name, search_path)
        if resolved is None:
            continue
        key = os.path.normcase(resolved)
        if key not in seen:
            seen.add(key)
            unique.append(Path(resolved))
    return unique


def probe_zcode_cli() -> dict[str, object]:
    """Decide whether ZCode can be driven without its desktop window.

    ``cli_available`` is ``True`` only when a ``zcode`` / ``zcode-cli`` executable
    answers ``--help`` with exit code ``0`` and some text. A desktop shell
    (``WINDOWS_GUI`` subsystem) is reported in ``details`` but never launched.
    """
    gui_shells: list[str] = []
    rejected: list[str] = []
    for candidate in _zcode_candidate_paths():
        if read_pe_subsystem(candidate) == IMAGE_SUBSYSTEM_WINDOWS_GUI:
            gui_shells.append(str(candidate))
            continue
        result = run_command([str(candidate), "--help"])
        help_line = _first_output_line(result.stdout, result.stderr) if result.returncode == 0 else None
        if help_line:
            return {
                "cli_available": True,
                "executable": str(candidate),
                "recommended_automation_mode": "CLI_BRIDGE",
                "details": f"'{candidate}' answered --help with exit code 0: {help_line}",
            }
        rejected.append(f"'{candidate}' did not answer --help (exit code {result.returncode})")
    reasons = ["No 'zcode' / 'zcode-cli' executable answered --help on PATH or in the common install locations."]
    reasons.extend(rejected)
    if gui_shells:
        reasons.append("GUI desktop shell present but not launched (Windows GUI subsystem): " + "; ".join(gui_shells))
    return {
        "cli_available": False,
        "executable": None,
        "recommended_automation_mode": "GUI_RELAY",
        "details": " ".join(reasons),
    }


# ================================================================================
# Orchestrator
# ================================================================================
AUDIT_TOP_LEVEL_KEYS: Final[tuple[str, ...]] = (
    "timestamp",
    "os",
    "cpu_memory",
    "gpu",
    "toolchains",
    "audio_devices",
    "zcode_automation",
)
TOOLCHAIN_NAMES: Final[tuple[str, ...]] = (
    "python",
    "pip",
    "uv",
    "node",
    "npm",
    "git",
    "ffmpeg",
    "cmake",
    "msvc",
    "winget",
)


def collect_environment_audit(repo_root: Path) -> dict[str, object]:
    """Run every probe and return the audit document in the contract's key order."""
    return {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "os": probe_os(),
        "cpu_memory": probe_cpu_memory(repo_root),
        "gpu": probe_nvidia_gpu(),
        "toolchains": collect_toolchains(),
        "audio_devices": probe_windows_audio_endpoints(),
        "zcode_automation": probe_zcode_cli(),
    }


# ================================================================================
# Schema validation
# ================================================================================
def _is_str(value: object) -> bool:
    return isinstance(value, str)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_optional_str(value: object) -> bool:
    return value is None or isinstance(value, str)


def _is_optional_int(value: object) -> bool:
    return value is None or _is_int(value)


def _is_optional_number(value: object) -> bool:
    return value is None or _is_number(value)


def _is_iso_timestamp(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None


_OS_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "system": _is_str,
    "release": _is_str,
    "version": _is_str,
    "build_number": _is_optional_int,
    "supports_wasapi_process_loopback": _is_bool,
}
_CPU_MEMORY_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "processor": _is_str,
    "logical_cores": _is_int,
    "ram_total_gb": _is_optional_number,
    "disk_d_free_gb": _is_optional_number,
}
_GPU_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "nvidia_smi_found": _is_bool,
    "cuda_version": _is_optional_str,
    "devices": lambda value: isinstance(value, list),
    "vram_headroom_ok": _is_bool,
}
_GPU_DEVICE_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "name": _is_str,
    "vram_total_mb": _is_int,
    "vram_used_mb": _is_int,
    "vram_free_mb": _is_int,
    "driver_version": _is_str,
}
_TOOLCHAIN_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "found": _is_bool,
    "path": _is_optional_str,
    "version": _is_optional_str,
}
_AUDIO_ENDPOINT_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "name": _is_str,
    "status": _is_str,
    "manufacturer": _is_str,
}
_AUTOMATION_MODES: Final[tuple[str, ...]] = ("CLI_BRIDGE", "GUI_RELAY")
_ZCODE_FIELDS: Final[dict[str, Callable[[object], bool]]] = {
    "cli_available": _is_bool,
    "executable": _is_optional_str,
    "recommended_automation_mode": lambda value: value in _AUTOMATION_MODES,
    "details": _is_str,
}


def _validate_record(value: object, fields: dict[str, Callable[[object], bool]], label: str) -> list[str]:
    """Check that ``value`` is an object holding exactly the keys of ``fields``."""
    if not isinstance(value, dict):
        return [f"{label} must be an object, got {type(value).__name__}"]
    errors: list[str] = []
    for key, accept in fields.items():
        if key not in value:
            errors.append(f"{label}.{key} is missing")
        elif not accept(value[key]):
            errors.append(f"{label}.{key} has an invalid value: {repr(value[key])[:80]}")
    unexpected = sorted(set(value) - set(fields))
    if unexpected:
        errors.append(f"{label} has unexpected keys: {', '.join(str(key) for key in unexpected)}")
    return errors


def validate_audit_schema(audit: dict[str, object]) -> list[str]:
    """Return the contract violations of ``audit`` (an empty list means valid)."""
    errors: list[str] = []
    missing = [key for key in AUDIT_TOP_LEVEL_KEYS if key not in audit]
    unexpected = sorted(set(audit) - set(AUDIT_TOP_LEVEL_KEYS))
    if missing:
        errors.append(f"top-level keys are missing: {', '.join(missing)}")
    if unexpected:
        errors.append(f"top-level keys are unexpected: {', '.join(str(key) for key in unexpected)}")
    if not _is_iso_timestamp(audit.get("timestamp")):
        errors.append("timestamp must be an ISO 8601 string with a UTC offset")

    errors += _validate_record(audit.get("os"), _OS_FIELDS, "os")
    errors += _validate_record(audit.get("cpu_memory"), _CPU_MEMORY_FIELDS, "cpu_memory")
    errors += _validate_record(audit.get("gpu"), _GPU_FIELDS, "gpu")
    errors += _validate_record(audit.get("zcode_automation"), _ZCODE_FIELDS, "zcode_automation")

    gpu = audit.get("gpu")
    devices = gpu.get("devices") if isinstance(gpu, dict) else None
    if isinstance(devices, list):
        for index, device in enumerate(devices):
            errors += _validate_record(device, _GPU_DEVICE_FIELDS, f"gpu.devices[{index}]")

    toolchains = audit.get("toolchains")
    if not isinstance(toolchains, dict):
        errors.append("toolchains must be an object")
    else:
        for name in TOOLCHAIN_NAMES:
            errors += _validate_record(toolchains.get(name), _TOOLCHAIN_FIELDS, f"toolchains.{name}")
        extra = sorted(set(toolchains) - set(TOOLCHAIN_NAMES))
        if extra:
            errors.append(f"toolchains has unexpected keys: {', '.join(str(key) for key in extra)}")

    audio_devices = audit.get("audio_devices")
    if not isinstance(audio_devices, list):
        errors.append("audio_devices must be a list")
    else:
        for index, device in enumerate(audio_devices):
            errors += _validate_record(device, _AUDIO_ENDPOINT_FIELDS, f"audio_devices[{index}]")

    zcode = audit.get("zcode_automation")
    if isinstance(zcode, dict):
        executable = zcode.get("executable")
        if zcode.get("cli_available") is True and not isinstance(executable, str):
            errors.append("zcode_automation.executable must be a path when cli_available is true")
        if zcode.get("cli_available") is False and executable is not None:
            errors.append("zcode_automation.executable must be null when cli_available is false")
    return errors


# ================================================================================
# Critical checks
# ================================================================================
def evaluate_critical_checks(
    audit: dict[str, object],
    thresholds: AuditThresholds = DEFAULT_THRESHOLDS,
) -> list[str]:
    """Return one message per failed release gate (an empty list means every gate succeeded).

    Gates: Windows OS, NVIDIA GPU detected, a ``python`` on ``PATH`` that is at
    least ``thresholds.min_python_version``, and at least
    ``thresholds.min_free_disk_gb`` free on the repository volume.
    """
    failures: list[str] = []

    os_info = audit.get("os")
    system = os_info.get("system") if isinstance(os_info, dict) else None
    if not (isinstance(system, str) and system.lower() == "windows"):
        failures.append(f"OS must be Windows, found {system!r}.")

    gpu = audit.get("gpu")
    devices = gpu.get("devices") if isinstance(gpu, dict) else None
    if not (isinstance(devices, list) and devices):
        failures.append("No NVIDIA GPU was detected through nvidia-smi.")

    toolchains = audit.get("toolchains")
    python_probe = toolchains.get("python") if isinstance(toolchains, dict) else None
    python_version: tuple[int, int] | None = None
    if isinstance(python_probe, dict) and python_probe.get("found") is True:
        python_version = parse_python_version(str(python_probe.get("version")))
    if python_version is None:
        failures.append("No python executable was found on PATH, so its version cannot be verified.")
    elif python_version < thresholds.min_python_version:
        failures.append(
            f"Python {python_version[0]}.{python_version[1]} is older than the required "
            f"{thresholds.min_python_version[0]}.{thresholds.min_python_version[1]}."
        )

    cpu_memory = audit.get("cpu_memory")
    free_gb = cpu_memory.get("disk_d_free_gb") if isinstance(cpu_memory, dict) else None
    if not _is_number(free_gb):
        failures.append("Free disk space on the repository volume could not be determined.")
    elif float(free_gb) < thresholds.min_free_disk_gb:
        failures.append(
            f"Free disk space is {float(free_gb):.2f} GB, below the required {thresholds.min_free_disk_gb:.2f} GB."
        )
    return failures


# ================================================================================
# Reporting
# ================================================================================
_SUMMARY_LABEL_WIDTH: Final[int] = 12
_SUMMARY_AUDIO_PREVIEW_COUNT: Final[int] = 3


def _section(audit: dict[str, object], key: str) -> dict[str, object]:
    value = audit[key]
    if not isinstance(value, dict):
        raise TypeError(f"Audit section '{key}' must be an object, got {type(value).__name__}")
    return cast(dict[str, object], value)


def _summary_row(label: str, text: str) -> str:
    return f"{label:<{_SUMMARY_LABEL_WIDTH}}: {text}"


def render_summary(audit: dict[str, object], failures: Sequence[str], output_path: Path) -> str:
    """Render the audit as a compact table that fits on one screen."""
    os_info = _section(audit, "os")
    cpu_memory = _section(audit, "cpu_memory")
    gpu = _section(audit, "gpu")
    toolchains = _section(audit, "toolchains")
    zcode = _section(audit, "zcode_automation")
    thresholds = DEFAULT_THRESHOLDS

    loopback = "SUPPORTED" if os_info["supports_wasapi_process_loopback"] else "NOT SUPPORTED"
    rows: list[str] = [
        "=== ENVIRONMENT AUDIT ===",
        _summary_row("Timestamp", str(audit["timestamp"])),
        _summary_row(
            "OS",
            f"{os_info['system']} {os_info['release']} (version {os_info['version']}, build {os_info['build_number']})",
        ),
        _summary_row(
            "WASAPI",
            f"per-process loopback {loopback} (build {os_info['build_number']}, "
            f"minimum {thresholds.wasapi_loopback_min_build})",
        ),
        _summary_row("CPU", f"{cpu_memory['processor']} ({cpu_memory['logical_cores']} logical cores)"),
        _summary_row("RAM", f"{cpu_memory['ram_total_gb']} GB"),
        _summary_row(
            "Disk",
            f"{cpu_memory['disk_d_free_gb']} GB free on the repository volume "
            f"(minimum {thresholds.min_free_disk_gb:.2f} GB)",
        ),
    ]

    devices = cast(list[dict[str, object]], gpu["devices"])
    if devices:
        for index, device in enumerate(devices):
            rows.append(
                _summary_row(
                    f"GPU {index}",
                    f"{device['name']} | {device['vram_total_mb']} MiB total, {device['vram_used_mb']} MiB used, "
                    f"{device['vram_free_mb']} MiB free | driver {device['driver_version']} | CUDA {gpu['cuda_version'] or 'unknown'}",
                )
            )
        if gpu["vram_headroom_ok"]:
            headroom = (
                f"headroom OK (largest GPU covers the {thresholds.vram_budget_mb} MiB budget "
                f"+ {thresholds.vram_os_reserve_mb} MiB OS reserve)"
            )
        else:
            required_mb = thresholds.vram_budget_mb + thresholds.vram_os_reserve_mb
            headroom = f"headroom INSUFFICIENT (need >= {required_mb} MiB total VRAM)"
        rows.append(_summary_row("VRAM budget", headroom))
    else:
        rows.append(_summary_row("GPU", "NO NVIDIA GPU DETECTED through nvidia-smi"))

    for name in TOOLCHAIN_NAMES:
        probe = cast(dict[str, object], toolchains[name])
        if probe["found"]:
            rows.append(_summary_row(name, str(probe["version"] or "found, version unknown")))
        else:
            rows.append(_summary_row(name, "NOT FOUND"))

    audio_devices = cast(list[dict[str, object]], audit["audio_devices"])
    audio_names = [str(device["name"]) for device in audio_devices]
    if audio_names:
        preview = "; ".join(audio_names[:_SUMMARY_AUDIO_PREVIEW_COUNT])
        if len(audio_names) > _SUMMARY_AUDIO_PREVIEW_COUNT:
            preview += f"; +{len(audio_names) - _SUMMARY_AUDIO_PREVIEW_COUNT} more"
        rows.append(_summary_row("Audio", f"{len(audio_names)} active endpoint(s): {preview}"))
    else:
        rows.append(_summary_row("Audio", "no audio endpoints reported"))

    if zcode["cli_available"]:
        rows.append(
            _summary_row("ZCode CLI", f"AVAILABLE -> {zcode['recommended_automation_mode']} ({zcode['executable']})")
        )
    else:
        rows.append(_summary_row("ZCode CLI", f"NOT AVAILABLE -> {zcode['recommended_automation_mode']}"))

    if failures:
        rows.append(_summary_row("Critical", f"FAILED {len(failures)} of {len(CRITICAL_CHECK_LABELS)} critical checks:"))
        rows.extend(f"  - {failure}" for failure in failures)
    else:
        rows.append(
            _summary_row("Critical", f"all {len(CRITICAL_CHECK_LABELS)} critical checks PASS ({'; '.join(CRITICAL_CHECK_LABELS)})")
        )
    rows.append(_summary_row("Report", str(output_path)))
    return "\n".join(rows)


def _configure_stdio() -> None:
    """Make redirected streams UTF-8 so Unicode device names can never raise on print."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: audit the workstation, write the JSON report and print a summary.

    Exit codes: ``0`` when every critical check passes, ``1`` when at least one
    fails, ``2`` when the audit could not be produced or written.
    """
    parser = argparse.ArgumentParser(description="Audit the workstation and write benchmarks/env_audit.json.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="path of the JSON report (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    _configure_stdio()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    try:
        audit = collect_environment_audit(DEFAULT_REPO_ROOT)
        schema_errors = validate_audit_schema(audit)
        if schema_errors:
            for error in schema_errors:
                print(f"SCHEMA ERROR: {error}", file=sys.stderr)
            return EXIT_AUDIT_FAILED
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # ASCII-escaped JSON is still UTF-8, yet displays correctly even where a
        # reader assumes an ANSI code page (Windows PowerShell 5.1 ``Get-Content``).
        # ``newline="\n"`` keeps the report byte-identical across platforms.
        report_text = json.dumps(audit, indent=2) + "\n"
        args.output.write_text(report_text, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"ERROR: the audit report could not be written: {exc}", file=sys.stderr)
        return EXIT_AUDIT_FAILED

    failures = evaluate_critical_checks(audit)
    print(render_summary(audit, failures, args.output))
    if failures:
        print("CRITICAL CHECKS FAILED:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return EXIT_CRITICAL_CHECKS_FAILED
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
