# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P3-T05` APPROVED — chuẩn bị Save Point `savepoint/P3-T05` + `milestone/phase-3` & mở Phase 4 `P4-T01`)
- **Save Point gần nhất:** `savepoint/P3-T05` (`milestone/phase-3`)
- **Phase / Task hiện hành:** `P3` DONE (`5/5`, `17/26` — `65.4%`) → mở **Phase 4 (`P4-T01`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Các Tầng Đã Hoàn Tất:** Phase 0 (`milestone/phase-0`), Phase 1 (`milestone/phase-1`, `ADR-004`), Phase 2 (`milestone/phase-2`: Audio layer), Phase 3 (`milestone/phase-3`: VAD + ASR + MT Server/Client + Context/Chunker + CPU TTS Router).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** tại ranh giới Phase 3 → Phase 4, Complexity **`Deep-Focus`**) thực thi **`P4-T01`**: 3-Stage Overlapped Async Pipeline Orchestrator with Backpressure & Cancellation (`backend/app/orchestrator/pipeline_orchestrator.py`).
