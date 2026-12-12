# Execution Report: P0-T02

- **Task ID:** P0-T02
- **Attempt:** 1
- **Status Claimed:** READY_FOR_REVIEW
- **Timestamp:** 2026-12-12 12:08

## 1. Summary of Changes

1. **`D:\BTL\.venv` (git-ignored runtime directory).** Created with `py -3.12 -m venv D:\BTL\.venv` →
   **Python 3.12.10**; `pip` upgraded 25.0.1 → **26.3.1**, `wheel` → **0.48.0**. Every later Python command used
   `D:\BTL\.venv\Scripts\python.exe`.
2. **`backend/requirements.txt` (created).** The four groups of Work Order §5.2 with the exact bounds given there,
   plus two additions GLM made on evidence:
   `capture-system-or-process-audio>=1.4.1,<2.0` (the cp312 wheel probe was positive, see S3) and major-version
   caps for the two CUDA runtime wheels (`nvidia-cublas-cu12>=12.4,<13.0`, `nvidia-cudnn-cu12>=9.0,<10.0`), which
   Work Order listed unbounded although it asked for version-bounded dependencies.
   Installed with `--only-binary=:all:`: **58 packages, all from wheels (58 wheel downloads), 0 source builds** (S1).
3. **`backend/pyproject.toml` (created).** PEP 621 `[project]` (`name = "v2v-realtime-interpreter"`,
   `requires-python = ">=3.12,<3.13"`), `[tool.ruff]` (`target-version = "py312"`, `line-length = 100`,
   `select = ["E", "F", "I", "UP", "B", "SIM"]`), `[tool.pytest.ini_options]` (`testpaths = ["../tests"]`,
   `asyncio_mode = "auto"`, `pythonpath = ["."]`) plus `asyncio_default_fixture_loop_scope = "function"` (Note 3).
4. **`backend/app/__init__.py` (created).** `__version__ = "0.1.0"`, `site_packages_dir()`, `find_cuda_dll_dirs()`
   and `register_cuda_dll_dirs(venv_root: Path | None = None) -> list[Path]`: locates the existing
   `site-packages/nvidia/*/bin` directories, registers each new one on Windows with `os.add_dll_directory()`,
   prepends it to `PATH` (de-duplicated), keeps the returned directory handles in a module-level list so they are
   never garbage-collected, and is idempotent across repeated calls.
5. **`scripts/setup_llama_server.ps1` (created).** Idempotent installer of the official prebuilt Windows x64 CUDA
   `llama.cpp` server into git-ignored `D:\BTL\models\llama-bin\` with the contracted parameters
   (`-InstallDir`, `-ReleaseTag`, `-Force`), steps 1–5 of Work Order §5.5 and cleanup in `finally`.
6. **`tests/test_toolchain_setup.py` (created).** 23 real-hardware smoke tests (nothing mocked) covering all
   seven items of Work Order §5.6.

**Result at a glance (real values from this workstation):**

| Item | Result |
|---|---|
| `.venv` interpreter | `Python 3.12.10`, pip `26.3.1`, wheel `0.48.0` |
| Dependencies | 58 + 1 packages, all prebuilt wheels (`cp312`, `abi3`, `py3-none`); `pip list` shows 62 entries incl. pip/wheel/packaging; `pip check`: no broken requirements |
| GPU stack | `ctranslate2 4.9.2` → `cuda_device_count = 1`; `nvidia-cublas-cu12 12.9.2.10`, `nvidia-cudnn-cu12 9.29.0.40` |
| CPU-only ONNX | `onnxruntime 1.32.0` → providers `['AzureExecutionProvider', 'CPUExecutionProvider']`, no CUDA provider |
| Loopback wheel | `capture-system-or-process-audio 1.4.1` (`cp311-abi3-win_amd64`), imports OK |
| `llama-server.exe` | release `b13171`, CUDA 12.4 build, `1.1.1-dev (build 13171, commit 88405c1af)` |
| `--list-devices` | `CUDA0: NVIDIA GeForce RTX 3050 6GB Laptop GPU (6143 MiB, 5161 MiB free)` |
| Tests | **85 passed, 21 subtests passed** (23 toolchain + 62 env-audit) |
| Lint | `ruff check` → `All checks passed!` |

## 2. Modified / Created Files

| File Path | Action (Created/Modified) | Purpose |
|---|---|---|
| `backend/requirements.txt` | Created | Version-bounded, wheel-only backend dependencies |
| `backend/pyproject.toml` | Created | PEP 621 metadata + `ruff` and `pytest` configuration |
| `backend/app/__init__.py` | Created | Package metadata + Windows-safe `register_cuda_dll_dirs()` |
| `scripts/setup_llama_server.ps1` | Created | Idempotent download + verification of prebuilt CUDA `llama-server.exe` |
| `tests/test_toolchain_setup.py` | Created | 23 toolchain smoke tests on real hardware |
| `.venv\` | Created (git-ignored runtime) | Python 3.12.10 virtual environment, 2,441.6 MB |
| `models\llama-bin\` | Created (git-ignored runtime) | `llama-server.exe` + CUDA 12.4 runtime DLLs, 1,389.9 MB / 57 files |
| `.ai-ops/reports/P0_T02_REPORT.md` | Created | This report (allowed touchpoint) |
| `.ai-ops/PROGRESS_LOG.md` | Appended only | `[START]`, `[CHECKPOINT]` ×2, `[SUBMIT]` (allowed touchpoint) |
| `.ai-ops/STATE.json` | Modified (1 field) | `"next_actor": "GLM"` → `"NEON"` at submit (allowed touchpoint) |

No other repository file was created or modified. No model weights were downloaded, `onnxruntime-gpu` and
`llama-cpp-python` are not installed, no package was compiled from source, no `git commit` / `tag` / `push` was run.

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

**Execution environment (disclosed).** Every command below was executed on the real workstation on the final code,
from `D:\BTL` as working directory, with the session `PATH` reset to the registry `Machine` + `User` values (matching
a freshly opened PowerShell window) and `PYTHONDONTWRITEBYTECODE=1`. To rule out transcription errors, the outputs
were captured verbatim by a temporary Python harness in `%TEMP%` (deleted afterwards) that ran each command through
`subprocess` with stderr merged into stdout; the same commands were also run by hand through `powershell.exe`
(Windows PowerShell 5.1.26100.9818) with the same results. Command lines are exactly those of Work Order §7.
The git-ignored `.pytest_cache` / `.ruff_cache` directories that pytest and ruff write were removed again before the
self-audit (S9).

### Command 1a: `D:\BTL\.venv\Scripts\python.exe --version`
- **Exit Code:** `0`
```text
Python 3.12.10
```

### Command 1b: `D:\BTL\.venv\Scripts\python.exe -m pip list`
- **Exit Code:** `0`
```text
Package                         Version
------------------------------- ----------
annotated-doc                   0.0.7
annotated-types                 0.8.0
anyio                           4.16.0
av                              19.0.2
capture-system-or-process-audio 1.4.1
certifi                         2026.11.20
cffi                            2.1.1
click                           8.5.1
colorama                        0.4.6
comtypes                        1.5.0
ctranslate2                     4.9.2
fastapi                         0.168.0
faster-whisper                  1.2.1
filelock                        4.5.1
flatbuffers                     26.12.11
fsspec                          2026.9.0
h11                             0.16.0
hf-xet                          1.8.2
httpcore                        1.0.9
httpcore2                       2.18.1
httptools                       0.9.0
httpx                           0.29.0
httpx2                          2.18.1
huggingface_hub                 2.7.0
idna                            3.22
iniconfig                       2.3.1
numpy                           2.5.5
nvidia-cublas-cu12              12.9.2.10
nvidia-cuda-nvrtc-cu12          12.9.86
nvidia-cudnn-cu12               9.29.0.40
nvidia-ml-py                    13.620.70
onnxruntime                     1.32.0
opentelemetry-api               1.46.1
packaging                       26.4
pip                             26.3.1
pluggy                          1.7.0
protobuf                        7.37.0
psutil                          7.2.2
pycaw                           20260927
pycparser                       3.12
pydantic                        2.14.4
pydantic_core                   2.50.5
pydantic-settings               2.16.4
Pygments                        2.21.0
pytest                          9.2.0
pytest-asyncio                  1.5.0
python-dotenv                   1.2.4
PyYAML                          6.0.4
ruff                            0.17.7
scipy                           1.18.1
sounddevice                     0.5.6
soundfile                       0.14.0
starlette                       1.10.0
tokenizers                      0.23.3
tqdm                            4.70.1
truststore                      0.10.5
typing_extensions               4.16.0
typing-inspection               0.4.5
uvicorn                         0.56.0
watchfiles                      1.3.0
websockets                      17.4
wheel                           0.48.0
```

### Command 2a: `powershell -ExecutionPolicy Bypass -File D:\BTL\scripts\setup_llama_server.ps1`
- **Exit Code:** `0`
```text
{
    "tag":  "b13171",
    "server_asset":  "llama-b13171-bin-win-cuda-12.4-x64.zip",
    "cudart_asset":  "cudart-llama-bin-win-cuda-12.4-x64.zip",
    "installed_at":  "2026-12-12T11:56:40+07:00"
}

[llama-server] Already installed and healthy at 'D:\BTL\models\llama-bin\llama-server.exe' (release b13171; use -Force to reinstall).
[llama-server] --version (exit 0): version: 1.1.1-dev (build 13171, commit 88405c1af)
built with Clang 22.1.8 for Windows x86_64
[llama-server] --list-devices (exit 0):
Available devices:
  CUDA0: NVIDIA GeForce RTX 3050 6GB Laptop GPU (6143 MiB, 5161 MiB free)
