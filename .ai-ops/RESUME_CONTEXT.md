# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P3-T03` DONE & synced `savepoint/P3-T03` @ `7a48695`; đang giao **`P3-T04` `Standard`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P3-T03` (`7a48695`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P3` / **`P3-T04`** (`ASSIGNED`, Attempt 1, Complexity: **`Standard`**) — Tiến độ: **`15 / 26` (`57.7%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 3 (`3 / 5` DONE):**
  - `P3-T01` (`DONE`): `vad.py` — stateful CPU Silero VAD v5 (`0.0` diff, `0.085 ms`/frame, 26/26 PASS).
  - `P3-T02` (`DONE`): `asr.py` — GPU `faster-whisper large-v3-turbo int8` + 4-layer `HallucinationShield` (18/18 PASS).
  - `P3-T03` (`DONE`): `mt_server.py` (Win32 Job Object `0.3 ms` kill) + `mt_client.py` (SSE `24.15 ms` warm TTFT, `cache_n=41`, 25/25 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (Complexity **`Standard`**) thực thi [P3_T04.md](file:///D:/BTL/.ai-ops/tasks/P3_T04.md): `backend/app/pipeline/context.py` (`SlidingContextManager` + `MtGlossaryFormatter` + `StreamingClauseChunker`) + `tests/test_pipeline_context.py`.
