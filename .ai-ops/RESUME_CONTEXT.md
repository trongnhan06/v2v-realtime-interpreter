# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P3-T02` DONE & synced `savepoint/P3-T02` @ `b18d784`; đang giao **`P3-T03` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P3-T02` (`b18d784`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P3` / **`P3-T03`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`**) — Tiến độ: **`14 / 26` (`53.8%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 3 (`2 / 5` DONE):**
  - `P3-T01` (`DONE`): `vad.py` — stateful CPU Silero VAD v5 (`0.0` diff, `0.085 ms`/frame, `0 MB` VRAM, 5/5 stress gated, 26/26 PASS).
  - `P3-T02` (`DONE`): `asr.py` — GPU `faster-whisper large-v3-turbo int8` (`1.31 GB` delta, `367–389 ms`), 4-layer `HallucinationShield` chặn sạch silence & HVAC phantom, `LocalAgreementTracker`, live glossary (18/18 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** sau 2 tasks `P3-T01`/`P3-T02`, Complexity **`Deep-Focus`**) thực thi [P3_T03.md](file:///D:/BTL/.ai-ops/tasks/P3_T03.md): `backend/app/pipeline/mt_server.py` (Windows Job Object + `LlamaServerManager`) & `mt_client.py` (`LlamaMtClient` async SSE) + `tests/test_pipeline_mt.py`.
