# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P4-T01` DONE & synced `savepoint/P4-T01` @ `33455d4`; đang giao **`P4-T02` `Standard`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P4-T01` (`33455d4`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P4` / **`P4-T02`** (`ASSIGNED`, Attempt 1, Complexity: **`Standard`**) — Tiến độ: **`18 / 26` (`69.2%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 4 (`1 / 3` DONE):**
  - `P4-T01` (`DONE`): `backend/app/orchestrator/pipeline_orchestrator.py` — 4-task overlapped MT ∥ TTS orchestrator, bounded backpressure, barge-in, crash-safe teardown (22/22 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (Complexity **`Standard`**) thực thi [P4_T02.md](file:///D:/BTL/.ai-ops/tasks/P4_T02.md): `backend/app/api/{__init__,exporter,runtime,routes}.py` (11 REST endpoints `camelCase` + `.txt`/`.md`/`.srt` export) + `tests/test_sidecar_rest.py`.
