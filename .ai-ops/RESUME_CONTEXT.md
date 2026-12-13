# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`milestone/v1.0-production` DONE @ `975a089`; đang thực thi **Phase 7 — `v1.1` True-Realtime Hardening** theo `ADR-005`, giao **`P7-T01` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P6-T03` + `milestone/v1.0-production` (`975a089`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P7` / **`P7-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`** — task `1 / 3` của Phase 7 `v1.1`) — Tiến độ: **`26 / 29` (`89.7%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Kế hoạch Phase 7 (`ADR-005` — 4 lỗi thực tế người dùng báo):**
  - `P7-T01` (`ASSIGNED`, `Deep-Focus`): Kéo độ trễ thực tế nói liên tục từ `~10 s` (`4942 ms`) xuống **`≤ 1.5–2.0 s`** (Priority-Preemptive ASR Inbox, Micro-Phrase/Breath-Pause VAD, Latency-Bounded TTS `3.5 s` + WSOLA `1.35x`, benchmark nói liên tục ~25 s trên RTX 3050).
  - `P7-T02` (`TODO`, `Deep-Focus`): Dynamic Windows Default Audio Hot-Swap (`< 150 ms` giữ FIFO) + 3-Layer Cross-Lingual Proper-Noun Shield (tên riêng tiếng Thái/nước ngoài).
  - `P7-T03` (`TODO`, `Standard`): Newest-First Live Subtitles (mới nhất ghim trên cùng), tùy chọn loa mặc định Windows trên UI, ô nhập nhanh tên riêng, Smart Launcher tự dọn cổng + `stop_interpreter.bat` → **`milestone/v1.1-realtime`**.
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`**, Complexity **`Deep-Focus`**) thực thi [P7_T01.md](file:///D:/BTL/.ai-ops/tasks/P7_T01.md).
