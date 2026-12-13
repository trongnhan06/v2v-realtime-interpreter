# Execution Report: P5-T03

- **Task ID:** P5-T03 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 15:49

## 1. Summary of Changes

- Hoàn thiện **Luồng phụ đề song ngữ trực tiếp**: `SubtitleUtteranceItem` + `LiveSubtitleFeedController` ghép mượt `PartialAsr → FinalAsr → PartialMt → FinalMt` theo `UtteranceId` (fallback `seq-{Sequence}`), giữ `SourceText` khi event MT không lặp lại, trần cứng `MaxItems = 200`, `FinalizedCount`, `IsDuckingActive`, `CurrentTtsSpeedMultiplier/QueueSeconds`, `LatestTelemetry`, `LatestLatency`, `MedianTtfaMs` (cửa sổ trượt 20 mẫu; lẻ lấy giữa, chẵn lấy trung bình 2 giữa), `Clear()`, `StateChanged` cô lập exception từng listener.
- Hoàn thiện **Ngăn kéo Từ điển chuyên ngành sống**: `GlossaryDrawerController` tải `GET /api/glossary`, validate tiếng Việt (rỗng / `TargetLang == Auto` / trùng cặp ngôn ngữ), dedupe case-insensitive theo `(SourceTerm, SourceLang, TargetLang)` (bản mới thay bản cũ), lọc `FilteredEntries` không phân biệt hoa thường trên cả `SourceTerm`/`TargetTerm`/`Notes`, thêm/xóa theo entry (an toàn khi đang lọc)/nhập nhanh `=>` & `=`/xóa toàn bộ — mỗi thao tác đúng **1 lần** `PUT /api/glossary` để ASR & MT áp dụng nóng.
- Thêm **Xuất biên bản 1-Click** không cần JS: `TranscriptDownloadHelper.TryParseFormat` + Minimal API `GET /downloads/transcript?format=txt|md|srt` trong `Program.cs` (gọi `ISidecarApiClient.ExportTranscriptAsync`, trả `Results.File`, `400` cho format lạ, `502` khi Sidecar lỗi).
- 2 component mới `LiveSubtitlePanel.razor` (danh sách cuộn 520px, badge `Đang dịch.../Hoàn tất`, cặp ngôn ngữ, độ trễ TTFA/ASR/MT/TTS, 3 link tải + Xóa màn hình) và `GlossaryDrawer.razor` (thu gọn/mở rộng, form thêm nhanh, tìm kiếm, danh sách xóa theo entry, khu nhập hàng loạt) — cả hai `@implements IAsyncDisposable` + hủy đăng ký `StateChanged`.
- `Home.razor`: bỏ toàn bộ placeholder `P5-T03`/khung `_lastEvent`, cắm 2 component vào cột phải (`workspace-main`), đồng bộ ô `Phiên` theo `SessionControl.CurrentSessionState` (subscribe/unsubscribe `StateChanged`), chuyển tiếp mọi `SidecarEventDto` cho cả `SessionControl` lẫn `SubtitleFeed`, và bổ sung 3 ô telemetry `Giảm âm`, `Tốc độ TTS`, `TTFA p50` (mọi số format `CultureInfo.InvariantCulture`).
- 25 xUnit test mới (`SubtitleAndGlossaryTests.cs`) phủ hợp đồng feed/glossary/parse; `app.css` bổ sung style feed cuộn, badge draft/final, thanh export, ngăn kéo từ điển.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `web/V2VInterpreter.Web/Services/SubtitleUtteranceItem.cs` | Created | Model 1 câu phụ đề song ngữ, cập nhật tại chỗ, `IsComplete` |
| `web/V2VInterpreter.Web/Services/LiveSubtitleFeedController.cs` | Created | Scoped, pure C#: ghép 4 stage, trần 200 câu, median TTFA 20 mẫu, ducking/TTS/telemetry |
| `web/V2VInterpreter.Web/Services/GlossaryDrawerController.cs` | Created | Scoped, pure C#: tải/validate/dedupe/nhập hàng loạt/xóa + 1 PUT mỗi thao tác |
| `web/V2VInterpreter.Web/Services/TranscriptDownloadHelper.cs` | Created | Parse `format` (null/`""`→txt, case-insensitive), message lỗi tiếng Việt |
| `web/V2VInterpreter.Web/Components/LiveSubtitlePanel.razor` | Created | UI feed phụ đề + export `.TXT/.MD/.SRT` + Xóa màn hình |
| `web/V2VInterpreter.Web/Components/GlossaryDrawer.razor` | Created | UI từ điển sống (form, search, list, import hàng loạt) |
| `web/V2VInterpreter.Web/Components/Pages/Home.razor` | Modified | Cắm 2 component, telemetry mở rộng, đồng bộ `Phiên`, forward event |
| `web/V2VInterpreter.Web/Program.cs` | Modified | `AddScoped` 2 controller + `MapGet("/downloads/transcript")` |
| `web/V2VInterpreter.Web/wwwroot/app.css` | Modified | Style feed cuộn/badge/export/glossary drawer + `.workspace-main` |
| `web/V2VInterpreter.Tests/SubtitleAndGlossaryTests.cs` | Created | 25 xUnit tests deterministic (fake `ISidecarApiClient`) |
| `.ai-ops/reports/P5_T03_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | Chỉ đổi `"next_actor": "NEON"` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `Set-Location D:\BTL\web; dotnet --version`
- **Exit Code:** `0`
```text
8.0.428
```

### Command 2: `dotnet build D:\BTL\web\V2VInterpreter.sln --configuration Release -warnaserror --nologo`
- **Exit Code:** `0`
```text
  Determining projects to restore...
  All projects are up-to-date for restore.
  V2VInterpreter.Contracts -> D:\BTL\web\V2VInterpreter.Contracts\bin\Release\net8.0\V2VInterpreter.Contracts.dll
  V2VInterpreter.Web -> D:\BTL\web\V2VInterpreter.Web\bin\Release\net8.0\V2VInterpreter.Web.dll
  V2VInterpreter.Tests -> D:\BTL\web\V2VInterpreter.Tests\bin\Release\net8.0\V2VInterpreter.Tests.dll

