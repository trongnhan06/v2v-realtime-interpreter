# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (**`milestone/v1.5-cabin-interpreter` DONE & synced GitHub @ `49c21f9` (`34/36`)**; đang giao **Phase 12 — `P12-T01`** `ADR-011: Compact Spoken Diction, Anti-Replay Continuation & Multi-Voice Studio CPU TTS`, sau đó `P12-T02` C# Blazor Continuous Typewriter Transcript + Voice Selector → `milestone/v1.6-studio-flow`)
- **Save Point gần nhất:** `savepoint/P11-T01` + `milestone/v1.5-cabin-interpreter` (`49c21f9`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P12` / **`P12-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`** — task `35 / 36`) — Tiến độ: **`34 / 36` (`94.4%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Mục tiêu `P12-T01` (`ADR-011` — Python Sidecar):**
  1. **Triệt tiêu thừa từ nối & chống lặp lại câu cũ:** Bỏ hẳn spam `"và "` trên `salami_additive`; rút gọn cầu nối còn 1–3 âm tiết; KHÔNG truyền `context_turns` trên continuation ngắn (`<= 5` từ) + thêm `strip_context_replay()`; sửa lỗi câu gián tiếp (`"However, exactly how salt performs"`) và vị ngữ nối tiếp (`"is still a mystery"`) bị biến thành `?`.
  2. **Nén từ vựng phát âm ngắn — giữ nguyên 100% nghĩa (`condense_spoken_translation()` + `STATIC_SYSTEM_PROMPT`):** Thay cụm hành chính dài (*"một cách tức thời" → "ngay"*, *"tiến hành xem xét" → "xem xét"*, *"liên quan đến việc " → "về "*, *"vẫn còn là một " → "vẫn là "*, *"in order to" → "to"*, *"进行审查" → "审查"*) giảm `≥ 15%` độ dài phát âm mà giữ nguyên 100% nghĩa gốc.
  3. **13 giọng đọc Studio nội bộ `0 MB` VRAM có sẵn trên đĩa (`GET /api/tts/voices` + `ttsVoiceId` hot-switch):** 7 giọng VI (Piper siêu nhanh + **6 giọng VieNeu 24 kHz Studio**: *Minh Quân, Xuân Tiên, Ái Hân, Adam, Trúc Ly, Hữu Quân*), 3 giọng EN (Piper + **Kokoro Heart/Michael**), 3 giọng ZH (Piper + **Kokoro Xiaobei/Yunxi**) — đổi nóng giữa cuộc họp qua `PATCH /api/session/config`!
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`**, Complexity **`Deep-Focus`**) thực thi [P12_T01.md](file:///D:/BTL/.ai-ops/tasks/P12_T01.md) (Charger-Free, không đòi sạc!).