[llama-server] CUDA device(s) enumerated: 1
[llama-server] SUCCESS: CUDA device detected by 'D:\BTL\models\llama-bin\llama-server.exe' (release b13171).
```
The binary was already installed, so this is the contracted idempotent early-exit path. The full download →
extract → verify path of the same final script is evidenced by the `-Force` run in S4.

### Command 2b: `& D:\BTL\models\llama-bin\llama-server.exe --version`
- **Exit Code:** `0`
```text
version: 1.1.1-dev (build 13171, commit 88405c1af)
built with Clang 22.1.8 for Windows x86_64
```

### Command 2c: `& D:\BTL\models\llama-bin\llama-server.exe --list-devices`
- **Exit Code:** `0`
```text
Available devices:
  CUDA0: NVIDIA GeForce RTX 3050 6GB Laptop GPU (6143 MiB, 5161 MiB free)
```

### Command 3: `D:\BTL\.venv\Scripts\python.exe -m pytest D:\BTL\tests\test_toolchain_setup.py D:\BTL\tests\test_env_audit.py -v`
- **Exit Code:** `0`
```text
D:\BTL\.venv\Lib\site-packages\pytest_asyncio\plugin.py:306: PytestDeprecationWarning: The configuration option "asyncio_default_fixture_loop_scope" is unset.
The event loop scope for asynchronous fixtures will default to the fixture scope. Future versions of pytest-asyncio will default the loop scope for asynchronous fixtures to "function" scope. Set the default fixture loop scope explicitly in order to avoid unexpected behavior in the future. Valid fixture loop scopes are: "function", "class", "module", "package", "session". Set it to "fixture-scope" to keep the current behavior.

  warnings.warn(PytestDeprecationWarning(_DEFAULT_FIXTURE_LOOP_SCOPE_UNSET))
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- D:\BTL\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\BTL
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.STRICT, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 85 items

tests/test_toolchain_setup.py::test_interpreter_is_the_project_python_312_venv PASSED [  1%]
tests/test_toolchain_setup.py::test_register_cuda_dll_dirs_is_idempotent_and_keeps_handles PASSED [  2%]
tests/test_toolchain_setup.py::test_register_cuda_dll_dirs_tolerates_missing_directories PASSED [  3%]
tests/test_toolchain_setup.py::test_real_cuda_runtime_dll_dirs_are_discovered PASSED [  4%]
tests/test_toolchain_setup.py::test_ctranslate2_sees_the_cuda_gpu PASSED [  5%]
tests/test_toolchain_setup.py::test_onnxruntime_is_cpu_only PASSED       [  7%]
tests/test_toolchain_setup.py::test_pynvml_detects_the_rtx_3050 PASSED   [  8%]
tests/test_toolchain_setup.py::test_core_library_imports[fastapi] PASSED [  9%]
tests/test_toolchain_setup.py::test_core_library_imports[uvicorn] PASSED [ 10%]
tests/test_toolchain_setup.py::test_core_library_imports[httpx] PASSED   [ 11%]
tests/test_toolchain_setup.py::test_core_library_imports[pydantic] PASSED [ 12%]
tests/test_toolchain_setup.py::test_core_library_imports[sounddevice] PASSED [ 14%]
tests/test_toolchain_setup.py::test_core_library_imports[soundfile] PASSED [ 15%]
tests/test_toolchain_setup.py::test_core_library_imports[pycaw] PASSED   [ 16%]
tests/test_toolchain_setup.py::test_core_library_imports[comtypes] PASSED [ 17%]
tests/test_toolchain_setup.py::test_core_library_imports[faster_whisper] PASSED [ 18%]
tests/test_toolchain_setup.py::test_core_library_imports[capture_system_or_process_audio] PASSED [ 20%]
tests/test_toolchain_setup.py::test_llama_cpp_python_is_not_installed PASSED [ 21%]
tests/test_toolchain_setup.py::test_pip_reports_no_broken_requirements PASSED [ 22%]
tests/test_toolchain_setup.py::test_llama_server_exe_is_installed_with_release_info PASSED [ 23%]
tests/test_toolchain_setup.py::test_llama_server_reports_its_version PASSED [ 24%]
tests/test_toolchain_setup.py::test_llama_server_lists_the_rtx_3050_cuda_device PASSED [ 25%]
tests/test_toolchain_setup.py::test_no_llama_server_process_is_left_running PASSED [ 27%]
tests/test_env_audit.py::NvidiaSmiParserTests::test_parse_csv_keeps_valid_gpus_and_drops_malformed_lines PASSED [ 28%]
tests/test_env_audit.py::NvidiaSmiParserTests::test_parse_csv_of_empty_text_returns_no_devices PASSED [ 29%]
tests/test_env_audit.py::NvidiaSmiParserTests::test_parse_csv_single_gpu_from_real_output PASSED [ 30%]
tests/test_env_audit.py::CudaVersionParserTests::test_legacy_label_wins_when_banner_has_both PASSED [ 31%]
tests/test_env_audit.py::CudaVersionParserTests::test_parse_banner_without_cuda_label_returns_none PASSED [ 32%]
tests/test_env_audit.py::CudaVersionParserTests::test_parse_cuda_umd_version_label_from_real_driver_610_banner PASSED [ 34%]
tests/test_env_audit.py::CudaVersionParserTests::test_parse_legacy_cuda_version_label PASSED [ 35%]
tests/test_env_audit.py::AudioEndpointParserTests::test_array_stays_a_list_of_the_same_length PASSED [ 36%]
tests/test_env_audit.py::AudioEndpointParserTests::test_byte_order_mark_before_a_single_object_is_tolerated PASSED [ 37%]
tests/test_env_audit.py::AudioEndpointParserTests::test_empty_blank_and_malformed_payloads_return_no_endpoints 
tests/test_env_audit.py::AudioEndpointParserTests::test_empty_blank_and_malformed_payloads_return_no_endpoints PASSED [ 38%]
tests/test_env_audit.py::AudioEndpointParserTests::test_missing_fields_and_non_object_items_are_handled PASSED [ 40%]
tests/test_env_audit.py::AudioEndpointParserTests::test_single_object_quirk_becomes_a_list_of_one PASSED [ 41%]
tests/test_env_audit.py::WindowsBuildTests::test_non_windows_os_never_claims_loopback_support PASSED [ 42%]
tests/test_env_audit.py::WindowsBuildTests::test_parse_windows_build 
tests/test_env_audit.py::WindowsBuildTests::test_parse_windows_build PASSED [ 43%]
tests/test_env_audit.py::WindowsBuildTests::test_unparseable_windows_build_disables_loopback_without_raising PASSED [ 44%]
tests/test_env_audit.py::WindowsBuildTests::test_wasapi_process_loopback_requires_build_20348 
tests/test_env_audit.py::WindowsBuildTests::test_wasapi_process_loopback_requires_build_20348 PASSED [ 45%]
tests/test_env_audit.py::RunCommandTests::test_launch_failure_is_reported_through_the_exit_code PASSED [ 47%]
tests/test_env_audit.py::RunCommandTests::test_stalled_cleanup_is_abandoned_after_the_grace_period PASSED [ 48%]
tests/test_env_audit.py::RunCommandTests::test_subprocess_run_receives_the_mandatory_safety_arguments PASSED [ 49%]
tests/test_env_audit.py::RunCommandTests::test_timeout_is_reported_through_the_exit_code PASSED [ 50%]
tests/test_env_audit.py::ProbeCommandTests::test_missing_executable_without_fallback_is_not_found PASSED [ 51%]
tests/test_env_audit.py::ProbeCommandTests::test_missing_fallback_path_still_means_not_found PASSED [ 52%]
tests/test_env_audit.py::ProbeCommandTests::test_missing_on_path_falls_back_to_an_existing_file PASSED [ 54%]
tests/test_env_audit.py::ProbeCommandTests::test_non_zero_exit_keeps_the_tool_but_drops_the_version PASSED [ 55%]
tests/test_env_audit.py::ProbeCommandTests::test_python_version_banner_is_parsed PASSED [ 56%]
tests/test_env_audit.py::ProbeCommandTests::test_stderr_is_used_when_stdout_is_empty PASSED [ 57%]
tests/test_env_audit.py::ProbeCommandTests::test_version_is_the_first_cleaned_output_line PASSED [ 58%]
tests/test_env_audit.py::PeSubsystemTests::test_gui_and_console_images_are_told_apart PASSED [ 60%]
tests/test_env_audit.py::PeSubsystemTests::test_non_pe_and_unreadable_files_yield_none 
tests/test_env_audit.py::PeSubsystemTests::test_non_pe_and_unreadable_files_yield_none PASSED [ 61%]
tests/test_env_audit.py::ZcodeProbeTests::test_candidate_lookup_prefers_path_and_removes_duplicates PASSED [ 62%]
tests/test_env_audit.py::ZcodeProbeTests::test_console_executable_answering_help_enables_cli_bridge PASSED [ 63%]
tests/test_env_audit.py::ZcodeProbeTests::test_console_executable_that_fails_help_means_gui_relay PASSED [ 64%]
tests/test_env_audit.py::ZcodeProbeTests::test_gui_desktop_shell_is_reported_but_never_launched PASSED [ 65%]
tests/test_env_audit.py::ZcodeProbeTests::test_no_candidate_at_all_means_gui_relay PASSED [ 67%]
tests/test_env_audit.py::MsvcProbeTests::test_cl_on_path_is_the_fallback_when_vswhere_is_absent PASSED [ 68%]
tests/test_env_audit.py::MsvcProbeTests::test_nothing_installed_means_not_found PASSED [ 69%]
tests/test_env_audit.py::MsvcProbeTests::test_visual_studio_without_vc_tools_is_not_found_and_is_explained PASSED [ 70%]
tests/test_env_audit.py::MsvcProbeTests::test_vswhere_reporting_vc_tools_means_found PASSED [ 71%]
tests/test_env_audit.py::GpuProbeTests::test_failing_query_means_nvidia_smi_is_not_usable PASSED [ 72%]
tests/test_env_audit.py::GpuProbeTests::test_headroom_follows_the_vram_budget_threshold PASSED [ 74%]
tests/test_env_audit.py::GpuProbeTests::test_missing_nvidia_smi_yields_an_empty_gpu_section PASSED [ 75%]
tests/test_env_audit.py::GpuProbeTests::test_real_query_and_umd_banner_are_combined PASSED [ 76%]
tests/test_env_audit.py::MemoryAndDiskTests::test_free_disk_space_is_a_positive_number_of_gb PASSED [ 77%]
tests/test_env_audit.py::MemoryAndDiskTests::test_unreadable_volume_is_reported_as_unknown PASSED [ 78%]
tests/test_env_audit.py::MemoryAndDiskTests::test_windows_reports_physical_memory_and_the_real_cpu_name PASSED [ 80%]
tests/test_env_audit.py::SchemaValidationTests::test_collect_builds_a_contract_valid_document_in_contract_key_order PASSED [ 81%]
tests/test_env_audit.py::SchemaValidationTests::test_contract_valid_document_has_no_violations PASSED [ 82%]
tests/test_env_audit.py::SchemaValidationTests::test_executable_must_agree_with_cli_available PASSED [ 83%]
tests/test_env_audit.py::SchemaValidationTests::test_missing_or_unexpected_top_level_keys_are_rejected PASSED [ 84%]
tests/test_env_audit.py::SchemaValidationTests::test_timestamp_without_utc_offset_is_rejected PASSED [ 85%]
tests/test_env_audit.py::SchemaValidationTests::test_wrong_field_types_are_rejected PASSED [ 87%]
tests/test_env_audit.py::CriticalChecksTests::test_disk_gate_requires_15_gb_free PASSED [ 88%]
tests/test_env_audit.py::CriticalChecksTests::test_fully_broken_machine_reports_exactly_one_failure_per_gate PASSED [ 89%]
tests/test_env_audit.py::CriticalChecksTests::test_gpu_and_windows_gates PASSED [ 90%]
tests/test_env_audit.py::CriticalChecksTests::test_python_gate_fails_when_python_is_missing_or_unreadable PASSED [ 91%]
tests/test_env_audit.py::CriticalChecksTests::test_python_gate_requires_3_10_or_newer PASSED [ 92%]
tests/test_env_audit.py::CriticalChecksTests::test_valid_audit_passes_every_gate PASSED [ 94%]
tests/test_env_audit.py::MainTests::test_exits_one_and_lists_each_failed_gate_on_stderr PASSED [ 95%]
tests/test_env_audit.py::MainTests::test_refuses_to_write_a_document_that_violates_the_contract PASSED [ 96%]
tests/test_env_audit.py::MainTests::test_reports_an_unwritable_output_location PASSED [ 97%]
tests/test_env_audit.py::MainTests::test_summary_fits_on_one_screen_and_names_the_automation_mode PASSED [ 98%]
tests/test_env_audit.py::MainTests::test_writes_ascii_safe_utf8_json_and_exits_zero_when_all_gates_pass PASSED [100%]

