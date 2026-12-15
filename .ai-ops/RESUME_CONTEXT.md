# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `COMPLETED` — **HOÀN TẤT 100% (`36 / 36` tasks across 13 Phases) — Đã phát hành `milestone/v1.6-studio-flow` (`ADR-011`)!**
- **Save Point gần nhất:** `savepoint/P12-T02` / **`milestone/v1.6-studio-flow`** (GitHub synced: `true`)
- **Phase / Task vừa hoàn tất:** `P12` / **`P12-T02`** (`DONE`, Attempt 1) — Tiến độ: **`36 / 36` (`100.0%`)**
- **Tóm tắt thành quả `v1.6-studio-flow` (`ADR-011`):**
  1. **Triệt tiêu thừa từ nối, chống lặp câu cũ & nén từ vựng nói ngắn gọn (`P12-T01`):** bỏ `"và "` spam khi nối mệnh đề, rút ngắn từ nối còn 1–3 âm tiết, chặn replay ngữ cảnh trên mảnh ngắn (`"Vẫn là bí ẩn."`), chặn câu gián tiếp `"how ..."` bị biến thành `?`, nén từ vựng phát âm VI/EN/ZH ngắn gọn hơn `28–49%` mà giữ nguyên 100% nghĩa.
  2. **13 giọng đọc Studio CPU `0.00 MB` VRAM (`P12-T01` + `P12-T02`):** `7` giọng tiếng Việt (Piper siêu nhanh + 6 giọng VieNeu 24 kHz Studio: *Minh Quân, Xuân Tiên, Ái Hân, Adam, Trúc Ly, Hữu Quân*), `3` giọng tiếng Anh (Piper + Kokoro *Heart*, *Michael*), `3` giọng tiếng Trung (Piper + Kokoro *Xiaobei*, *Yunxi*) — đổi nóng ngay giữa phiên họp qua dropdown **`Giọng đọc bản dịch`** (`PATCH /api/session/config`).
  3. **Phụ đề Văn bản liền mạch kiểu gõ bàn phím (`P12-T02`):** mặc định hiển thị **`Văn bản liền mạch`** chạy theo từng đoạn văn với con trỏ nhấp nháy `▍`, tự xuống đoạn thông minh (`≥ 6 s` / đổi chiều ngôn ngữ / `≥ 420` ký tự hết câu), bật/tắt **`Hiện bản gốc`**, tự cuộn êm + nút **`↓ Về cuối văn bản`**, kèm toggle 1 chạm sang **`Dạng thẻ chi tiết`**.
  4. **Kiểm chứng độc lập 100% PASS (Charger-Free):** `dotnet build -warnaserror` `0W/0E`, **`169/169` C# xUnit**, **`439/439` + `67/67` Python pytest**, **`12/12` STRICT battery gates** (`474.24/990.24 ms` TTFA, `534.46/1408.74 ms` perceived, `1918.05 MB` VRAM), và live **`start_interpreter.bat -SmokeTest` PASS (`0` zombies)**.
- **Cách khởi chạy sử dụng ngay:**
  - Nhấp đúp [start_interpreter.bat](file:///D:/BTL/start_interpreter.bat) (mở `http://localhost:5000`); khi xong bấm [stop_interpreter.bat](file:///D:/BTL/stop_interpreter.bat).
