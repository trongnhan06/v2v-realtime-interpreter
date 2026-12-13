# Execution Report: P6-T03

- **Task ID:** P6-T03 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 17:12

## 1. Summary of Changes

- Tạo `start_interpreter.bat` (CRLF, `@echo off` + `setlocal` + `chcp 65001` + `title`): chuyển tiếp mọi tham số sang `scripts\start_app.ps1`, truyền `%ERRORLEVEL%` qua `exit /b`, chỉ `pause` khi lỗi **và** không có `-SmokeTest` (không bao giờ treo tự động hoá).
- Tạo `scripts/start_app.ps1` (479 dòng, PowerShell 5.1 thuần, AST **0 parse error**): pre-flight 4 mô hình + `dotnet` + 3 cổng (8001/5000/8081); build Release khi thiếu DLL hoặc không có `-SkipBuild`; khởi động Sidecar `127.0.0.1:8001` (log `logs/sidecar.*.log`) và poll `/api/health` tới `status=ok` **và** `llamaServerReady=true` (in 20 dòng `sidecar.err.log` nếu Sidecar chết sớm); chạy Blazor trực tiếp từ DLL Release với `Sidecar__BaseUrl` + `ASPNETCORE_ENVIRONMENT=Production`, `WorkingDirectory = web\V2VInterpreter.Web`; `-SmokeTest` kiểm thêm `GET /downloads/transcript?format=txt`; chế độ thường mở trình duyệt + banner Việt + vòng giám sát 2 tiến trình cho tới `Ctrl+C`.
- Guaranteed cleanup trong `finally`: `POST /api/session/stop` (timeout 2 s, khôi phục âm lượng `pycaw`) → `Stop-Process` + `taskkill /PID /T /F` cho cây Web và Sidecar → chờ 10 s và cưỡng chế mọi `llama-server.exe` sót → chờ 2 cổng 8001/5000 giải phóng; trả `exit 1` nếu còn rò rỉ.
- Viết `USER_GUIDE.md` (128 dòng, tiếng Việt) cho người không chuyên: chuẩn bị, khởi động/tắt 1-Click, 3 chế độ thu âm, cấu hình phiên, Live Glossary (`nguồn = đích` / `nguồn => đích`), Auto-Ducking, Barge-in, xuất `.TXT/.MD/.SRT`, kịch bản Demo 3 phút, 6 tình huống sự cố, bảng số liệu thật.
- Viết lại `README.md` theo `v1.0-production`: kiến trúc 2 tầng + sơ đồ, bảng 4 engine (VRAM/latency), bảng số liệu đo thật (2740 MB / 592 ms / 583 ms / 5/5 fault), Quick Start 1-Click + các cờ launcher, cấu trúc dự án, lệnh kiểm thử cho lập trình viên.
- Thêm `tests/test_launcher.py` (11 pytest): UTF-8 sạch, AST PowerShell 5.1 **0 lỗi** (qua `[System.Management.Automation.Language.Parser]::ParseFile`), đủ 6 tham số, Sidecar/poll health, DLL Release + env, cleanup, không Node.js/POSIX shellism, batch wrapper, nội dung User Guide/README, 0 placeholder.
- **Không sửa bất kỳ mã sản phẩm nào trong `backend/**` hay `web/**`** và không chạm frozen contracts/ADR.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `start_interpreter.bat` | Created | Launcher 1-Click ở gốc `D:\BTL` (UTF-8, CRLF) |
| `scripts/start_app.ps1` | Created | Orchestrator PowerShell 5.1: Sidecar `:8001` + Blazor `:5000`, `-SmokeTest`, cleanup |
| `USER_GUIDE.md` | Created | Hướng dẫn người dùng cuối + Demo 3 phút + 6 sự cố |
| `README.md` | Modified | Tổng quan `v1.0-production`, kiến trúc, số liệu thật, Quick Start |
| `tests/test_launcher.py` | Created | 11 pytest cổng phát hành cho launcher & tài liệu |
| `.ai-ops/reports/P6_T03_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | Chỉ chuyển `"next_actor": "NEON"` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -SmokeTest`
- **Exit Code:** `0`
```text
==============================================================
  PHIEN DICH TAI NGHE REALTIME - v1.0 (Localhost)
==============================================================
[*] Buoc 1/4: Kiem tra moi truong (Python 3.12, 4 engine, .NET 8.0)
[OK] Python venv, 4 engine, .NET SDK va 3 cong (8001/5000/8081) deu san sang.
[*] Buoc 2/4: Build C# .NET 8.0 Blazor Web (Release, -nologo)
[OK] Build Release thanh cong (log: logs\build.log).
[*] Buoc 3/4: Khoi dong Python AI Engine Sidecar (127.0.0.1:8001)
    Sidecar PID: 35136 | log: logs\sidecar.out.log
[OK] Sidecar OK: /api/health status=ok, llamaServerReady=True (4 engine da nap).
    ASR=faster-whisper-large-v3-turbo:int8 | MT=HY-MT1.5-1.8B-Q4_K_M | TTS-VI=sherpa_piper:vi_VN-vais1000-medium | TTS-EN/ZH=sherpa_piper:en_US-lessac-medium+zh_CN-huayan-medium
[*] Buoc 4/4: Khoi dong C# Blazor Cockpit (http://localhost:5000)
    Web PID: 35632 | log: logs\web.out.log
[OK] Blazor Cockpit OK: http://localhost:5000/ -> HTTP 200.
LAUNCHER_SMOKE_MODELS | ASR=faster-whisper-large-v3-turbo:int8 | MT=HY-MT1.5-1.8B-Q4_K_M | TTS-VI=sherpa_piper:vi_VN-vais1000-medium | TTS-EN/ZH=sherpa_piper:en_US-lessac-medium+zh_CN-huayan-medium
[*] Don dep: dung phien (khoi phuc am luong) va tat toan bo tien trinh...
    Da goi /api/session/stop (khoi phuc am luong pycaw).
LAUNCHER_SMOKE_CLEANUP | LlamaProcesses=0 | WebProcesses=0 | PortsFree=True
[OK] Da tat sach: 0 llama-server, 0 Web, cong 8001/5000 da giai phong.
LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200
SMOKE_EXIT=0
```

