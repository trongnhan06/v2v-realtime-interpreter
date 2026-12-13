# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (**Phase 3 DONE** `milestone/phase-3` @ `7fadeeb`; đang mở **Phase 4 `P4-T01` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P3-T05` / **`milestone/phase-3`** (`7fadeeb`, GitHub synced: `true`)
- **Phase / Task hiện hành:** **`P4`** / **`P4-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`**) — Tiến độ: **`17 / 26` (`65.4%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Các Phase Đã Hoàn Tất (4 / 7 Phases):**
  - Phase 0 (`milestone/phase-0`): Môi trường, `.venv`, C# .NET 8.0 Contracts.
  - Phase 1 (`milestone/phase-1`, `ADR-004`): Khóa 4 engine (`Peak VRAM 2.74 GB <= 4.80 GB`, Ultra-Fast TTFA `544 / 943 ms`).
  - Phase 2 (`milestone/phase-2`): Tầng âm thanh Windows sạch (`ring_buffer`, `discovery`, `capture`, `playback`, `ducking`).
  - Phase 3 (`milestone/phase-3`): Đủ 5 module AI (`vad`, `asr`, `mt_server`/`mt_client`, `context`, `tts` 0 MB VRAM + `sherpa-onnx==1.13.4`).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** tại ranh giới Phase 3 → Phase 4, Complexity **`Deep-Focus`**) thực thi [P4_T01.md](file:///D:/BTL/.ai-ops/tasks/P4_T01.md): `backend/app/orchestrator/pipeline_orchestrator.py` + `tests/test_pipeline_orchestrator.py`.
