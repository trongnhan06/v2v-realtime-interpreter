"""Smoke tests for the P0-T02 toolchain on the real workstation.

Covers the Python 3.12 ``.venv``, the CUDA runtime DLL discovery helper, CUDA
visibility for ``ctranslate2``, the CPU-only ``onnxruntime`` build, ``pynvml``
GPU discovery, the core library imports and the isolated prebuilt
``models/llama-bin/llama-server.exe``. Nothing is mocked: every test talks to the
real interpreter, driver and binary.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest tests\\test_toolchain_setup.py -v
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import psutil
import pynvml
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app  # noqa: E402  (the path bootstrap must run before the backend package import)

LLAMA_BIN_DIR = REPO_ROOT / "models" / "llama-bin"
LLAMA_SERVER_EXE = LLAMA_BIN_DIR / "llama-server.exe"
LLAMA_SERVER_TIMEOUT_S = 60
LLAMA_SERVER_PROCESS_NAME = "llama-server.exe"
CUDA_DEVICE_LINE = re.compile(
    r"^\s*(?:Device\s+\d+:\s*)?CUDA\d*\s*:\s*\S", re.IGNORECASE | re.MULTILINE
)
GPU_NAME_FRAGMENT = "RTX 3050"
MIN_VRAM_MB = 6000
BYTES_PER_MB = 1024 * 1024
RELEASE_INFO_KEYS = {"tag", "server_asset", "cudart_asset", "installed_at"}

CORE_IMPORTS = (
    "fastapi",
    "uvicorn",
    "httpx",
    "pydantic",
    "sounddevice",
    "soundfile",
    "pycaw",
    "comtypes",
    "faster_whisper",
    "capture_system_or_process_audio",
)

requires_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only toolchain")


@pytest.fixture(scope="session", autouse=True)
def cuda_dll_dirs() -> list[Path]:
    """Register the pip-installed CUDA runtime DLLs before any CUDA library loads."""
    return app.register_cuda_dll_dirs()


def run_llama_server(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the installed ``llama-server.exe`` and always return instead of raising."""
    return subprocess.run(
        [str(LLAMA_SERVER_EXE), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=LLAMA_SERVER_TIMEOUT_S,
        check=False,
    )


def llama_server_processes() -> list[int]:
    running = []
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() == LLAMA_SERVER_PROCESS_NAME:
            running.append(process.pid)
    return running


def test_interpreter_is_the_project_python_312_venv() -> None:
    assert sys.version_info[:2] == (3, 12)
    assert sys.prefix != sys.base_prefix
    assert Path(sys.prefix).resolve() == (REPO_ROOT / ".venv").resolve()


@requires_windows
def test_register_cuda_dll_dirs_is_idempotent_and_keeps_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "_CUDA_DLL_DIR_HANDLES", [])
    monkeypatch.setattr(app, "_CUDA_DLL_DIRS", [])
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    nvidia_dir = tmp_path / "Lib" / "site-packages" / "nvidia"
    for package in ("cublas", "cudnn"):
        (nvidia_dir / package / "bin").mkdir(parents=True)
    (nvidia_dir / "no_bin" / "lib").mkdir(parents=True)

    first = app.register_cuda_dll_dirs(tmp_path)
    second = app.register_cuda_dll_dirs(tmp_path)

    expected = [nvidia_dir / "cublas" / "bin", nvidia_dir / "cudnn" / "bin"]
    assert first == expected
    assert second == expected
    assert len(app._CUDA_DLL_DIR_HANDLES) == len(expected)
    path_entries = os.environ["PATH"].split(os.pathsep)
    assert {os.path.normcase(entry) for entry in path_entries[: len(expected)]} == {
        os.path.normcase(str(dll_dir)) for dll_dir in expected
    }
    for dll_dir in expected:
        assert path_entries.count(str(dll_dir)) == 1


