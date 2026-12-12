# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P0-T02` APPROVED + Dynamic Re-Plan `ADR-002` hoàn tất)
- **Save Point gần nhất:** `savepoint/P0-T02` (đang chuẩn bị lưu)
- **Phase / Task hiện hành:** `P0` / `P0-T02` (`DONE`) → kế tiếp `P0-T03` (Effort: **`High`**)
- **Chế độ điều phối:** `GUI_RELAY` (1 từ khóa `next` giữa Antigravity & ZCode; nhắc mở tab ZCode mới mỗi 2 tasks)
- **Kiến trúc đã chốt (`ADR-002`):**
  - **Web App (`web/`):** C# .NET 8.0 `ASP.NET Core 8.0 Blazor Interactive Server` (`http://localhost:5000`, pin SDK `8.0.428` qua `web/global.json`, SignalR realtime + 1 JS Interop `AudioWorklet`). Không dùng Node.js/React/Vite/TS.
  - **Python AI Engine Sidecar (`backend/`):** Python `3.12.10` `.venv` (`127.0.0.1:8001`), giữ 100% `P0-T01`/`P0-T02` (`faster-whisper`/`ctranslate2` CUDA, `onnxruntime` CPU-only, `capture-system-or-process-audio 1.4.1`, `pycaw`, `sounddevice`, `llama-server.exe b13171` CUDA tại `:8081`).
  - **Ngân sách cứng:** Peak VRAM ≤ 4.80 GB (RTX 3050 6GB), Processing TTFA p50 < 850ms / p95 < 1000ms, VAD & TTS 100% CPU (0 MB VRAM).
- **Tiến độ:** `2 / 26` tasks (`7.7%`) — Đạt mốc 2 tasks, nhắc mở tab chat ZCode mới trước `P0-T03`!
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - GLM-5.4 (tab ZCode mới, Effort **`High`**) thực thi `P0-T03`: Core Config, Frozen Python & C# .NET 8.0 Shared DTO Contracts (`camelCase`), Telemetry Utility & `.gitignore` (.NET entries).
