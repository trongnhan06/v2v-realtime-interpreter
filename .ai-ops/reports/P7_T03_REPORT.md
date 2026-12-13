# Execution Report: P7-T03

- **Task ID:** P7-T03 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 20:15

## 1. Summary of Changes

- **Phụ đề Mới nhất trên cùng (Newest-First):** `LiveSubtitleFeedController` thêm `NewestFirst = true`, `DisplayItems`, `ToggleSortOrder()`, `EstimatedAudioLagMs`; `LiveSubtitlePanel` render `DisplayItems` bằng `@for`, ghim câu #1 với class `subtitle-item-latest` + chip `Mới nhất` và nút đổi thứ tự `↓ Mới nhất trên cùng` / `↑ Cũ → Mới`. `Items` (và export `.TXT/.MD/.SRT`) vẫn giữ nguyên thứ tự xuôi thời gian.
- **Độ trễ loa trung thực:** `Home.razor` thêm ô `Độ trễ loa` = `latestLatency.totalTtfaMs + ttsQueueSeconds × 1000` (InvariantCulture, hiển thị `—` khi chưa có số liệu).
- **Đầu ra theo hệ thống Windows:** `ApplyDevices` không còn tự ghim ID loa; mặc định `OutputDeviceId = null`, chỉ giữ thiết bị đã ghim nếu còn tồn tại, tự lùi về `null` khi rút/ngắt Bluetooth. `SessionControlPanel` luôn có option đầu tiên `Theo mặc định hệ thống Windows (Tự động chuyển)` + nhãn `(1.0x–1.35x)` (khớp `MAX_SPEED_FACTOR = 1.35` của playback).
- **Ô ghim nhanh Tên riêng:** `GlossaryDrawerController.AddProperNounsAsync` tách theo `, ; \r \n`, trim, dedupe case-insensitive, tạo entry `Name → Name` (`sourceLang = auto`, notes `Tên riêng — giữ nguyên`) và chỉ gọi **1 lần** `PUT /api/glossary`; UI thêm hàng `Tên riêng cần giữ nguyên` + nút `Ghim tên riêng`.
- **Smart Launcher + 1-Click Stop:** `start_app.ps1` thêm `Test-IsOwnAppProcess` + `Get-PortOwnerProcessIds`: nếu **tất cả** tiến trình giữ `8001/5000/8081` đều thuộc `D:\BTL` thì gọi `/api/session/stop` (khôi phục `pycaw`) rồi `taskkill /T /F` + chờ cổng trống; tiến trình lạ vẫn bị từ chối kèm tên + PID. `stop_interpreter.bat` mới tắt sạch Sidecar/Web/`llama-server` thuộc `D:\BTL`, banner `v1.1`.
- **Tài liệu & test:** `USER_GUIDE.md`/`README.md` cập nhật `v1.1-realtime` (số liệu thật `P7-T01`/`P7-T02`), `tests/test_launcher.py` thêm gate cho reclaim + `stop_interpreter.bat`, xUnit bổ sung 13 test (155 tổng).

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `web/V2VInterpreter.Web/Services/LiveSubtitleFeedController.cs` | Modified | `NewestFirst`, `DisplayItems`, `ToggleSortOrder`, `EstimatedAudioLagMs` |
| `web/V2VInterpreter.Web/Components/LiveSubtitlePanel.razor` | Modified | Render newest-first, highlight #1, nút đổi thứ tự |
| `web/V2VInterpreter.Web/Services/SessionControlController.cs` | Modified | `ApplyDevices` mặc định `OutputDeviceId = null` + fallback khi rút thiết bị |
| `web/V2VInterpreter.Web/Components/SessionControlPanel.razor` | Modified | Option hệ thống Windows + nhãn `1.0x–1.35x` |
| `web/V2VInterpreter.Web/Services/GlossaryDrawerController.cs` | Modified | `AddProperNounsAsync` (1 PUT, dedupe, validate) |
| `web/V2VInterpreter.Web/Components/GlossaryDrawer.razor` | Modified | Ô `Tên riêng cần giữ nguyên` + nút `Ghim tên riêng` |
| `web/V2VInterpreter.Web/Components/Pages/Home.razor` | Modified | Ô telemetry `Độ trễ loa` |
| `web/V2VInterpreter.Web/wwwroot/app.css` | Modified | `.subtitle-item-latest`, `.latest-chip`, `.sort-toggle`, `.glossary-proper-nouns` |
| `web/V2VInterpreter.Tests/SessionControlTests.cs` | Modified | Default `OutputDeviceId == null`, giữ pin khi còn thiết bị, fallback khi rút |
| `web/V2VInterpreter.Tests/SubtitleAndGlossaryTests.cs` | Modified | 10 test mới: DisplayItems/Toggle/EstimatedAudioLagMs/AddProperNounsAsync |
| `scripts/start_app.ps1` | Modified | Smart reclaim tiến trình cũ thuộc `D:\BTL`, banner `v1.1` |
| `stop_interpreter.bat` | Created | 1-Click Stop (session stop → kill own stack → xác nhận 0 sót) |
| `tests/test_launcher.py` | Modified | Gate reclaim/stop batch + docs `v1.1` |
| `USER_GUIDE.md` | Modified | Hướng dẫn `v1.1-realtime` (loa tự chuyển, newest-first, ghim tên riêng, stop) |
| `README.md` | Modified | `v1.1-realtime` + số liệu thật `P7-T01`/`P7-T02` |
| `.ai-ops/reports/P7_T03_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | Chỉ `next_actor: "NEON"` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `dotnet --version` + `dotnet build ... -warnaserror` + `dotnet test ...`
- **Exit Code:** `0`
```text
PS_PARSE_ERRORS=0
DOTNET_VERSION=8.0.428