=================== 85 passed, 21 subtests passed in 4.84s ====================
```
The `PytestDeprecationWarning` at the top is emitted by the `pytest-asyncio` plugin because this command (absolute
test paths under `tests\`) does not load `backend/pyproject.toml` — see Note 3. It is not a test failure.

### Command 4: `D:\BTL\.venv\Scripts\python.exe -m ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\backend D:\BTL\tests\test_toolchain_setup.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 5a: `Select-String -Path D:\BTL\backend\app\__init__.py, D:\BTL\scripts\setup_llama_server.ps1, D:\BTL\tests\test_toolchain_setup.py -Pattern "TODO|FIXME|NotImplementedError"`
- **Exit Code:** `0` (no line is printed because nothing matches)
```text
(no output)
```

### Command 5b: `Get-Process -Name "llama-server" -ErrorAction SilentlyContinue`
- **Exit Code:** `1` — no process exists, so the statement prints nothing; the silenced
  non-terminating "process not found" error makes `powershell -Command` report exit code 1 for its last statement.
  The independent count in S9 shows `llama_server_processes=0`.
```text
(no output)
```

### Command 5c: `& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/tasks/P0_T02.md
?? backend/
?? scripts/setup_llama_server.ps1
?? tests/test_toolchain_setup.py
```
`?? backend/`, `?? scripts/setup_llama_server.ps1` and `?? tests/test_toolchain_setup.py` are this task's files;
the other five entries were already present before GLM started (captured at 11:45, see S9: their numstat and
modification times are unchanged). Nothing from `.venv\` or `models\` is listed (S9).

### S0 (supplementary): `pip install --upgrade pip wheel` inside `.venv`
- **Exit Code:** `0`
```text
Requirement already satisfied: pip in .\.venv\Lib\site-packages (26.3.1)
Requirement already satisfied: wheel in .\.venv\Lib\site-packages (0.48.0)
Requirement already satisfied: packaging>=24.0 in .\.venv\Lib\site-packages (from wheel) (26.4)
```

### S1 (supplementary): first full install — `python -m pip install --only-binary=:all: -r D:\BTL\backend\requirements.txt`
Exit code `0` (last line of the log). Analysis computed over the whole log, then the log itself:
```text
source log: call_1f4a7d895deb4305af3b3d1e-stdout.log (196 lines, the full log is reproduced below as S1)
wheel_download_lines=58
source_build_markers=0
wheels by platform tag:
 36  py3-none-any
  9  cp312-cp312-win_amd64
  5  py3-none-win_amd64
  3  cp310-abi3-win_amd64
  1  cp312-abi3-win_amd64
  1  cp37-abi3-win_amd64
  1  cp38-abi3-win_amd64
  1  py2.py3-none-any
  1  py2.py3-none-win_amd64
```
```text
Collecting fastapi<1.0,>=0.115 (from -r D:\BTL\backend\requirements.txt (line 11))
  Downloading fastapi-0.168.0-py3-none-any.whl.metadata (27 kB)
Collecting uvicorn<1.0,>=0.32 (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12))
  Downloading uvicorn-0.56.0-py3-none-any.whl.metadata (6.8 kB)
Collecting websockets>=13.0 (from -r D:\BTL\backend\requirements.txt (line 13))
  Downloading websockets-17.4-cp312-cp312-win_amd64.whl.metadata (6.5 kB)
Collecting pydantic<3.0,>=2.9 (from -r D:\BTL\backend\requirements.txt (line 14))
  Downloading pydantic-2.14.4-py3-none-any.whl.metadata (143 kB)
Collecting pydantic-settings<3.0,>=2.6 (from -r D:\BTL\backend\requirements.txt (line 15))
  Downloading pydantic_settings-2.16.4-py3-none-any.whl.metadata (4.0 kB)
Collecting httpx<1.0,>=0.27 (from -r D:\BTL\backend\requirements.txt (line 16))
  Downloading httpx-0.29.0-py3-none-any.whl.metadata (7.1 kB)
Collecting numpy<3.0,>=1.26 (from -r D:\BTL\backend\requirements.txt (line 19))
  Downloading numpy-2.5.5-cp312-cp312-win_amd64.whl.metadata (6.6 kB)
Collecting scipy<2.0,>=1.14 (from -r D:\BTL\backend\requirements.txt (line 20))
  Downloading scipy-1.18.1-cp312-cp312-win_amd64.whl.metadata (61 kB)
Collecting sounddevice>=0.5.0 (from -r D:\BTL\backend\requirements.txt (line 21))
  Downloading sounddevice-0.5.6-py3-none-win_amd64.whl.metadata (1.4 kB)
Collecting soundfile>=0.12.1 (from -r D:\BTL\backend\requirements.txt (line 22))
  Downloading soundfile-0.14.0-py2.py3-none-win_amd64.whl.metadata (18 kB)
Collecting pycaw>=20240210 (from -r D:\BTL\backend\requirements.txt (line 23))
  Downloading pycaw-20260927-py3-none-any.whl.metadata (4.9 kB)
Collecting comtypes>=1.4.8 (from -r D:\BTL\backend\requirements.txt (line 24))
  Downloading comtypes-1.5.0-py3-none-any.whl.metadata (7.6 kB)
Collecting psutil>=6.0.0 (from -r D:\BTL\backend\requirements.txt (line 25))
  Downloading psutil-7.2.2-cp37-abi3-win_amd64.whl.metadata (22 kB)
Collecting nvidia-ml-py>=12.560.0 (from -r D:\BTL\backend\requirements.txt (line 26))
  Downloading nvidia_ml_py-13.620.70-py3-none-any.whl.metadata (9.7 kB)
Collecting faster-whisper>=1.1.0 (from -r D:\BTL\backend\requirements.txt (line 32))
  Downloading faster_whisper-1.2.1-py3-none-any.whl.metadata (16 kB)
Collecting ctranslate2>=4.5.0 (from -r D:\BTL\backend\requirements.txt (line 33))
  Downloading ctranslate2-4.9.2-cp312-cp312-win_amd64.whl.metadata (11 kB)
Collecting onnxruntime>=1.20.0 (from -r D:\BTL\backend\requirements.txt (line 34))
  Downloading onnxruntime-1.32.0-cp312-cp312-win_amd64.whl.metadata (6.1 kB)
Collecting huggingface-hub>=0.26.0 (from -r D:\BTL\backend\requirements.txt (line 35))
  Downloading huggingface_hub-2.7.0-py3-none-any.whl.metadata (16 kB)
Collecting nvidia-cublas-cu12<13.0,>=12.4 (from -r D:\BTL\backend\requirements.txt (line 36))
  Downloading nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl.metadata (1.8 kB)