Build succeeded.
    0 Warning(s)
    0 Error(s)

Time Elapsed 00:00:00.98
BUILD_EXIT=0
```

> Ghi chú: lần build đầu tiên sau khi thêm code là `00:00:03.08` (0 Warning / 0 Error); số trên là lần build xác nhận cuối cùng sau khi hoàn tất 100% chỉnh sửa.

### Command 3: `dotnet test D:\BTL\web\V2VInterpreter.sln --configuration Release --nologo --verbosity minimal`
- **Exit Code:** `0`
```text
Test run for D:\BTL\web\V2VInterpreter.Tests\bin\Release\net8.0\V2VInterpreter.Tests.dll (.NETCoreApp,Version=v8.0)
A total of 1 test files matched the specified pattern.

Passed!  - Failed:     0, Passed:   134, Skipped:     0, Total:   134, Duration: 130 ms - V2VInterpreter.Tests.dll (net8.0)
```
`109` test cũ + `25` test mới = **`134 / 134` PASS**.

### Command 4: Live HTTP smoke trên `http://localhost:5000` (script trong Work Order mục 6)
- **Exit Code:** `0` (script hoàn tất, `finally` dọn tiến trình con)
```text
HOME=200(9292B) | HasPlaceholderP5T03=False | HasExportLinks=True | BadFormatStatus=400
LeftoverWebProcesses=0
```

### Command 5: Kiểm chứng bổ sung tài nguyên tĩnh + marker UI + dọn tiến trình
- **Exit Code:** `0`
```text
http://localhost:5000/app.css => HTTP 200 (15462B)
http://localhost:5000/js/tabAudioCapture.js => HTTP 200 (7485B)
http://localhost:5000/js/pcm16WorkletProcessor.js => HTTP 200 (2941B)
panel-subtitles = True | export-bar = True
downloads/transcript?format=txt|md|srt = True | panel-glossary = True
glossary-search = True | workspace-main = True | placeholderP5T03 = False
LeftoverWebProcesses=0
```

### Command 6: `git -C D:\BTL status -s` + placeholder scan + đếm tệp JS
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M web/V2VInterpreter.Web/Components/Pages/Home.razor
 M web/V2VInterpreter.Web/Program.cs
 M web/V2VInterpreter.Web/wwwroot/app.css