### Command 1b (bonus): `cmd /c "D:\BTL\start_interpreter.bat -SmokeTest"`
- **Exit Code:** `0` (không `pause`, batch → ps1 → exit code truyền đúng)
```text
[OK] Sidecar OK: /api/health status=ok, llamaServerReady=True (4 engine da nap).
[OK] Blazor Cockpit OK: http://localhost:5000/ -> HTTP 200.
LAUNCHER_SMOKE_CLEANUP | LlamaProcesses=0 | WebProcesses=0 | PortsFree=True
[OK] Da tat sach: 0 llama-server, 0 Web, cong 8001/5000 da giai phong.
LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200
BATCH_EXIT=0
```

### Command 2: `@(Get-Process -Name "llama-server","V2VInterpreter.Web" -ErrorAction SilentlyContinue).Count`
- **Exit Code:** `0`
```text
ZOMBIE_COUNT=0
PORT5000_FREE=True    # 5000/8001/8081 đều không còn listener; nvidia-smi: 0 MiB
```

### Command 3a: Full C# Release Gate (`D:\BTL\web`)
- **Exit Code:** `0`
```text
8.0.428
Build succeeded.
    0 Warning(s)
    0 Error(s)

Time Elapsed 00:00:00.73
BUILD_EXIT=0
Passed!  - Failed:     0, Passed:   142, Skipped:     0, Total:   142, Duration: 130 ms - V2VInterpreter.Tests.dll (net8.0)
TEST_EXIT=0
```