Collecting nvidia-cudnn-cu12<10.0,>=9.0 (from -r D:\BTL\backend\requirements.txt (line 37))
  Downloading nvidia_cudnn_cu12-9.29.0.40-py3-none-win_amd64.whl.metadata (944 bytes)
Collecting pytest>=8.3.0 (from -r D:\BTL\backend\requirements.txt (line 40))
  Downloading pytest-9.2.0-py3-none-any.whl.metadata (7.9 kB)
Collecting pytest-asyncio>=0.24.0 (from -r D:\BTL\backend\requirements.txt (line 41))
  Downloading pytest_asyncio-1.5.0-py3-none-any.whl.metadata (4.4 kB)
Collecting ruff>=0.8.0 (from -r D:\BTL\backend\requirements.txt (line 42))
  Downloading ruff-0.17.7-py3-none-win_amd64.whl.metadata (21 kB)
Collecting starlette>=1.6.0 (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11))
  Downloading starlette-1.10.0-py3-none-any.whl.metadata (6.6 kB)
Collecting anyio>=4.1.0 (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11))
  Downloading anyio-4.16.0-py3-none-any.whl.metadata (4.7 kB)
Collecting typing-extensions>=4.13.0 (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11))
  Downloading typing_extensions-4.16.0-py3-none-any.whl.metadata (3.3 kB)
Collecting typing-inspection>=0.4.2 (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11))
  Downloading typing_inspection-0.4.5-py3-none-any.whl.metadata (2.6 kB)
Collecting annotated-doc>=0.0.2 (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11))
  Downloading annotated_doc-0.0.7-py3-none-any.whl.metadata (6.4 kB)
Collecting opentelemetry-api>=1.44.0 (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11))
  Downloading opentelemetry_api-1.46.1-py3-none-any.whl.metadata (1.5 kB)
Collecting click>=7.0 (from uvicorn<1.0,>=0.32->uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12))
  Downloading click-8.5.1-py3-none-any.whl.metadata (2.6 kB)
Collecting h11>=0.8 (from uvicorn<1.0,>=0.32->uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12))
  Downloading h11-0.16.0-py3-none-any.whl.metadata (8.3 kB)
Collecting annotated-types>=0.6.0 (from pydantic<3.0,>=2.9->-r D:\BTL\backend\requirements.txt (line 14))
  Downloading annotated_types-0.8.0-py3-none-any.whl.metadata (15 kB)
Collecting pydantic-core==2.50.5 (from pydantic<3.0,>=2.9->-r D:\BTL\backend\requirements.txt (line 14))
  Downloading pydantic_core-2.50.5-cp312-cp312-win_amd64.whl.metadata (6.7 kB)
Collecting python-dotenv>=1.2.2 (from pydantic-settings<3.0,>=2.6->-r D:\BTL\backend\requirements.txt (line 15))
  Downloading python_dotenv-1.2.4-py3-none-any.whl.metadata (29 kB)
Collecting certifi (from httpx<1.0,>=0.27->-r D:\BTL\backend\requirements.txt (line 16))
  Downloading certifi-2026.11.20-py3-none-any.whl.metadata (2.5 kB)
Collecting httpcore==1.* (from httpx<1.0,>=0.27->-r D:\BTL\backend\requirements.txt (line 16))
  Downloading httpcore-1.0.9-py3-none-any.whl.metadata (21 kB)
Collecting idna (from httpx<1.0,>=0.27->-r D:\BTL\backend\requirements.txt (line 16))
  Downloading idna-3.22-py3-none-any.whl.metadata (7.2 kB)
Collecting nvidia-cuda-nvrtc-cu12 (from nvidia-cublas-cu12<13.0,>=12.4->-r D:\BTL\backend\requirements.txt (line 36))
  Downloading nvidia_cuda_nvrtc_cu12-12.9.86-py3-none-win_amd64.whl.metadata (1.7 kB)
Collecting httptools>=0.8.0 (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12))
  Downloading httptools-0.9.0-cp312-cp312-win_amd64.whl.metadata (3.7 kB)
Collecting pyyaml>=5.1 (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12))
  Downloading pyyaml-6.0.4-cp312-cp312-win_amd64.whl.metadata (2.4 kB)
Collecting watchfiles>=0.20 (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12))
  Downloading watchfiles-1.3.0-cp310-abi3-win_amd64.whl.metadata (5.0 kB)
Collecting cffi (from sounddevice>=0.5.0->-r D:\BTL\backend\requirements.txt (line 21))
  Downloading cffi-2.1.1-cp312-cp312-win_amd64.whl.metadata (2.6 kB)
Collecting tokenizers<1,>=0.13 (from faster-whisper>=1.1.0->-r D:\BTL\backend\requirements.txt (line 32))
  Downloading tokenizers-0.23.3-cp310-abi3-win_amd64.whl.metadata (10 kB)
Collecting av>=11 (from faster-whisper>=1.1.0->-r D:\BTL\backend\requirements.txt (line 32))
  Downloading av-19.0.2-cp312-abi3-win_amd64.whl.metadata (5.1 kB)
Collecting tqdm (from faster-whisper>=1.1.0->-r D:\BTL\backend\requirements.txt (line 32))
  Downloading tqdm-4.70.1-py3-none-any.whl.metadata (57 kB)
Collecting flatbuffers (from onnxruntime>=1.20.0->-r D:\BTL\backend\requirements.txt (line 34))
  Downloading flatbuffers-26.12.11-py3-none-any.whl.metadata (937 bytes)
Requirement already satisfied: packaging in .\.venv\Lib\site-packages (from onnxruntime>=1.20.0->-r D:\BTL\backend\requirements.txt (line 34)) (26.4)
Collecting protobuf>=4.25.8 (from onnxruntime>=1.20.0->-r D:\BTL\backend\requirements.txt (line 34))
  Downloading protobuf-7.37.0-cp310-abi3-win_amd64.whl.metadata (587 bytes)
Collecting filelock>=3.10.0 (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 35))
  Downloading filelock-4.5.1-py3-none-any.whl.metadata (2.3 kB)
Collecting fsspec>=2023.5.0 (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 35))
  Downloading fsspec-2026.9.0-py3-none-any.whl.metadata (10 kB)
Collecting hf-xet<2.0.0,>=1.8.0 (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 35))
  Downloading hf_xet-1.8.2-cp38-abi3-win_amd64.whl.metadata (4.9 kB)
Collecting httpx2<3,>=2.0.0 (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 35))
  Downloading httpx2-2.18.1-py3-none-any.whl.metadata (9.7 kB)
Collecting httpcore2==2.18.1 (from httpx2<3,>=2.0.0->huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 35))
  Downloading httpcore2-2.18.1-py3-none-any.whl.metadata (31 kB)
Collecting truststore>=0.10 (from httpx2<3,>=2.0.0->huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 35))
  Downloading truststore-0.10.5-py3-none-any.whl.metadata (4.5 kB)
Collecting colorama>=0.4 (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 40))
  Downloading colorama-0.4.6-py2.py3-none-any.whl.metadata (17 kB)
Collecting iniconfig>=2 (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 40))
  Downloading iniconfig-2.3.1-py3-none-any.whl.metadata (2.8 kB)
Collecting pluggy<2,>=1.6 (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 40))
  Downloading pluggy-1.7.0-py3-none-any.whl.metadata (5.0 kB)
Collecting pygments>=2.15 (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 40))
  Downloading pygments-2.21.0-py3-none-any.whl.metadata (2.5 kB)
Collecting pycparser (from cffi->sounddevice>=0.5.0->-r D:\BTL\backend\requirements.txt (line 21))
  Downloading pycparser-3.12-py3-none-any.whl.metadata (9.7 kB)
Downloading fastapi-0.168.0-py3-none-any.whl (162 kB)
Downloading uvicorn-0.56.0-py3-none-any.whl (88 kB)
Downloading pydantic-2.14.4-py3-none-any.whl (494 kB)
Downloading pydantic_core-2.50.5-cp312-cp312-win_amd64.whl (2.3 MB)
   ---------------------------------------- 2.3/2.3 MB 6.4 MB/s  0:00:00
Downloading pydantic_settings-2.16.4-py3-none-any.whl (85 kB)
Downloading httpx-0.29.0-py3-none-any.whl (73 kB)
Downloading numpy-2.5.5-cp312-cp312-win_amd64.whl (12.6 MB)
   ---------------------------------------- 12.6/12.6 MB 10.4 MB/s  0:00:01
Downloading scipy-1.18.1-cp312-cp312-win_amd64.whl (36.7 MB)
   ---------------------------------------- 36.7/36.7 MB 5.5 MB/s  0:00:06
Downloading nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl (553.2 MB)
   ---------------------------------------- 553.2/553.2 MB 5.6 MB/s  0:01:53
Downloading nvidia_cudnn_cu12-9.29.0.40-py3-none-win_amd64.whl (698.3 MB)
   ---------------------------------------- 698.3/698.3 MB 4.8 MB/s  0:02:48
Downloading httpcore-1.0.9-py3-none-any.whl (78 kB)
Downloading websockets-17.4-cp312-cp312-win_amd64.whl (219 kB)
Downloading sounddevice-0.5.6-py3-none-win_amd64.whl (1.0 MB)
   ---------------------------------------- 1.0/1.0 MB 6.9 MB/s  0:00:00
Downloading soundfile-0.14.0-py2.py3-none-win_amd64.whl (1.0 MB)
   ---------------------------------------- 1.0/1.0 MB 7.0 MB/s  0:00:00
Downloading pycaw-20260927-py3-none-any.whl (28 kB)
Downloading comtypes-1.5.0-py3-none-any.whl (325 kB)
Downloading psutil-7.2.2-cp37-abi3-win_amd64.whl (137 kB)
Downloading nvidia_ml_py-13.620.70-py3-none-any.whl (58 kB)
Downloading faster_whisper-1.2.1-py3-none-any.whl (1.1 MB)
   ---------------------------------------- 1.1/1.1 MB 9.1 MB/s  0:00:00
