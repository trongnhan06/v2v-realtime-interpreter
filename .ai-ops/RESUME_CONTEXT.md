# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P7-T01` DONE & synced `savepoint/P7-T01` @ `1aa57fe`; đang giao **`P7-T02` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P7-T01` (`1aa57fe`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P7` / **`P7-T02`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`** — task `2 / 3` của Phase 7 `v1.1`) — Tiến độ: **`27 / 29` (`93.1%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 7 (`1 / 3` DONE):**
  - `P7-T01` (`DONE`): Xử lý triệt để độ trễ thực tế nói liên tục từ `~10 s` (`4942 ms`) xuống **`Processing TTFA 554.8/696.2 ms`** & **`Perceived Audio Lag 589.1 ms` p50 / `1401.4 ms` p95** (`max 1580 ms`) trên luồng 54 s thật, `137/137` pytest PASS.
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (Complexity **`Deep-Focus`**) thực thi [P7_T02.md](file:///D:/BTL/.ai-ops/tasks/P7_T02.md): Dynamic Windows Default Audio Hot-Swap (`< 150 ms` giữ nguyên FIFO) + 3-Layer Cross-Lingual Proper-Noun Shield (kiểm chứng thật tên người Thái `Somchai/Nattapong/Pichaya` trên `HY-MT1.5-1.8B`) + đồng bộ `test_pipeline_tts.py` (`1.35x`).
