# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** **`COMPLETED` (`milestone/v1.1-realtime` — `29 / 29` tasks — `100.0%`)**
- **Save Point & Release Tag cuối cùng:** `savepoint/P7-T03` + **`milestone/v1.1-realtime`** (GitHub synced: `true`)
- **Khởi động & Tắt 1-Click:**
  - Bật: Nhấp đúp [start_interpreter.bat](file:///D:/BTL/start_interpreter.bat) *(tự dọn cổng cũ nếu lỡ đóng cửa sổ `X`!)*.
  - Tắt: Nhấn `Ctrl + C` hoặc nhấp đúp [stop_interpreter.bat](file:///D:/BTL/stop_interpreter.bat).
  - Tài liệu: [USER_GUIDE.md](file:///D:/BTL/USER_GUIDE.md) & [README.md](file:///D:/BTL/README.md).
- **Chỉ số thật `v1.1-realtime` trên RTX 3050 6GB + i7-13620H:**
  - Nói liên tục 54 s không nghỉ: Processing TTFA **`554.8 / 696.2 ms`**, **Tổng độ trễ tai nghe cảm nhận `589.1 ms` p50 / `1401.4 ms` p95** (giảm từ `~10 s` xuống `< 1.6 s` max!).
  - Tự động chuyển loa mặc định Windows: **`72.75–85.27 ms`** giữ nguyên FIFO.
  - Bảo toàn tên riêng xuyên ngôn ngữ (Thái/Việt/EN/ZH): **`4 / 4` nguyên vẹn** + ô ghim nhanh tên riêng.
  - Kiểm thử tự động: **`155 / 155` xUnit (.NET 8.0, 0 warn/err)** + **`130 / 130` Phase-7/launcher pytest** + **`ruff` 0 lỗi**.