Downloading ctranslate2-4.9.2-cp312-cp312-win_amd64.whl (23.1 MB)
   ---------------------------------------- 23.1/23.1 MB 7.4 MB/s  0:00:03
Downloading onnxruntime-1.32.0-cp312-cp312-win_amd64.whl (16.7 MB)
   ---------------------------------------- 16.7/16.7 MB 7.1 MB/s  0:00:02
Downloading pyyaml-6.0.4-cp312-cp312-win_amd64.whl (154 kB)
Downloading tokenizers-0.23.3-cp310-abi3-win_amd64.whl (2.9 MB)
   ---------------------------------------- 2.9/2.9 MB 8.4 MB/s  0:00:00
Downloading huggingface_hub-2.7.0-py3-none-any.whl (869 kB)
   ---------------------------------------- 870.0/870.0 kB 7.8 MB/s  0:00:00
Downloading click-8.5.1-py3-none-any.whl (126 kB)
Downloading hf_xet-1.8.2-cp38-abi3-win_amd64.whl (4.1 MB)
   ---------------------------------------- 4.1/4.1 MB 5.0 MB/s  0:00:00
Downloading httpx2-2.18.1-py3-none-any.whl (99 kB)
Downloading httpcore2-2.18.1-py3-none-any.whl (87 kB)
Downloading pytest-9.2.0-py3-none-any.whl (411 kB)
Downloading pluggy-1.7.0-py3-none-any.whl (27 kB)
Downloading pytest_asyncio-1.5.0-py3-none-any.whl (17 kB)
Downloading ruff-0.17.7-py3-none-win_amd64.whl (10.5 MB)
   ---------------------------------------- 10.5/10.5 MB 7.4 MB/s  0:00:01
Downloading annotated_doc-0.0.7-py3-none-any.whl (5.3 kB)
Downloading annotated_types-0.8.0-py3-none-any.whl (13 kB)
Downloading anyio-4.16.0-py3-none-any.whl (134 kB)
Downloading av-19.0.2-cp312-abi3-win_amd64.whl (28.2 MB)
   ---------------------------------------- 28.2/28.2 MB 7.1 MB/s  0:00:03
Downloading cffi-2.1.1-cp312-cp312-win_amd64.whl (185 kB)
Downloading colorama-0.4.6-py2.py3-none-any.whl (25 kB)
Downloading filelock-4.5.1-py3-none-any.whl (249 kB)
Downloading fsspec-2026.9.0-py3-none-any.whl (221 kB)
Downloading h11-0.16.0-py3-none-any.whl (37 kB)
Downloading httptools-0.9.0-cp312-cp312-win_amd64.whl (92 kB)
Downloading idna-3.22-py3-none-any.whl (70 kB)
Downloading iniconfig-2.3.1-py3-none-any.whl (7.6 kB)
Downloading opentelemetry_api-1.46.1-py3-none-any.whl (65 kB)
Downloading protobuf-7.37.0-cp310-abi3-win_amd64.whl (473 kB)
Downloading pygments-2.21.0-py3-none-any.whl (1.3 MB)
   ---------------------------------------- 1.3/1.3 MB 4.9 MB/s  0:00:00
Downloading python_dotenv-1.2.4-py3-none-any.whl (23 kB)
Downloading starlette-1.10.0-py3-none-any.whl (80 kB)
Downloading tqdm-4.70.1-py3-none-any.whl (80 kB)
Downloading truststore-0.10.5-py3-none-any.whl (19 kB)
Downloading typing_extensions-4.16.0-py3-none-any.whl (45 kB)
Downloading typing_inspection-0.4.5-py3-none-any.whl (14 kB)
Downloading watchfiles-1.3.0-cp310-abi3-win_amd64.whl (290 kB)
Downloading certifi-2026.11.20-py3-none-any.whl (127 kB)
Downloading flatbuffers-26.12.11-py3-none-any.whl (30 kB)
Downloading nvidia_cuda_nvrtc_cu12-12.9.86-py3-none-win_amd64.whl (76.4 MB)
   ---------------------------------------- 76.4/76.4 MB 4.9 MB/s  0:00:15
Downloading pycparser-3.12-py3-none-any.whl (62 kB)
Installing collected packages: nvidia-ml-py, flatbuffers, websockets, typing-extensions, truststore, ruff, pyyaml, python-dotenv, pygments, pycparser, psutil, protobuf, pluggy, nvidia-cuda-nvrtc-cu12, numpy, iniconfig, idna, httptools, hf-xet, h11, fsspec, filelock, comtypes, colorama, click, certifi, av, annotated-types, annotated-doc, uvicorn, typing-inspection, tqdm, scipy, pytest, pydantic-core, pycaw, opentelemetry-api, onnxruntime, nvidia-cublas-cu12, httpcore2, httpcore, ctranslate2, cffi, anyio, watchfiles, starlette, soundfile, sounddevice, pytest-asyncio, pydantic, nvidia-cudnn-cu12, httpx2, httpx, pydantic-settings, huggingface-hub, fastapi, tokenizers, faster-whisper