?? .ai-ops/tasks/P5_T03.md
?? web/V2VInterpreter.Tests/SubtitleAndGlossaryTests.cs
?? web/V2VInterpreter.Web/Components/GlossaryDrawer.razor
?? web/V2VInterpreter.Web/Components/LiveSubtitlePanel.razor
?? web/V2VInterpreter.Web/Services/GlossaryDrawerController.cs
?? web/V2VInterpreter.Web/Services/LiveSubtitleFeedController.cs
?? web/V2VInterpreter.Web/Services/SubtitleUtteranceItem.cs
?? web/V2VInterpreter.Web/Services/TranscriptDownloadHelper.cs
--- placeholders ---
Placeholders=0
--- js count ---
pcm16WorkletProcessor.js, tabAudioCapture.js
--- llama-server ---
0
```
> `RESUME_CONTEXT.md`, `TASK_BOARD.md`, `STATE.json` (phần assign) và `tasks/P5_T03.md` là thay đổi có sẵn của Gemini Neon **trước** khi DeepSeek bắt đầu; DeepSeek chỉ append `PROGRESS_LOG.md` và đổi `next_actor` trong `STATE.json`.

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `0.00 GB / 6.00 GB` (Delta: `0.00 GB` | Trần: `≤ 4.80 GB`) — task thuần Blazor UI, không nạp model AI, không spawn `llama-server`.
- **Web App process (đo thật khi phục vụ HTTP 200):** `WorkingSet = 69.3 MB` · `CPU time từ lúc khởi động = 0.33 s` · `0` tiến trình con sót lại.
- **Trang chủ render:** `9,292 B` HTML; `app.css` `15,462 B`; đúng **2 tệp JS vanilla** (`7,485 B` + `2,941 B`).
- **Latency:** build `0.98 s` (incremental) / test `130 ms`; `GET /downloads/transcript?format=invalid` trả `400` tức thời, không gọi Sidecar.

## 5. DoD Self-Checklist

- [x] `dotnet --version` = `8.0.428` (chạy tại `D:\BTL\web`, `global.json` giữ nguyên).
- [x] `dotnet build ... --configuration Release -warnaserror` → **0 Errors, 0 Warnings**, Exit `0`.
- [x] `dotnet test ... --configuration Release` → **134/134 PASS** (`109` cũ + `25` mới), Exit `0`.
- [x] Live HTTP smoke: `HOME=200`, `HasPlaceholderP5T03=False`, `HasExportLinks=True`, `BadFormatStatus=400`, `LeftoverWebProcesses=0`.
- [x] `LiveSubtitleFeedController`: ghép 4 stage theo `UtteranceId`, fallback `seq-{Sequence}`, trần `MaxItems` (clamp ≥ 1), giữ `SourceText`, `MedianTtfaMs` lẻ/chẵn/>20 mẫu, `Clear()` giữ `LatestTelemetry`, listener lỗi bị cô lập (25 test tương ứng).
- [x] `GlossaryDrawerController`: validate tiếng Việt, dedupe case-insensitive, xóa theo entry khi đang lọc, import `=>`/`=`, bỏ dòng trống/`#`, chỉ 1 `PUT`, `SidecarApiException` → `ErrorMessage` tiếng Việt.
- [x] Minimal API `GET /downloads/transcript` dùng `Results.File` (UTF-8 từ Sidecar), `400` format lạ, `502` khi Sidecar lỗi — **không thêm 1 dòng JS nào** (vẫn đúng 2 tệp vanilla).
- [x] `Home.razor` không còn placeholder `P5-T03`; `Phiên` đồng bộ `SessionControl.CurrentSessionState`; có `Giảm âm`, `Tốc độ TTS`, `TTFA p50`; mọi số format `CultureInfo.InvariantCulture`.
- [x] Zero placeholders (`TODO`/`FIXME`/`XXX`/`NotImplemented*`) trong 10 tệp sản phẩm/test đã chạm (`Placeholders=0`) & Strict Scope Lock verified.
- [x] Resource cleanup: 2 component `IAsyncDisposable` (hủy `StateChanged`), `Home` unsubscribe cả `SessionControl`/`SubtitleFeed`/stream, `0` tiến trình `V2VInterpreter.Web`/`llama-server` sót lại.
- [x] Không sửa `backend/**`, `web/V2VInterpreter.Contracts/**`, `tests/**`; không `git commit/tag/push`; không Node.js/npm/CDN.

## 6. Notes / Risks for Gemini Neon

1. **Hành vi `subtitle-feed` khi rỗng:** container `.subtitle-feed` chỉ render sau event phụ đề đầu tiên (trước đó hiển thị `.empty-hint`), nên HTML prerender không chứa chuỗi `subtitle-feed`; marker này xuất hiện ngay khi có dòng đầu tiên.
2. **`FinalizedCount` đếm động trên các item còn giữ:** khi trần `MaxItems` đẩy câu đã hoàn tất ra khỏi danh sách, bộ đếm giảm theo (đúng ngữ nghĩa “số câu đang hiển thị đã hoàn tất”, RAM không phình). Nếu Neon muốn bộ đếm tích luỹ cả phiên, cần thêm 1 counter riêng ở task sau.
3. **Ngưỡng “hoàn tất” (`IsComplete`)** = `IsTranslationFinal || (IsSourceFinal && TranslatedText` không rỗng`)` theo Work Order; badge chuyển xanh ngay khi có bản dịch của `FinalAsr` dù MT chưa final — chủ ý để UI phản hồi sớm.
4. **Nhập hàng loạt dùng chung cặp ngôn ngữ đang chọn** ở form thêm nhanh (mặc định `Auto → VI`); dòng `#` được bỏ qua và **không** tính vào “số dòng bỏ qua” (chỉ tính dòng không có dấu phân cách hợp lệ).
5. **`GET /downloads/transcript` phụ thuộc Sidecar** (`127.0.0.1:8001`); khi Sidecar tắt, endpoint trả `502` có `detail` tiếng Việt thay vì làm sập trang — đúng thiết kế, không cần thêm JS.
6. **Không đo VRAM/CPU GPU** trong task này vì không nạp model; phép đo `WorkingSet/CpuTime` của tiến trình web đã ghi ở mục 4 làm bằng chứng tài nguyên thật.
