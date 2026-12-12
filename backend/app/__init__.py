"""Backend package of the Realtime V2V Interpreter.

Holds the package metadata and :func:`register_cuda_dll_dirs`, the Windows-safe
helper that makes the CUDA runtime DLLs shipped by pip wheels
(``nvidia-cublas-cu12`` / ``nvidia-cudnn-cu12``) loadable for ``ctranslate2``
and ``faster-whisper`` without a system-wide CUDA Toolkit.
"""

from __future__ import annotations

import os
import sys
import sysconfig
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Final

__version__: str = "0.1.0"

_NVIDIA_PACKAGE_DIR: Final[str] = "nvidia"
_NVIDIA_BIN_DIR: Final[str] = "bin"

# ``os.add_dll_directory()`` returns a handle object, and Windows drops the
# directory from the DLL search path as soon as that handle is garbage-collected.
# The handles therefore have to stay referenced for the lifetime of the process.
_CUDA_DLL_DIR_HANDLES: list[AbstractContextManager[None]] = []
_CUDA_DLL_DIRS: list[Path] = []


def site_packages_dir(venv_root: Path | None = None) -> Path:
    """Return the ``site-packages`` directory of the active environment or of ``venv_root``."""
    if venv_root is None:
        return Path(sysconfig.get_path("purelib"))
    if sys.platform == "win32":
        return Path(venv_root) / "Lib" / "site-packages"
    python_dir = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return Path(venv_root) / "lib" / python_dir / "site-packages"


def find_cuda_dll_dirs(venv_root: Path | None = None) -> list[Path]:
    """List the existing ``site-packages/nvidia/*/bin`` directories, sorted by package name.

    A missing ``nvidia`` tree simply yields an empty list.
    """
    nvidia_dir = site_packages_dir(venv_root) / _NVIDIA_PACKAGE_DIR
    if not nvidia_dir.is_dir():
        return []
    bin_dirs = [
        child / _NVIDIA_BIN_DIR
        for child in nvidia_dir.iterdir()
        if (child / _NVIDIA_BIN_DIR).is_dir()
    ]
    return sorted(bin_dirs, key=lambda path: path.parent.name.lower())


def _normalized_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _prepend_to_path(directory: Path) -> None:
    """Put ``directory`` at the front of ``PATH`` and drop any older copy of it."""
    directory_key = _normalized_key(directory)
    remaining = [
        entry
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry and _normalized_key(Path(entry)) != directory_key
    ]
    os.environ["PATH"] = os.pathsep.join([str(directory), *remaining])


def register_cuda_dll_dirs(venv_root: Path | None = None) -> list[Path]:
    """Make the pip-installed CUDA runtime DLLs loadable and return where they live.

    Locates every existing ``site-packages/nvidia/*/bin`` directory (for example
    ``cublas/bin`` and ``cudnn/bin``) of the active environment, or of
    ``venv_root`` when one is given. On Windows each new directory is registered
    with ``os.add_dll_directory()`` and prepended to ``PATH``; the directory
    handles are kept alive in a module-level list so the Windows loader keeps
    them for the whole process lifetime.

    The call is idempotent: repeated calls neither duplicate ``PATH`` entries
    nor leak handles. It returns every directory registered so far, so call it
    once at process start, before ``ctranslate2`` is imported and before worker
    threads exist (editing ``os.environ`` is not thread-safe on Windows). Other
    platforms need no registration because the wheels carry their own rpath, so
    they only get the discovered directories.
    """
    discovered = find_cuda_dll_dirs(venv_root)
    if sys.platform != "win32":
        return discovered
    already_registered = {_normalized_key(path) for path in _CUDA_DLL_DIRS}
    for dll_dir in discovered:
        if _normalized_key(dll_dir) in already_registered:
            continue
        _CUDA_DLL_DIR_HANDLES.append(os.add_dll_directory(str(dll_dir)))
        _prepend_to_path(dll_dir)
        _CUDA_DLL_DIRS.append(dll_dir)
    return list(_CUDA_DLL_DIRS)
