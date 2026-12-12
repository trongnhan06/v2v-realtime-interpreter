# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (**Phase 0 HOÀN TẤT** — `P0-T03` APPROVED; chuẩn bị lưu `milestone/phase-0` và sang Phase 1)
- **Save Point gần nhất:** `savepoint/P0-T03` (`milestone/phase-0`)
- **Phase / Task hiện hành:** `P0` / `P0-T03` (`DONE`) → chuyển sang **`P1` / `P1-T01`** (Effort khuyến nghị: **`Low`**)
- **Chế độ điều phối:** `GUI_RELAY` (1 từ khóa `next` giữa Antigravity & ZCode; nhắc mở tab ZCode mới mỗi 2 tasks / hết Phase)
- **Kiến trúc đã chốt (`ADR-002`):**
  - **Web App (`web/`):** C# .NET 8.0 Blazor Interactive Server (`http://localhost:5000`, `web/global.json` pin `8.0.428`, `V2VInterpreter.Contracts` + 67 xUnit tests PASS, `dotnet build` 0 err/warn).
  - **Python AI Engine Sidecar (`backend/`):** Python `3.12.10` `.venv` (`127.0.0.1:8001`), `backend/app/core/` hoàn chỉnh (175 pytest PASS, `ruff` 0 err), `llama-server.exe b13171` CUDA tại `:8081`.
  - **Ngân sách cứng:** Peak VRAM ≤ 4.80 GB (RTX 3050 6GB), Processing TTFA p50 < 850ms / p95 < 1000ms, VAD & TTS 100% CPU (0 MB VRAM).
- **Tiến độ:** `3 / 26` tasks (`11.5%`) — Phase 0 (3/3 DONE); Phase 1 bắt đầu.
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - GLM-5.4 thực thi `P1-T01` (tạo bộ Golden Audio 16kHz VI/EN/ZH + silence/noise stress clips và Evaluation Harness đo WER/CER/Latency/Peak VRAM).