Successfully installed annotated-doc-0.0.7 annotated-types-0.8.0 anyio-4.16.0 av-19.0.2 certifi-2026.11.20 cffi-2.1.1 click-8.5.1 colorama-0.4.6 comtypes-1.5.0 ctranslate2-4.9.2 fastapi-0.168.0 faster-whisper-1.2.1 filelock-4.5.1 flatbuffers-26.12.11 fsspec-2026.9.0 h11-0.16.0 hf-xet-1.8.2 httpcore-1.0.9 httpcore2-2.18.1 httptools-0.9.0 httpx-0.29.0 httpx2-2.18.1 huggingface-hub-2.7.0 idna-3.22 iniconfig-2.3.1 numpy-2.5.5 nvidia-cublas-cu12-12.9.2.10 nvidia-cuda-nvrtc-cu12-12.9.86 nvidia-cudnn-cu12-9.29.0.40 nvidia-ml-py-13.620.70 onnxruntime-1.32.0 opentelemetry-api-1.46.1 pluggy-1.7.0 protobuf-7.37.0 psutil-7.2.2 pycaw-20260927 pycparser-3.12 pydantic-2.14.4 pydantic-core-2.50.5 pydantic-settings-2.16.4 pygments-2.21.0 pytest-9.2.0 pytest-asyncio-1.5.0 python-dotenv-1.2.4 pyyaml-6.0.4 ruff-0.17.7 scipy-1.18.1 sounddevice-0.5.6 soundfile-0.14.0 starlette-1.10.0 tokenizers-0.23.3 tqdm-4.70.1 truststore-0.10.5 typing-extensions-4.16.0 typing-inspection-0.4.5 uvicorn-0.56.0 watchfiles-1.3.0 websockets-17.4
PIP_INSTALL_EXIT=0
```

### S2 (supplementary): install of the final `requirements.txt` (now containing the loopback wheel) and `pip check`
- **Exit Code:** `0`
```text
Requirement already satisfied: fastapi<1.0,>=0.115 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 11)) (0.168.0)
Requirement already satisfied: uvicorn<1.0,>=0.32 in .\.venv\Lib\site-packages (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12)) (0.56.0)
Requirement already satisfied: websockets>=13.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 13)) (17.4)
Requirement already satisfied: pydantic<3.0,>=2.9 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 14)) (2.14.4)
Requirement already satisfied: pydantic-settings<3.0,>=2.6 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 15)) (2.16.4)
Requirement already satisfied: httpx<1.0,>=0.27 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 16)) (0.29.0)
Requirement already satisfied: capture-system-or-process-audio<2.0,>=1.4.1 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 21)) (1.4.1)
Requirement already satisfied: numpy<3.0,>=1.26 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 22)) (2.5.5)
Requirement already satisfied: scipy<2.0,>=1.14 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 23)) (1.18.1)
Requirement already satisfied: sounddevice>=0.5.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 24)) (0.5.6)
Requirement already satisfied: soundfile>=0.12.1 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 25)) (0.14.0)
Requirement already satisfied: pycaw>=20240210 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 26)) (20260927)
Requirement already satisfied: comtypes>=1.4.8 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 27)) (1.5.0)
Requirement already satisfied: psutil>=6.0.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 28)) (7.2.2)
Requirement already satisfied: nvidia-ml-py>=12.560.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 29)) (13.620.70)
Requirement already satisfied: faster-whisper>=1.1.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 35)) (1.2.1)
Requirement already satisfied: ctranslate2>=4.5.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 36)) (4.9.2)
Requirement already satisfied: onnxruntime>=1.20.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 37)) (1.32.0)
Requirement already satisfied: huggingface-hub>=0.26.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 38)) (2.7.0)
Requirement already satisfied: nvidia-cublas-cu12<13.0,>=12.4 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 39)) (12.9.2.10)
Requirement already satisfied: nvidia-cudnn-cu12<10.0,>=9.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 40)) (9.29.0.40)
Requirement already satisfied: pytest>=8.3.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 43)) (9.2.0)
Requirement already satisfied: pytest-asyncio>=0.24.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 44)) (1.5.0)
Requirement already satisfied: ruff>=0.8.0 in .\.venv\Lib\site-packages (from -r D:\BTL\backend\requirements.txt (line 45)) (0.17.7)
Requirement already satisfied: starlette>=1.6.0 in .\.venv\Lib\site-packages (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11)) (1.10.0)
Requirement already satisfied: anyio>=4.1.0 in .\.venv\Lib\site-packages (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11)) (4.16.0)
Requirement already satisfied: typing-extensions>=4.13.0 in .\.venv\Lib\site-packages (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11)) (4.16.0)
Requirement already satisfied: typing-inspection>=0.4.2 in .\.venv\Lib\site-packages (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11)) (0.4.5)
Requirement already satisfied: annotated-doc>=0.0.2 in .\.venv\Lib\site-packages (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11)) (0.0.7)
Requirement already satisfied: opentelemetry-api>=1.44.0 in .\.venv\Lib\site-packages (from fastapi<1.0,>=0.115->-r D:\BTL\backend\requirements.txt (line 11)) (1.46.1)
Requirement already satisfied: click>=7.0 in .\.venv\Lib\site-packages (from uvicorn<1.0,>=0.32->uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12)) (8.5.1)
Requirement already satisfied: h11>=0.8 in .\.venv\Lib\site-packages (from uvicorn<1.0,>=0.32->uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12)) (0.16.0)
Requirement already satisfied: annotated-types>=0.6.0 in .\.venv\Lib\site-packages (from pydantic<3.0,>=2.9->-r D:\BTL\backend\requirements.txt (line 14)) (0.8.0)
Requirement already satisfied: pydantic-core==2.50.5 in .\.venv\Lib\site-packages (from pydantic<3.0,>=2.9->-r D:\BTL\backend\requirements.txt (line 14)) (2.50.5)
Requirement already satisfied: python-dotenv>=1.2.2 in .\.venv\Lib\site-packages (from pydantic-settings<3.0,>=2.6->-r D:\BTL\backend\requirements.txt (line 15)) (1.2.4)
Requirement already satisfied: certifi in .\.venv\Lib\site-packages (from httpx<1.0,>=0.27->-r D:\BTL\backend\requirements.txt (line 16)) (2026.11.20)
Requirement already satisfied: httpcore==1.* in .\.venv\Lib\site-packages (from httpx<1.0,>=0.27->-r D:\BTL\backend\requirements.txt (line 16)) (1.0.9)
Requirement already satisfied: idna in .\.venv\Lib\site-packages (from httpx<1.0,>=0.27->-r D:\BTL\backend\requirements.txt (line 16)) (3.22)
Requirement already satisfied: nvidia-cuda-nvrtc-cu12 in .\.venv\Lib\site-packages (from nvidia-cublas-cu12<13.0,>=12.4->-r D:\BTL\backend\requirements.txt (line 39)) (12.9.86)
Requirement already satisfied: httptools>=0.8.0 in .\.venv\Lib\site-packages (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12)) (0.9.0)
Requirement already satisfied: pyyaml>=5.1 in .\.venv\Lib\site-packages (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12)) (6.0.4)
Requirement already satisfied: watchfiles>=0.20 in .\.venv\Lib\site-packages (from uvicorn[standard]<1.0,>=0.32->-r D:\BTL\backend\requirements.txt (line 12)) (1.3.0)
Requirement already satisfied: cffi in .\.venv\Lib\site-packages (from sounddevice>=0.5.0->-r D:\BTL\backend\requirements.txt (line 24)) (2.1.1)
Requirement already satisfied: tokenizers<1,>=0.13 in .\.venv\Lib\site-packages (from faster-whisper>=1.1.0->-r D:\BTL\backend\requirements.txt (line 35)) (0.23.3)
Requirement already satisfied: av>=11 in .\.venv\Lib\site-packages (from faster-whisper>=1.1.0->-r D:\BTL\backend\requirements.txt (line 35)) (19.0.2)
Requirement already satisfied: tqdm in .\.venv\Lib\site-packages (from faster-whisper>=1.1.0->-r D:\BTL\backend\requirements.txt (line 35)) (4.70.1)
Requirement already satisfied: flatbuffers in .\.venv\Lib\site-packages (from onnxruntime>=1.20.0->-r D:\BTL\backend\requirements.txt (line 37)) (26.12.11)
Requirement already satisfied: packaging in .\.venv\Lib\site-packages (from onnxruntime>=1.20.0->-r D:\BTL\backend\requirements.txt (line 37)) (26.4)
Requirement already satisfied: protobuf>=4.25.8 in .\.venv\Lib\site-packages (from onnxruntime>=1.20.0->-r D:\BTL\backend\requirements.txt (line 37)) (7.37.0)
Requirement already satisfied: filelock>=3.10.0 in .\.venv\Lib\site-packages (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 38)) (4.5.1)
Requirement already satisfied: fsspec>=2023.5.0 in .\.venv\Lib\site-packages (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 38)) (2026.9.0)
Requirement already satisfied: hf-xet<2.0.0,>=1.8.0 in .\.venv\Lib\site-packages (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 38)) (1.8.2)
Requirement already satisfied: httpx2<3,>=2.0.0 in .\.venv\Lib\site-packages (from huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 38)) (2.18.1)
Requirement already satisfied: httpcore2==2.18.1 in .\.venv\Lib\site-packages (from httpx2<3,>=2.0.0->huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 38)) (2.18.1)
Requirement already satisfied: truststore>=0.10 in .\.venv\Lib\site-packages (from httpx2<3,>=2.0.0->huggingface-hub>=0.26.0->-r D:\BTL\backend\requirements.txt (line 38)) (0.10.5)
Requirement already satisfied: colorama>=0.4 in .\.venv\Lib\site-packages (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 43)) (0.4.6)
Requirement already satisfied: iniconfig>=2 in .\.venv\Lib\site-packages (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 43)) (2.3.1)
Requirement already satisfied: pluggy<2,>=1.6 in .\.venv\Lib\site-packages (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 43)) (1.7.0)
Requirement already satisfied: pygments>=2.15 in .\.venv\Lib\site-packages (from pytest>=8.3.0->-r D:\BTL\backend\requirements.txt (line 43)) (2.21.0)
Requirement already satisfied: pycparser in .\.venv\Lib\site-packages (from cffi->sounddevice>=0.5.0->-r D:\BTL\backend\requirements.txt (line 24)) (3.12)
```
- **Exit Code:** `0`
```text
No broken requirements found.
```

### S3 (supplementary): `capture-system-or-process-audio` wheel probe on cp312
- `pip download --only-binary=:all: --no-deps capture-system-or-process-audio` — **Exit Code:** `0`
```text
Collecting capture-system-or-process-audio
  Using cached capture_system_or_process_audio-1.4.1-cp311-abi3-win_amd64.whl.metadata (19 kB)
Using cached capture_system_or_process_audio-1.4.1-cp311-abi3-win_amd64.whl (894 kB)
Saved c:\users\admin\appdata\local\temp\btl_cspa_probe\capture_system_or_process_audio-1.4.1-cp311-abi3-win_amd64.whl
Successfully downloaded capture-system-or-process-audio
```
- `pip index versions capture-system-or-process-audio` — **Exit Code:** `0`
```text
capture-system-or-process-audio (1.4.1)
Available versions: 1.4.1, 1.4.0, 1.3.1
  INSTALLED: 1.4.1
  LATEST:    1.4.1
```
```text
--- downloaded by the probe ---
   894,113  capture_system_or_process_audio-1.4.1-cp311-abi3-win_amd64.whl
```
The wheel's METADATA declares no required dependency (`Requires-Python >=3.11`); it is a Rust `cp311-abi3`
extension plus Python adapters.

### S4 (supplementary): `scripts/setup_llama_server.ps1` — the full download path
**S4a. First full run (background job).** The download, size verification, extraction and both `--version` /
`--list-devices` checks succeeded, but the script then failed its final CUDA-detection test: GLM had written the
device regex for the older `Device 0: ...NVIDIA` layout while this build prints `CUDA0: NVIDIA ...`.
```text
[llama-server] Latest stable release 'v1.1.1' ships no Windows x64 CUDA assets; scanning the newest build releases.
[llama-server] Using newest build release 'b13171' (published 2026-12-11T06:49:18Z; https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30).
[llama-server] Selected server asset : llama-b13171-bin-win-cuda-12.4-x64.zip
[llama-server] Selected cudart asset : cudart-llama-bin-win-cuda-12.4-x64.zip
[llama-server] NVIDIA driver CUDA level: 13.3 (preferred build: CUDA 12.4)
[llama-server] Downloading llama-b13171-bin-win-cuda-12.4-x64.zip (360.4 MB) ...
[llama-server]   size verified (377856069 bytes), sha256 EEB76673D161F9711ECCC069628D922ED2E21447F9204908A8B51C48BF07207B
[llama-server] Downloading cudart-llama-bin-win-cuda-12.4-x64.zip (373.3 MB) ...
[llama-server]   size verified (391443627 bytes), sha256 8C79A9B226DE4B3CACFD1F83D24F962D0773BE79F1E7B75C6AF4DED7E32AE1D6
[llama-server] Extracting into 'D:\BTL\models\llama-bin' ...
[llama-server] --version (exit 0): version: 1.1.1-dev (build 13171, commit 88405c1af)
built with Clang 22.1.8 for Windows x86_64
[llama-server] --list-devices (exit 0):
Available devices:
  CUDA0: NVIDIA GeForce RTX 3050 6GB Laptop GPU (6143 MiB, 5161 MiB free)
llama-server.exe enumerates no CUDA (NVIDIA) device. Check the GPU driver and the installed build.
At D:\BTL\scripts\setup_llama_server.ps1:237 char:5
+     throw "llama-server.exe enumerates no CUDA (NVIDIA) device. Check ...
+     ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    + CategoryInfo          : OperationStopped: (llama-server.ex...nstalled build.:String) [], RuntimeException
    + FullyQualifiedErrorId : llama-server.exe enumerates no CUDA (NVIDIA) device. Check the GPU driver and the instal 
   led build.
 
