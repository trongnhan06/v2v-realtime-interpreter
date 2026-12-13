# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (**Phase 2 DONE** `milestone/phase-2` @ `5449a55`; đang mở **Phase 3 `P3-T01` `Standard`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P2-T04` / **`milestone/phase-2`** (`5449a55`, GitHub synced: `true`)
- **Phase / Task hiện hành:** **`P3`** / **`P3-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Standard`**) — Tiến độ: **`12 / 26` (`46.2%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Các Phase Đã Hoàn Tất:**
  - Phase 0 (`milestone/phase-0`): Môi trường, Python `.venv`, C# .NET 8.0 Contracts.
  - Phase 1 (`milestone/phase-1`, `ADR-004`): Khóa bộ 4 engine (`Peak VRAM 2.74 GB <= 4.80 GB`, Ultra-Fast TTFA `544 / 943 ms`).
  - Phase 2 (`milestone/phase-2`): Tầng âm thanh Windows sạch (`ring_buffer`, `discovery`, `capture` 0% echo loop, `playback` WSOLA `1.0x→1.25x`, `ducking` COM-safe crash-safe restore — 78 tests PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** tại ranh giới Phase 2 → Phase 3, Complexity **`Standard`**) thực thi [P3_T01.md](file:///D:/BTL/.ai-ops/tasks/P3_T01.md): `backend/app/pipeline/vad.py` (`SileroStreamingVadScorer` stateful CPU ONNX + `DualModeVadEndpointing` `ULTRA_FAST`/`BALANCED`) + `tests/test_pipeline_vad.py`.
