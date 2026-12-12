# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `READY_TO_START` (Vừa khởi tạo Git Repo + Hệ thống Save Point)
- **Save Point gần nhất:** `savepoint/P0-T00-bootstrap`
- **Phase / Task hiện hành:** `P0` / `P0-T01` (Chưa phát hành Work Order)
- **Ai thực thi tiếp theo (`next_actor`):** `NEON` (Gemini Neon trên Google Antigravity)
- **Kiến trúc đã chốt:**
  - Personal Localhost Interpreter Companion (01 người dùng, độc lập cạnh Zoom/Teams/Meet/Mic).
  - Hybrid RTX 3050 6GB + Intel i7-13620H: **Peak VRAM ≤ 4.8 GB**, **Processing TTFA < 1.0s** (chạy gối đầu Overlapped Streaming), **VAD & TTS 100% CPU (0 MB VRAM)**.
  - Capture không vọng âm: Windows WASAPI Per-Process Loopback (`capture-system-or-process-audio`) + Browser Tab + Mic + `pycaw` Auto-Ducking.
- **Thông số đo gần nhất:** Chưa có (sẽ đo ở Phase 1).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - Gemini Neon khởi tạo đầy đủ `CONSTITUTION.md`, `ARCHITECTURE.md`, `TASK_BOARD.md`, `MEMORY.md` và xuất Work Order `D:\BTL\.ai-ops\tasks\P0_T01.md`, rồi đổi `STATE.json -> next_actor: "GLM"`.
