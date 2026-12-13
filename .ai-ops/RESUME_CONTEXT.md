# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`milestone/v1.1-realtime` DONE @ `6b5c152`; đang thực thi **Phase 8 — `v1.2` Sub-Second Complete-Sentence Adaptive Realtime** theo `ADR-006`, giao **`P8-T01` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P7-T03` + `milestone/v1.1-realtime` (`6b5c152`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P8` / **`P8-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`** — task `1 / 2` của Phase 8 `v1.2`) — Tiến độ: **`29 / 31` (`93.5%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Kế hoạch Phase 8 (`ADR-006` — 3 lỗi thực tế `v1.1` + mục tiêu `< 1 s` đọc trọn câu):**
  - `P8-T01` (`ASSIGNED`, `Deep-Focus`): Native Multi-Turn HY-MT Context (xóa sạch `"Chỉ cần dịch những câu sau thôi:"`), Non-Speech & `"Silence"` Layer-4 Shield, và Rolling Tail-Words ASR Context cho tiếng Anh nói nhanh/nuốt chữ.
  - `P8-T02` (`TODO`, `Deep-Focus`): **Cam kết đọc trọn 100% câu (`0` cắt ngang giữa câu!)** + **TTS Dead-Air Silence Trimming** + **True Linear WSOLA (`1.0x → 1.55x`) theo tốc độ nói (WPM) & queue depth** + kiểm chứng tốc độ `< 1.0 s` p50 trên giọng tiếng Anh nói nhanh liên tục → **`milestone/v1.2-subsecond-complete`**!
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`**, Complexity **`Deep-Focus`**) thực thi [P8_T01.md](file:///D:/BTL/.ai-ops/tasks/P8_T01.md).