Build succeeded.
    0 Warning(s)
    0 Error(s)
BUILD_EXIT=0
Passed!  - Failed:     0, Passed:   155, Skipped:     0, Total:   155, Duration: 129 ms - V2VInterpreter.Tests.dll
(net8.0)
TEST_EXIT=0
```
*(`PS_PARSE_ERRORS=0` là kết quả `Parser::ParseFile` trên `scripts/start_app.ps1` — PowerShell 5.1 AST sạch.)*

### Command 2: `pytest` (launcher + Phase 7 suite) & `ruff`
- **Exit Code:** `0`
```text
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml `
  D:\BTL\tests\test_launcher.py D:\BTL\tests\test_continuous_realtime.py `
  D:\BTL\tests\test_proper_noun_shield.py D:\BTL\tests\test_audio_playback.py `
  D:\BTL\tests\test_pipeline_vad.py D:\BTL\tests\test_pipeline_orchestrator.py -q --tb=short

........................................................................ [ 55%]
..........................................................               [100%]
130 passed in 6.85s
PYTEST_EXIT=0

D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\tests\test_launcher.py
All checks passed!
RUFF_EXIT=0
```

### Command 3: `cmd /c "D:\BTL\start_interpreter.bat -SmokeTest"` + `stop_interpreter.bat -Silent`
- **Exit Code:** `0` (cả hai)
```text
[*] Buoc 4/4: Khoi dong C# Blazor Cockpit (http://localhost:5000)
[OK] Blazor Cockpit OK: http://localhost:5000/ -> HTTP 200.
LAUNCHER_SMOKE_MODELS | ASR=faster-whisper-large-v3-turbo:int8 | MT=HY-MT1.5-1.8B-Q4_K_M | TTS-VI=sherpa_piper:vi_VN-vais1000-medium | TTS-EN/ZH=sherpa_piper:en_US-lessac-medium+zh_CN-huayan-medium
[*] Don dep: dung phien (khoi phuc am luong) va tat toan bo tien trinh...
    Da goi /api/session/stop (khoi phuc am luong pycaw).
LAUNCHER_SMOKE_CLEANUP | LlamaProcesses=0 | WebProcesses=0 | PortsFree=True
[OK] Da tat sach: 0 llama-server, 0 Web, cong 8001/5000 da giai phong.
LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200
SMOKE_EXIT=0

cmd /c "D:\BTL\stop_interpreter.bat -Silent"
[OK] Da tat sach toan bo ung dung Phien Dich (0 tien trinh sot).
STOP_EXIT=0
LLAMA_COUNT=0
PORT8001_BUSY=False / PORT5000_BUSY=False / PORT8081_BUSY=False
```

### Command 4: Live Smart-Reclaim proof (Sidecar cũ còn giữ `:8001` + `llama-server` `:8081`, không có launcher cha)
- **Exit Code:** `0`
```text
SIDECAR_READY=True   (uvicorn thủ công + llama-server con)
[*] Buoc 1/4: Kiem tra moi truong (Python 3.12, 4 engine, .NET 8.0)
[*] Phat hien phien cu con sot - dang tu dong don sach (khoi phuc am luong pycaw)...
[!] Phat hien phien cu con sot -> da tu dong don sach de khoi dong lai.
[OK] Python venv, 4 engine, .NET SDK va 3 cong (8001/5000/8081) deu san sang.
...
LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200
EXIT=0
```

