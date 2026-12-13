# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P4-T02` DONE & synced `savepoint/P4-T02` @ `527f7ad`; đang giao task cuối Phase 4 **`P4-T03` `Standard`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P4-T02` (`527f7ad`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P4` / **`P4-T03`** (`ASSIGNED`, Attempt 1, Complexity: **`Standard`** — task `3 / 3` của Phase 4) — Tiến độ: **`19 / 26` (`73.1%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 4 (`2 / 3` DONE):**
  - `P4-T01` (`DONE`): `pipeline_orchestrator.py` — 4-task overlapped MT ∥ TTS orchestrator (22/22 PASS).
  - `P4-T02` (`DONE`): `backend/app/api/{exporter,runtime,routes}.py` — đủ 11 REST endpoints chuẩn `camelCase` + xuất `.txt`/`.md`/`.srt` UTF-8 (22/22 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** sau 2 tasks `P4-T01`/`P4-T02`, Complexity **`Standard`**) thực thi [P4_T03.md](file:///D:/BTL/.ai-ops/tasks/P4_T03.md): `backend/app/api/websockets.py` (`/ws/events`, `/ws/audio-in`) + `backend/app/main.py` (CORS `localhost:5000` + lifespan cleanup) → sau khi duyệt sẽ đóng mốc **`milestone/phase-4`** và mở **Phase 5 — C# .NET 8.0 Blazor Interactive Server (`P5-T01`)**!
