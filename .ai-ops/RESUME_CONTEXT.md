# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** **`COMPLETED` (`milestone/v1.2-subsecond-complete` — `31 / 31` tasks — `100.0%`)**
- **Save Point & Release Tag cuối cùng:** `savepoint/P8-T02` + **`milestone/v1.2-subsecond-complete`** (GitHub synced: `true`)
- **Khởi động & Tắt 1-Click:**
  - Bật: Nhấp đúp [start_interpreter.bat](file:///D:/BTL/start_interpreter.bat) *(tự phát hiện Sạc AC vs Pin để tối ưu P-core & ASR; tự dọn cổng cũ nếu lỡ đóng cửa sổ `X`!)*.
  - Tắt: Nhấn `Ctrl + C` hoặc nhấp đúp [stop_interpreter.bat](file:///D:/BTL/stop_interpreter.bat).
  - Tài liệu: [USER_GUIDE.md](file:///D:/BTL/USER_GUIDE.md) & [README.md](file:///D:/BTL/README.md).
- **Chỉ số thật `v1.2-subsecond-complete` ĐO NGAY TRÊN PIN `30 W` (`57%` pin, 71.4 s nói liên tục gồm Fast English `1.25x`):**
  - Đọc trọn câu (Iron Law): **`34 / 34` (`100%`, `0` cắt ngang giữa câu!)**
  - Processing TTFA: **`574.03 ms` p50 / `643.81 ms` p95** | **Độ trễ tai nghe cảm nhận: `593.41 ms` (`0.59 s`!) p50 / `1316.91 ms` p95** (`609.25 ms` trên Fast English `1.25x`)
  - Peak VRAM trên pin: **`1938.05 MB`** (tiết kiệm `802 MB` so với AC) | `0` prompt leak | `0` ảo giác `"Silence"` | `0` zombie
  - Kiểm thử tự động: **`155 / 155` xUnit (.NET 8.0, 0 warn/err)** + **`146 / 146` Python pytest** + **`ruff` 0 lỗi**