SETUP_EXIT=1
```
**S4b. `-Force` reinstall with the corrected script (background job; the script has not changed since, its
modification time is 11:54:03 in S9).** Both archives hash identically to the first download.
```text
[llama-server] Latest stable release 'v1.1.1' ships no Windows x64 CUDA assets; scanning the newest build releases.
[llama-server] Using newest build release 'b13171' (published 2026-12-11T06:49:18Z; https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30).
[llama-server] Selected server asset : llama-b13171-bin-win-cuda-12.4-x64.zip
[llama-server] Selected cudart asset : cudart-llama-bin-win-cuda-12.4-x64.zip
[llama-server] NVIDIA driver CUDA level: 13.3 (preferred build: CUDA 12.4)
[llama-server] Downloading llama-b13171-bin-win-cuda-12.4-x64.zip (360.4 MB) ...
[llama-server]   size verified (377856069 bytes), sha256 EEB76673D161F9711ECCC069628D922ED2E21447F9204908A8B51C48BF07207B
[llama-server] Downloading cudart-llama-bin-win-cuda-12.4-x64.zip (373.3 MB) ...
[llama-server]   size verified (391443627 bytes), sha256 8C79A9B226DE4B3CACFD1F83D24F962D0773BE79F1E7B75C6AF4DED7E32AE1D6
[llama-server] Extracting into 'D:\BTL\models\llama-bin' ...
[llama-server] --version (exit 0): version: 1.1.1-dev (build 13171, commit 88405c1af)
built with Clang 22.1.8 for Windows x86_64
[llama-server] --list-devices (exit 0):
Available devices:
  CUDA0: NVIDIA GeForce RTX 3050 6GB Laptop GPU (6143 MiB, 5161 MiB free)
[llama-server] CUDA device(s) enumerated: 1
[llama-server] SUCCESS: CUDA device detected by 'D:\BTL\models\llama-bin\llama-server.exe' (release b13171).
SETUP_FORCE_EXIT=0 elapsed_s=128.9
```

### S5 (supplementary): direct probes in `.venv` (`register_cuda_dll_dirs()`, ctranslate2, onnxruntime, pynvml, loopback import)
- **Exit Code:** `0`
```text
registered nvidia bin dirs: ['cublas', 'cuda_nvrtc', 'cudnn']
ctranslate2 4.9.2 cuda_device_count = 1
onnxruntime 1.32.0 providers = ['AzureExecutionProvider', 'CPUExecutionProvider']
pynvml NVIDIA GeForce RTX 3050 6GB Laptop GPU total_MiB 6144 used_MiB 143 free_MiB 6001
capture-system-or-process-audio 1.4.1
loopback wheel import OK
```

### S6 (supplementary): pytest with `backend/pyproject.toml` loaded explicitly (`-c`), no warning emitted
- **Exit Code:** `0`
```text
.....................................................................................                                       [100%]
85 passed, 21 subtests passed in 4.86s
```

### S7 (supplementary, informational only — files outside this task's scope): ruff on the two P0-T01 Python files
- **Exit Code:** `1` (expected: see Note 4)
```text
90	E501  	line-too-long
 2	SIM112	uncapitalized-environment-variables
 1	SIM117	multiple-with-statements
Found 93 errors.
```

### S8 (supplementary): fingerprint of the installed `llama.cpp` distribution
- **Exit Code:** `0`
```text
top_level_files=57
         1 files           19,741 bytes
.dll    33 files    1,444,551,680 bytes
.exe    22 files       12,855,296 bytes
.json    1 files              206 bytes
--- release_info.json ---
{
    "tag":  "b13171",
    "server_asset":  "llama-b13171-bin-win-cuda-12.4-x64.zip",
    "cudart_asset":  "cudart-llama-bin-win-cuda-12.4-x64.zip",
    "installed_at":  "2026-12-12T11:56:40+07:00"
}

--- sha256 of the binaries that matter for this project ---
8F3D4C007CE18D85CEB1258030510C4270A4A6D4CC6273A29AC348D4A580F9A9  llama-server.exe
A8AB4E81483359FD9A684AF64518026CAF326C4ED0AFBF67F36D6753B15B2A33  llama-server-impl.dll
7004162334C173F78375801EF0AD1BC2AB1D9ABDC143BEF66D7C01CD1464A8DF  ggml-cuda.dll
D28E42265DA7462162A54DA6B7A99EA4FA2CAF8139D862BB500DB875D0B32DFC  cudart64_12.dll
E40202FE4223C1CD2D2DCE7BEEC59E1ED61C7801BD827309183BE9B50E358F4C  cublas64_12.dll
2A896460BEF60ED57EF32B0875812F355A6984E671D638BB632F5E8C1D7A831F  cublasLt64_12.dll
```

### S9 (supplementary): self-audit before submit — artifacts, stub scan, scope, append-only proof
- **Exit Code:** `0`
```text
--- artifact check ---
pycache_dirs_outside_venv=0 pytest_cache=False ruff_cache=False llama_temp_dirs=0 llama_server_processes=0
--- case-sensitive stub/placeholder scan on this task's production files ---
matches=0
--- git status -s --ignored (runtime dirs must appear ONLY as ignored) ---
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/tasks/P0_T02.md
?? backend/
?? scripts/setup_llama_server.ps1
?? tests/test_toolchain_setup.py
!! .venv/
!! models/
--- tracked-file numstat (added deleted path) ---
31	0	.ai-ops/PROGRESS_LOG.md
8	8	.ai-ops/RESUME_CONTEXT.md
20	20	.ai-ops/STATE.json
1	1	.ai-ops/TASK_BOARD.md
--- untracked, not ignored ---
.ai-ops/tasks/P0_T02.md
backend/app/__init__.py
backend/pyproject.toml
backend/requirements.txt
scripts/setup_llama_server.ps1
tests/test_toolchain_setup.py
--- largest tracked or untracked-not-ignored files ---
    46,240  scripts/env_audit.py
    36,509  tests/test_env_audit.py
    35,879  .ai-ops/reports/P0_T01_REPORT.md
--- PROGRESS_LOG.md append-only proof ---
current_bytes=18125 baseline_bytes=9692
sha256(first 9692 bytes)=def65f7909860585345ab97c948c8ad4e5229b26222c407125ac6fdeb3d88dc0
prefix_unchanged=True
GLM P0-T02 entry headings:
  line 59: ### [2026-12-12 11:47] [GLM-5.4] [P0-T02] [START]
  line 65: ### [2026-12-12 11:51] [GLM-5.4] [P0-T02] [CHECKPOINT]
  line 71: ### [2026-12-12 11:58] [GLM-5.4] [P0-T02] [CHECKPOINT]
--- file mtimes: Control Plane files by Neon are older than 11:45 ---
10:49:31    6,700  .ai-ops/CONSTITUTION.md
10:49:31   14,770  .ai-ops/ARCHITECTURE.md
11:38:24    5,572  .ai-ops/MEMORY.md
11:42:25    6,466  .ai-ops/TASK_BOARD.md
11:42:26    1,370  .ai-ops/RESUME_CONTEXT.md
11:42:26      702  .ai-ops/STATE.json
11:58:51   18,125  .ai-ops/PROGRESS_LOG.md
11:42:25   12,578  .ai-ops/tasks/P0_T02.md
--- this task's files (mtime  bytes  path) ---
11:47:54    4,009  .\backend\app\__init__.py
11:57:22      681  .\backend\pyproject.toml
11:50:43    1,398  .\backend\requirements.txt
11:54:03   11,811  .\scripts\setup_llama_server.ps1
11:58:14    7,927  .\tests\test_toolchain_setup.py
--- runtime footprint (git-ignored) ---
.venv = 2,441.6 MB (9902 files)
models/llama-bin = 1,389.9 MB (57 files: 33 dll, 22 exe)
```

### S10 (supplementary): audit after the `[SUBMIT]` entry and the `STATE.json` change
- **Exit Code:** `?`
```text
--- artifact check ---
pycache_dirs_outside_venv=0 pytest_cache=False ruff_cache=False llama_temp_dirs=0 llama_server_processes=0
--- case-sensitive stub/placeholder scan on this task's production files ---
matches=0
--- git status -s --ignored (runtime dirs must appear ONLY as ignored) ---
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/reports/P0_T02_REPORT.md
?? .ai-ops/tasks/P0_T02.md
?? backend/
?? scripts/setup_llama_server.ps1
?? tests/test_toolchain_setup.py
!! .venv/
!! models/
--- tracked-file numstat (added deleted path) ---
38	0	.ai-ops/PROGRESS_LOG.md
8	8	.ai-ops/RESUME_CONTEXT.md
20	20	.ai-ops/STATE.json
1	1	.ai-ops/TASK_BOARD.md
--- untracked, not ignored ---
.ai-ops/reports/P0_T02_REPORT.md
.ai-ops/tasks/P0_T02.md
backend/app/__init__.py
backend/pyproject.toml
backend/requirements.txt
scripts/setup_llama_server.ps1
tests/test_toolchain_setup.py
--- largest tracked or untracked-not-ignored files ---
    66,894  .ai-ops/reports/P0_T02_REPORT.md
    46,240  scripts/env_audit.py
    36,509  tests/test_env_audit.py
--- STATE.json: field-by-field comparison against the pre-submit copy ---
same     project
same     repo_root
same     status
same     automation_mode
same     current_phase
same     current_task
CHANGED  next_actor: "GLM" -> "NEON"
same     attempt
same     last_savepoint_tag
same     last_commit_sha
same     github_synced
same     active_work_order
same     active_report
same     active_review
same     metrics
same     updated_at
field_count_before=16 field_count_after=16
bytes=703 utf8_bom_preserved=True
pre_submit_copy_removed=True
--- PROGRESS_LOG.md append-only proof (after SUBMIT) ---
current_bytes=21697 baseline_bytes=9692
sha256(first 9692 bytes)=def65f7909860585345ab97c948c8ad4e5229b26222c407125ac6fdeb3d88dc0
prefix_unchanged=True
GLM P0-T02 entry headings:
  line 59: ### [2026-12-12 11:47] [GLM-5.4] [P0-T02] [START]
  line 65: ### [2026-12-12 11:51] [GLM-5.4] [P0-T02] [CHECKPOINT]
  line 71: ### [2026-12-12 11:58] [GLM-5.4] [P0-T02] [CHECKPOINT]
  line 78: ### [2026-12-12 12:08] [GLM-5.4] [P0-T02] [SUBMIT]
