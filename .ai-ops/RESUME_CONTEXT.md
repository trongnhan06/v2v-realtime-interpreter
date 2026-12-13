# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P3-T01` DONE & synced `savepoint/P3-T01` @ `e53681b`; đang giao **`P3-T02` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P3-T01` (`e53681b`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P3` / **`P3-T02`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`**) — Tiến độ: **`13 / 26` (`50.0%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 3 (`1 / 5` DONE):**
  - `P3-T01` (`DONE`): `backend/app/pipeline/vad.py` — stateful CPU Silero VAD v5 (`max_abs_diff = 0.0`, `0.085 ms`/frame, `0 MB` VRAM, 5/5 stress gated, 26/26 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (Complexity **`Deep-Focus`**) thực thi [P3_T02.md](file:///D:/BTL/.ai-ops/tasks/P3_T02.md): `backend/app/pipeline/asr.py` (GPU `faster-whisper large-v3-turbo int8` + 4-Layer `HallucinationShield` + `LocalAgreementTracker` + `GlossaryBiasFormatter`) + `tests/test_pipeline_asr.py`.