@requires_windows
def test_register_cuda_dll_dirs_tolerates_missing_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "_CUDA_DLL_DIR_HANDLES", [])
    monkeypatch.setattr(app, "_CUDA_DLL_DIRS", [])
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    path_before = os.environ["PATH"]
    (tmp_path / "Lib" / "site-packages" / "nvidia" / "cublas" / "lib").mkdir(parents=True)

    assert app.register_cuda_dll_dirs(tmp_path / "missing-venv") == []
    assert app.register_cuda_dll_dirs(tmp_path) == []

    assert app._CUDA_DLL_DIR_HANDLES == []
    assert os.environ["PATH"] == path_before


@requires_windows
def test_real_cuda_runtime_dll_dirs_are_discovered(cuda_dll_dirs: list[Path]) -> None:
    package_names = {dll_dir.parent.name for dll_dir in cuda_dll_dirs}
    assert {"cublas", "cudnn"} <= package_names
    for dll_dir in cuda_dll_dirs:
        assert dll_dir.is_dir()
        assert any(dll_dir.glob("*.dll")), f"{dll_dir} holds no DLL"


def test_ctranslate2_sees_the_cuda_gpu() -> None:
    ctranslate2 = importlib.import_module("ctranslate2")
    assert ctranslate2.get_cuda_device_count() >= 1


def test_onnxruntime_is_cpu_only() -> None:
    onnxruntime = importlib.import_module("onnxruntime")
    providers = onnxruntime.get_available_providers()
    assert "CPUExecutionProvider" in providers
    assert "CUDAExecutionProvider" not in providers
    assert importlib.metadata.packages_distributions()["onnxruntime"] == ["onnxruntime"]
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.version("onnxruntime-gpu")


def nvml_device_name(handle: object) -> str:
    """Return the GPU name for ``handle``; older nvidia-ml-py releases return bytes."""
    raw_name = pynvml.nvmlDeviceGetName(handle)
    if isinstance(raw_name, bytes):
        return raw_name.decode("utf-8", errors="replace")
    return str(raw_name)


def test_pynvml_detects_the_rtx_3050() -> None:
    pynvml.nvmlInit()
    try:
        assert pynvml.nvmlDeviceGetCount() >= 1
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        assert GPU_NAME_FRAGMENT in nvml_device_name(handle)
        memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
        assert memory.total >= MIN_VRAM_MB * BYTES_PER_MB
    finally:
        pynvml.nvmlShutdown()


@pytest.mark.parametrize("module_name", CORE_IMPORTS)
def test_core_library_imports(module_name: str) -> None:
    assert importlib.import_module(module_name) is not None


def test_llama_cpp_python_is_not_installed() -> None:
    assert importlib.util.find_spec("llama_cpp") is None


def test_pip_reports_no_broken_requirements() -> None:
    check = subprocess.run(
        [sys.executable, "-m", "pip", "check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_llama_server_exe_is_installed_with_release_info() -> None:
    assert LLAMA_SERVER_EXE.is_file()
    release_info = json.loads((LLAMA_BIN_DIR / "release_info.json").read_text(encoding="utf-8"))
    assert set(release_info) == RELEASE_INFO_KEYS
    assert release_info["server_asset"].endswith(".zip")
    assert release_info["cudart_asset"].startswith("cudart-")


def test_llama_server_reports_its_version() -> None:
    version = run_llama_server("--version")
    assert version.returncode == 0, version.stdout + version.stderr
    assert (version.stdout + version.stderr).strip()


def test_llama_server_lists_the_rtx_3050_cuda_device() -> None:
    devices = run_llama_server("--list-devices")
    output = devices.stdout + devices.stderr
    assert devices.returncode == 0, output
    assert CUDA_DEVICE_LINE.search(output), output
    assert GPU_NAME_FRAGMENT in output


def test_no_llama_server_process_is_left_running() -> None:
    assert llama_server_processes() == []