--- git status -s (after report + SUBMIT + STATE) ---
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/reports/P0_T02_REPORT.md
?? .ai-ops/tasks/P0_T02.md
?? backend/
?? scripts/setup_llama_server.ps1
?? tests/test_toolchain_setup.py
```

## 4. Hardware & Latency Metrics

Not an audio / AI / pipeline task, so model metrics do not apply; nothing below is extrapolated.

- **Peak VRAM:** not applicable — no model is loaded by this task. Two idle readings were taken with different
  tools, which account memory differently under WDDM: NVML (`pynvml`, the Constitution's measurement method)
  reports `total_MiB 6144, used_MiB 143, free_MiB 6001` (S5); `llama-server --list-devices` reports
  `6143 MiB, 5161 MiB free` (Command 2c). The 4.80 GB ceiling itself is untouched here.
- **CPU Usage (Avg / Peak):** not measured — the task runs package installation and short version/ device probes only.
- **Latency Waterfall:** not applicable. Wall-clock figures that are in the raw output: the `-Force` download +
  extraction + verification of `llama-server` took `128.9 s` (S4b); the pytest duration is on the last line of
  Command 3.

## 5. DoD Self-Checklist

- [x] `D:\BTL\.venv\Scripts\python.exe --version` reports `Python 3.12.10` (Command 1a); the venv was created with `py -3.12`, not 3.14.
- [x] All core dependencies installed from prebuilt wheels with zero MSVC compilation: `--only-binary=:all:`, 58 wheel downloads and 0 source-build markers (S1), `pip check` clean (S2); `onnxruntime` is CPU-only — no `CUDAExecutionProvider` (S5, `test_onnxruntime_is_cpu_only`).
- [x] `ctranslate2.get_cuda_device_count() >= 1` under `D:\BTL\.venv\Scripts\python.exe` (S5 prints `cuda_device_count = 1`; `test_ctranslate2_sees_the_cuda_gpu`).
- [x] `D:\BTL\models\llama-bin\llama-server.exe` installed by `scripts/setup_llama_server.ps1` (S4b); `--version` exits 0 and `--list-devices` detects the RTX 3050 CUDA device (Commands 2b, 2c).
- [x] `pytest` passes 100%: `test_toolchain_setup.py` 23 tests (≥ 7 required) and `test_env_audit.py` 62 tests → `85 passed, 21 subtests passed` (Command 3).
- [x] `ruff check` exits 0 with zero errors on `backend/` and `tests/test_toolchain_setup.py` (Command 4).
- [x] `capture-system-or-process-audio` wheel probe documented: a prebuilt `cp311-abi3-win_amd64` wheel exists and installs without MSVC, so it is in `requirements.txt` and its import is verified (S2, S3, S5, `test_core_library_imports[capture_system_or_process_audio]`).
- [x] Zero `TODO`, `FIXME`, `XXX`, `pass` statements, `NotImplementedError`, mocks, stubs or hardcoded hardware checks in production code (Commands 5a, S9). `monkeypatch` is used only in `tests/`.
- [x] Zero lingering `llama-server` processes (Command 5b, S9 `llama_server_processes=0`, `test_no_llama_server_process_is_left_running`).
- [x] `git status -s` shows only Allowed Files + the allowed touchpoints; the pre-existing entries are Gemini Neon's Control Plane files, untouched; zero files from `.venv\` or `models\` are listed or tracked (Command 5c, S9).
- [x] Temp archive cleanup in `finally` (script) and no `llama-setup-*` directory left in `%TEMP%` (S9).
- [x] `PROGRESS_LOG.md` is append-only: the 9692 bytes it had before this task hash-match the baseline and git reports 0 deletions (S9, re-verified in S10).
- [x] Cleanup & Windows compatibility: `pathlib` paths, PowerShell 5.1 syntax only (no `&&`, `rm -rf`, `grep`), tool caches and temporary files removed (S9, S10).

## 6. Notes / Risks for Gemini Neon

Decisions GLM made where reality differed from the Work Order's assumptions. None blocked the task; please confirm or overrule.

1. **GitHub `releases/latest` does not point at the binaries (script logic).** `https://api.github.com/repos/ggml-org/llama.cpp/releases/latest`
   returns the stable tag `v1.1.1` (published 2026-12-04) with a single asset and no Windows build, because every
   `b<N>` build is published as a **pre-release**. The script therefore asks `releases/latest` first, as specified,
   and only when that release has no usable asset pair does it list `releases?per_page=30` and take the newest
   non-draft release that has one — here `b13171` (2026-12-11). It logs the endpoint, the tag and both asset names.
   Assets selected: `llama-b13171-bin-win-cuda-12.4-x64.zip` (377,856,069 bytes) and
   `cudart-llama-bin-win-cuda-12.4-x64.zip` (391,443,627 bytes), SHA256 `EEB76673…07207B` and `8C79A9B2…2AE1D6`.
2. **What "verifies" can mean for these downloads.** The releases publish no `.sha256` sidecar files for the Windows
   assets, so the script verifies each download against the size reported by the GitHub API, prints the archive
   SHA256 for traceability, and then requires `--version` and `--list-devices` to exit 0 with a CUDA device line.
   Asset selection prefers the CUDA 12.4 pair and otherwise takes the highest CUDA version that does not exceed the
   driver's level (read from `nvidia-smi`, both banner formats); the same release also ships `cuda-13.5` builds,
   which this driver (CUDA 13.3) would not run.
3. **The Work Order's pytest command does not load `backend/pyproject.toml`.** Passing absolute test paths makes
   pytest choose `D:\BTL` as rootdir (header: `rootdir: D:\BTL`, `asyncio: mode=Mode.STRICT`), so
   `pythonpath = ["."]` and `asyncio_mode = "auto"` are not in effect for that command and the `pytest-asyncio`
   plugin prints one `PytestDeprecationWarning`. Nothing depends on it: the test module puts `backend\` on
   `sys.path` itself and there are no async tests, so the result is identical either way (S6 shows the run with the
   config loaded). GLM added `asyncio_default_fixture_loop_scope = "function"` to the `[tool.pytest.ini_options]`
   table so that runs which do load the config are warning-free. If you want the config to apply to the standard
   command, it needs `-c D:\BTL\backend\pyproject.toml` or a root-level config file (your call).
4. **P0-T01 Python files do not pass the new ruff config (out of scope, not touched).**
   `scripts/env_audit.py` + `tests/test_env_audit.py` produce 93 findings under `backend/pyproject.toml`
   (90 × E501, 2 × SIM112, 1 × SIM117) — S7. Worth a small lint-cleanup micro-task before the rule is enforced
   repo-wide.
5. **A defect GLM introduced and fixed during the task.** The first full run of `setup_llama_server.ps1` failed at
   its final step because the CUDA-detection regex targeted the old `Device 0:` layout (S4a). After the fix the
   script passed the idempotent path and a complete `-Force` reinstall (S4b); the script has not changed since.
6. **Facts relevant for Phase 1 / Phase 2 planning:**
   - `ctranslate2 4.9.2` loads CUDA with `nvidia-cublas-cu12 12.9.2.10` + `nvidia-cudnn-cu12 9.29.0.40` through
     `app.register_cuda_dll_dirs()` (registered `nvidia` bin dirs: `cublas`, `cuda_nvrtc`, `cudnn`; `cuda_nvrtc`
     came in as a dependency of the cublas wheel). Three directories are registered, not only the two named in the Work Order.
   - `register_cuda_dll_dirs()` is **explicit, not run at import** of `app`. It must be called once at process
     start, before `ctranslate2` / `faster_whisper` are imported and before worker threads exist (editing
     `os.environ` is not thread-safe on Windows). The test suite does this in a session-scoped fixture.
   - `capture-system-or-process-audio 1.4.1` is installed and imports, but was **not functionally exercised**
     (no capture test) — that belongs to the Phase 2 audio work.
   - Default `python` on `PATH` is still 3.14.6; only `.venv` is 3.12.10. `pycaw 20260927`, `comtypes 1.5.0`,
     `sounddevice 0.5.6`, `numpy 2.5.5`, `onnxruntime 1.32.0`, `faster-whisper 1.2.1` are the installed versions.
   - `llama-server.exe` in `b13171` is a small launcher (`llama-server-impl.dll` holds the server); the CUDA 12.4
     runtime DLLs (`cudart64_12.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`) sit next to it in `models\llama-bin\`,
     so the process keeps its own runtime and needs no system CUDA Toolkit.
   - Footprint: `.venv` 2,441.6 MB (9,902 files) and `models\llama-bin` 1,389.9 MB (57 files), both git-ignored.
7. **Git state.** The baseline captured at 11:45 already contained Gemini Neon's ` M .ai-ops/PROGRESS_LOG.md`,
   ` M .ai-ops/RESUME_CONTEXT.md`, ` M .ai-ops/STATE.json`, ` M .ai-ops/TASK_BOARD.md` and `?? .ai-ops/tasks/P0_T02.md`.
   Their numstat (`8 8`, `20 20`, `1 1`) and modification times (≤ 11:42) are unchanged (S9); only `STATE.json`'s
   `next_actor` and the appended log are GLM's touchpoints.
8. **Network dependency of the setup script.** It uses the unauthenticated GitHub REST API (60 requests/hour per
   address) and downloads from GitHub release storage; a full install downloads about 734 MB and took `128.9 s`
   here (S4b). Re-running without `-Force` takes the idempotent path and makes no network request.
9. **Tooling limits.** `mypy` / `pyright` are not installed and were not run; type checking of
   `backend/app/__init__.py` rests on annotations plus the 85 passing tests.
