"""Release-gate tests for the 1-Click launcher, the 1-Click stop and delivery documentation.

The suite is deterministic and offline: it validates the PowerShell 5.1 AST of
``scripts/start_app.ps1``, the smart stale-session reclaim, the two batch wrappers,
the end-user guide and the README against the real ``v1.3-semantic-prosody`` architecture
and metrics.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BATCH_PATH = ROOT / "start_interpreter.bat"
STOP_PATH = ROOT / "stop_interpreter.bat"
SCRIPT_PATH = ROOT / "scripts" / "start_app.ps1"
USER_GUIDE_PATH = ROOT / "USER_GUIDE.md"
README_PATH = ROOT / "README.md"

POWERSHELL = shutil.which("powershell")
requires_powershell = pytest.mark.skipif(
    POWERSHELL is None, reason="Windows PowerShell 5.1 is required for the AST syntax gate"
)


def _read(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    assert "\x00" not in text, f"{path.name} must be plain UTF-8 text"
    return text


def _powershell_parse_errors(path: Path) -> list[str]:
    command = (
        "$tokens = $null; $errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{path}', "
        "[ref]$tokens, [ref]$errors); "
        "if (@($errors).Count -eq 0) { 'PARSE_OK' } else { "
        "$errors | ForEach-Object { "
        "'LINE ' + $_.Extent.StartLineNumber + ': ' + $_.Message }; exit 1 }"
    )
    completed = subprocess.run(
        [str(POWERSHELL), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if completed.returncode == 0 and completed.stdout.strip() == "PARSE_OK":
        return []
    return [line for line in completed.stdout.splitlines() if line.strip()]


def test_launcher_and_docs_exist_as_clean_utf8_files() -> None:
    for path in (BATCH_PATH, STOP_PATH, SCRIPT_PATH, USER_GUIDE_PATH, README_PATH):
        assert path.is_file(), f"missing delivery file: {path}"
    assert len(_read(SCRIPT_PATH).splitlines()) > 200
    assert _read(USER_GUIDE_PATH).startswith("# HƯỚNG DẪN SỬ DỤNG")
    assert "v1.7-turbo-diarization-world" in _read(README_PATH)
    assert "v1.6-studio-flow" in _read(README_PATH)
    assert "v1.5-cabin-interpreter" in _read(README_PATH)
    assert "v1.4-elastic-edge" in _read(README_PATH)
    assert "v1.2-subsecond-complete" in _read(README_PATH)


@requires_powershell
def test_start_app_parses_with_zero_windows_powershell_5_1_errors() -> None:
    errors = _powershell_parse_errors(SCRIPT_PATH)
    assert errors == [], f"start_app.ps1 has PowerShell parse errors: {errors}"


def test_start_app_declares_every_documented_parameter() -> None:
    script = _read(SCRIPT_PATH)
    for declaration in (
        "[int]$SidecarPort = 8001",
        "[int]$WebPort = 5000",
        "[switch]$NoBrowser",
        "[switch]$SkipBuild",
        "[switch]$SmokeTest",
        "[int]$StartupTimeoutSeconds = 90",
    ):
        assert declaration in script, f"missing parameter: {declaration}"


def test_start_app_boots_sidecar_and_waits_for_all_four_engines() -> None:
    script = _read(SCRIPT_PATH)
    assert "'-m', 'uvicorn', 'app.main:app'" in script
    assert "'--app-dir', $SidecarDir" in script
    assert "http://127.0.0.1:$SidecarPort/api/health" in script
    assert "llamaServerReady" in script
    assert "$StartupTimeoutSeconds" in script
    assert "Get-LogTail -Path $SidecarErrLog -Lines 20" in script


def test_start_app_runs_the_release_dll_with_the_sidecar_environment() -> None:
    script = _read(SCRIPT_PATH)
    assert "bin\\Release\\net8.0\\V2VInterpreter.Web.dll" in script
    assert "-WorkingDirectory $WebProjectDir" in script
    assert "$env:Sidecar__BaseUrl = \"http://127.0.0.1:$SidecarPort\"" in script
    assert "$env:ASPNETCORE_ENVIRONMENT = 'Production'" in script
    assert "'--urls', \"http://localhost:$WebPort\"" in script
    assert "dotnet build $SolutionPath --configuration Release --nologo" in script


def test_start_app_guarantees_cleanup_of_both_process_trees() -> None:
    script = _read(SCRIPT_PATH)
    assert "finally {" in script
    assert "http://127.0.0.1:$SidecarPort/api/session/stop" in script
    assert "taskkill.exe /PID $processId /T /F" in script
    assert "Get-Process -Name 'llama-server'" in script
    assert "Stop-Process -Force" in script
    assert "Wait-PortsFree -Ports @($SidecarPort, $WebPort)" in script
    assert "New-Item -ItemType Directory -Path $LogDir -Force" in script
    assert (
        "LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200" in script
    )


def test_start_app_reclaims_only_own_stale_processes_on_busy_ports() -> None:
    script = _read(SCRIPT_PATH)
    assert "function Test-IsOwnAppProcess" in script
    assert "Get-CimInstance Win32_Process" in script
    assert "function Get-PortOwnerProcessIds" in script
    assert "Get-NetTCPConnection -State Listen -LocalPort $Port" in script
    assert "taskkill.exe /PID ' + $ownProcessId + ' /T /F >nul 2>&1" in script
    assert "Stop-Process -Id $ownProcessId -Force" in script
    assert "Invoke-HttpPost -Url $SessionStopUrl" in script
    assert "Wait-PortsFree -Ports ([int[]]$busyPorts.ToArray()) -TimeoutSeconds 8" in script
    assert "Phat hien phien cu con sot -> da tu dong don sach de khoi dong lai." in script
    assert "v1.7-turbo-diarization-world (Localhost)" in script


def test_launcher_never_uses_node_tooling_or_posix_shellisms() -> None:
    combined = (_read(SCRIPT_PATH) + "\n" + _read(BATCH_PATH) + "\n" + _read(STOP_PATH)).lower()
    for forbidden in ("npm", "vite", "yarn", "pnpm", "node_modules", "&&", "||", "rm -rf", "grep"):
        assert forbidden not in combined, f"launcher must not contain {forbidden!r}"
    assert "node " not in combined


def test_batch_wrapper_launches_powershell_and_never_pauses_in_smoke_mode() -> None:
    batch = _read(BATCH_PATH)
    assert batch.startswith("@echo off")
    assert "setlocal" in batch
    assert "chcp 65001 >nul" in batch
    assert '%~dp0scripts\\start_app.ps1' in batch
    assert "powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File" in batch
    assert "if not defined SMOKE_TEST pause" in batch
    assert "exit /b %EXIT_CODE%" in batch


def test_stop_wrapper_stops_only_own_stack_and_restores_volume() -> None:
    batch = _read(STOP_PATH)
    assert batch.startswith("@echo off")
    assert "setlocal" in batch
    assert "chcp 65001 >nul" in batch
    assert "-Silent" in batch
    assert "api/session/stop" in batch
    assert "Get-NetTCPConnection -State Listen -LocalPort $port" in batch
    assert "app.main:app" in batch
    assert "v2vinterpreter.web.dll" in batch
    assert "taskkill.exe /PID $ownerId /T /F" in batch
    assert "[OK] Da tat sach toan bo ung dung Phien Dich (0 tien trinh sot)." in batch
    assert 'if not defined SILENT pause' in batch


def test_user_guide_covers_the_complete_end_user_workflow() -> None:
    guide = _read(USER_GUIDE_PATH)
    for required in (
        "start_interpreter.bat",
        "stop_interpreter.bat",
        "v1.7-turbo-diarization-world",
        "v1.6-studio-flow",
        "v1.5-cabin-interpreter",
        "v1.4-elastic-edge",
        "v1.2-subsecond-complete",
        "Văn bản liền mạch",
        "Dạng thẻ chi tiết",
        "Hiện bản gốc",
        "Giọng đọc bản dịch",
        "Phân biệt người nói",
        "Nói song song",
        "setup_world_models.ps1",
        "Ứng dụng Windows",
        "Tab trình duyệt",
        "Micro",
        "Tự giảm âm",
        "Ngắt câu đang đọc",
        "Từ điển chuyên ngành",
        "Tên riêng cần giữ nguyên",
        "Theo mặc định hệ thống Windows",
        "Mới nhất trên cùng",
        "Độ trễ loa",
        "1.0x → 1.55x",
        ".SRT",
        "Demo 3 phút",
        "Xử lý sự cố thường gặp",
        "Ctrl + C",
        "2740",
        "592",
        "583",
    ):
        assert required in guide, f"USER_GUIDE.md is missing {required!r}"


def test_readme_documents_the_shipped_architecture_and_real_metrics() -> None:
    readme = _read(README_PATH)
    for required in (
        "v1.7-turbo-diarization-world",
        "v1.6-studio-flow",
        "v1.5-cabin-interpreter",
        "v1.4-elastic-edge",
        "v1.2-subsecond-complete",
        "Văn bản liền mạch",
        "Dạng thẻ chi tiết",
        "Giọng đọc bản dịch",
        "Phân biệt người nói",
        "Nói song song",
        "setup_world_models.ps1",
        "Blazor Interactive Server",
        "127.0.0.1:8001",
        "http://localhost:5000",
        "start_interpreter.bat",
        "stop_interpreter.bat",
        "USER_GUIDE.md",
        "1.0x → 1.55x",
        "72.75–85.27 ms",
        "2740",
        "592",
        "583",
        "5/5 PASS",
    ):
        assert required in readme, f"README.md is missing {required!r}"


def test_delivery_files_contain_no_placeholders() -> None:
    # Built from fragments so this test file never trips a repo-wide placeholder audit.
    markers = (
        "TO" + "DO",
        "FIX" + "ME",
        "Not" + "Implemented" + "Exception",
        "Not" + "Implemented" + "Error",
    )
    for path in (BATCH_PATH, STOP_PATH, SCRIPT_PATH, USER_GUIDE_PATH, README_PATH):
        text = _read(path)
        for marker in markers:
            assert marker not in text, f"{path.name} contains placeholder {marker!r}"