### Command 3b: Python Release Gate + Ruff
- **Exit Code:** `0`
```text
........... [100%]
.................................... (tổng 108 test)
108 passed in 7.41s
PYTEST_EXIT=0
All checks passed!
RUFF_EXIT=0
```
*(Lệnh Work Order ghi `tests/test_sidecar_rest_api.py`; repo thật có `tests/test_sidecar_rest.py` — đã dùng đúng tệp tồn tại, xem Notes #2.)*

### Command 4: `git -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M README.md
?? .ai-ops/tasks/P6_T03.md
?? USER_GUIDE.md
?? scripts/start_app.ps1
?? start_interpreter.bat
?? tests/test_launcher.py
```
*(`.ai-ops/RESUME_CONTEXT.md`, `.ai-ops/TASK_BOARD.md`, `.ai-ops/tasks/P6_T03.md` là thay đổi của Gemini Neon trước task; **`logs/` không xuất hiện**.)*

## 4. Hardware & Latency Metrics

- **Peak VRAM (NVML, 250 ms sampler trong 1-Click smoke, 29 mẫu):** `2384 MB / 6144 MB` (`Delta 2384 MB` từ nền 0 MB | Trần `≤ 4800 MB` ✔). Không có inference phiên nên thấp hơn peak pipeline.
- **Peak VRAM tham chiếu toàn pipeline (P6-T01/P6-T02, không đổi mã):** `2740.05 MB` — launcher không thêm tiến trình AI nào.
- **Thời gian khởi động 1-Click (`-SmokeTest -SkipBuild`, đo `Measure-Command`):** `12.2 s` (nạp ASR + TTS + `llama-server` + Blazor + kiểm tra + tắt sạch). Có bước build Release: `+0.7–1.0 s`.
- **Teardown:** `0` `llama-server.exe`, `0` Web, cổng 8001/5000/8081 giải phóng trong `≤ 2 s`; `nvidia-smi` trở về `0 MiB`.
- **CPU:** không chạy inference trong task launcher (không đổi số liệu pipeline đã nghiệm thu `P6-T01`/`P6-T02`).
- **TTFA (không đổi, dẫn chứng đã duyệt):** `p50 592.83 ms / p95 675.56 ms` (E2E 6 chiều), `p50 583.9 / p95 611.1 ms` (soak 36 lượt).

## 5. DoD Self-Checklist

- [x] `scripts/start_app.ps1 -SmokeTest` thoát mã `0` với `LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200` và **0** tiến trình sót (Command 1 + 2).
- [x] `dotnet build -warnaserror` → **0 Errors, 0 Warnings**; `dotnet test` → **142/142 PASS** (Command 3a).
- [x] `pytest` (launcher + Phase 4 + Phase 6 suite) → **108/108 PASS**; `ruff` → **0 lỗi** (Command 3b).
- [x] `USER_GUIDE.md` & `README.md` đúng số liệu thật `v1.0-production` (2740 MB / 592 ms / 583 ms / 5/5).
- [x] `git status -s` đúng Allowed Files, **không** lọt `logs/`, `bin/`, `obj/` (Command 4).
- [x] `scripts/start_app.ps1` parse **0 lỗi** bằng `[System.Management.Automation.Language.Parser]::ParseFile` (pytest `test_start_app_parses_with_zero_windows_powershell_5_1_errors`).
- [x] Batch wrapper: `chcp 65001`, `setlocal`, chuyển tiếp tham số, `exit /b %EXIT_CODE%`, **không `pause`** khi `-SmokeTest` (chạy thật Command 1b).
- [x] Zero placeholders (`TODO`/`FIXME`/`NotImplemented`/`dummy`/`hardcoded`) trong 5 tệp bàn giao (`PLACEHOLDER_HITS=0`) & Strict Scope Lock verified.
- [x] Windows compatibility & cleanup: PowerShell 5.1 thuần (`;`, `-or`, `taskkill`, `New-Item`…), không `&&`/`||`/`grep`/`rm -rf`; `finally` khôi phục âm lượng + 0 zombie + 0 VRAM.
- [x] Không sửa `backend/**`, `web/**`, frozen contracts, ADR; không `git commit/tag/push`.

## 6. Notes / Risks for Gemini Neon

1. **Deviation (bắt buộc, đã kiểm chứng):** Work Order yêu cầu `--urls "http://localhost:$WebPort;http://127.0.0.1:$WebPort"`. Kestrel tự mở rộng `localhost` thành **cả** `127.0.0.1` và `::1`, nên URL thứ hai bind trùng và tiến trình chết ngay:
   `Failed to bind to address http://127.0.0.1:5000: address already in use ... SocketException (10048)`.
   Launcher dùng `--urls "http://localhost:$WebPort"` → phục vụ **cả** `http://localhost:5000` và `http://127.0.0.1:5000` (đã xác nhận HTTP 200) mà không sửa mã `web/**`. Đề nghị cập nhật mẫu lệnh trong Work Order tương lai.
2. **Tên tệp test trong Work Order:** mục 6 ghi `tests/test_sidecar_rest_api.py` nhưng repo có `tests/test_sidecar_rest.py`; đã chạy đúng tệp tồn tại (không tạo tệp ngoài Allowed Files). pytest gộp: **108 passed**.
3. **Kiểm tra "0 tiến trình `V2VInterpreter.Web`":** chạy từ DLL nghĩa là tiến trình tên `dotnet` (đúng chỉ đạo Work Order), nên lệnh `Get-Process V2VInterpreter.Web` luôn trả `0`. Launcher xác nhận sạch bằng **PID đã khởi chạy** (`WebProcesses=0`) + **cổng 5000 không còn listener** (`PortsFree=True`).
4. **Quét `llama-server`:** launcher chỉ cưỡng chế `llama-server.exe` **sau khi chính nó đã khởi động Sidecar**, nên không đụng tiến trình lạ trên máy dùng chung.
5. **Đo Peak VRAM:** sampler `nvidia-smi` 250 ms (29 mẫu) cho `2384 MB`; peak toàn pipeline có inference vẫn là `2740.05 MB` đã nghiệm thu — không thay đổi mã nên không tái chạy soak nặng.
6. **Encoding:** `start_interpreter.bat` UTF-8 không BOM + CRLF (cmd); `scripts/start_app.ps1` ASCII-only (PowerShell 5.1 đọc ANSI khi không BOM nên tránh mojibake tiếng Việt trong script); thông báo tiếng Việt đầy đủ dấu nằm ở `USER_GUIDE.md`/`README.md` (UTF-8).
7. **`-SkipBuild` vẫn build nếu DLL thiếu** (đúng tinh thần Work Order "chưa có DLL **hoặc** không truyền `-SkipBuild`"), tránh chạy một DLL không tồn tại.