### Command 5: UI markup thật từ Kestrel (`Invoke-WebRequest http://localhost:5000/`)
- **Exit Code:** `0`
```text
HTML_LENGTH=10101
FOUND: Theo mặc định hệ thống Windows (Tự động chuyển)
FOUND: Độ trễ loa
FOUND: Tên riêng cần giữ nguyên
FOUND: 1.0x–1.35x
export-bar"><button type="button" class="button-ghost button-compact sort-toggle"
  title="&#x110;&#x1ED5;i th&#x1EE9; t&#x1EF1; hi&#x1EC3;n th&#x1ECB; ph&#x1EE5; &#x111;&#x1EC1;">&#x2193; M&#x1EDB;i nh&#x1EA5;t tr&#xEA;n c&#xFB;ng</button>
```
*(Blazor HTML-encode chuỗi từ biểu thức C# thành numeric entities — trình duyệt hiển thị `↓ Mới nhất trên cùng`.)*

## 4. Hardware & Latency Metrics

- **Peak VRAM (live `-SmokeTest`, nạp đủ 4 engine, không chạy inference):** `2384 MB / 6144 MB` (sampling `nvidia-smi` 400 ms) — trần `≤ 4800 MB`. GPU baseline lúc bắt đầu: `0 MiB` (driver `610.78`).
- **CPU Usage:** không áp dụng cho task UI/launcher (không đổi đường inference); không đo để tránh bịa số liệu.
- **Latency / Quality:**
  - `stop_interpreter.bat -Silent` end-to-end: **`4258 ms`** (gồm khởi tạo PowerShell 5.1 + chờ 800 ms + xác nhận 0 sót).
  - Smart reclaim: phát hiện → POST `/api/session/stop` → kill tree → cổng `8001/5000/8081` trống trong **< 8 s** (timeout gate), smoke PASS ngay sau đó.
  - Hot-swap loa mặc định Windows: **`72.75–85.27 ms`** (`P7-T02`); Độ trễ loa hiển thị = TTFA + queue TTS (`EstimatedAudioLagMs`), công thức có unit test riêng.

## 5. DoD Self-Checklist

- [x] `dotnet build -warnaserror`: **0 Errors / 0 Warnings**; `dotnet test`: **155/155 PASS** (tăng 13 test so với 142).
- [x] `pytest` launcher + Phase 7 suite: **130/130 PASS**; `ruff`: **0 lỗi**.
- [x] `start_interpreter.bat -SmokeTest` exit `0` + `LAUNCHER_SMOKE_PASS`; `stop_interpreter.bat -Silent` exit `0`; **`0` zombie `llama-server`**, cả 3 cổng trống.
- [x] Smart reclaim chạy thật (Command 4): chỉ dọn tiến trình thuộc `D:\BTL`; nhánh tiến trình lạ vẫn `exit 1` kèm tên + PID.
- [x] Zero placeholders: quét toàn bộ marker placeholder trên 13 tệp sản phẩm đã chạm → `NO_PLACEHOLDER_MARKERS`.
- [x] Strict Scope Lock: `git status -s` chỉ có tệp trong Allowed Files (xem Notes #1) + 3 touchpoint `.ai-ops`.
- [x] Windows compatibility & cleanup: PowerShell 5.1 AST 0 lỗi, không `&&`/`||`/POSIX; taskkill redirection do `cmd.exe` sở hữu để stderr không bao giờ thành terminating error.
- [x] `USER_GUIDE.md` & `README.md` cập nhật `v1.1-realtime`; báo cáo + `[SUBMIT]` + `STATE.json next_actor` đã ghi.

## 6. Notes / Risks for Gemini Neon

1. **`git status -s` có 4 tệp `.ai-ops/` do NEON tạo trước khi giao việc** (`RESUME_CONTEXT.md`, `TASK_BOARD.md`, `STATE.json`, `tasks/P7_T03.md` untracked) — DeepSeek **không** sửa các tệp này (chỉ đổi đúng `next_actor` trong `STATE.json`).
2. **Bug thật đã gặp & sửa trong live reclaim:** `taskkill /T /F` in stderr (`access denied` cho child `conhost`) trở thành terminating error khi `$ErrorActionPreference='Stop'` → launcher exit 1. Đã chuyển redirection sang `cmd.exe /d /c` và thêm fallback `Stop-Process` + `Wait-PortsFree` lần 2; live reclaim PASS (Command 4).
3. **`OutputDeviceId` mặc định `null`:** nút `Làm mới` (gọi `InitializeAsync`, `preserveSelection: false`) sẽ bỏ pin thủ công khi phiên đang Idle — đúng đặc tả WO §5.2; khi phiên `Running`, `ApplyStatus` khôi phục `config.OutputDeviceId` nếu có.
4. **Nhãn `1.0x–1.35x`:** đã đối chiếu `backend/app/audio/playback.py` (`MAX_SPEED_FACTOR = 1.35`) — nhãn trung thực, không phải hằng số giả.
5. Bộ pytest trong Verification Command #2 hiện **130 test** (gồm 13 test launcher). Con số **138** ở `P7_T02_REVIEW` là **tập 6 file khác** (`pipeline_mt/context/tts`…), không phải mất test — không có test nào bị xóa.
