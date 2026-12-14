# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `COMPLETED` — **ALL 11 PHASES / `33 / 33` MICRO-TASKS (`100.0%`) DONE!**
- **Release mới nhất:** **`milestone/v1.4-elastic-edge`** (`savepoint/P10-T01`, đồng bộ GitHub `origin/main` + tags)
- **Tóm tắt toàn bộ năng lực bản phát hành `v1.4-elastic-edge`:**
  1. **Kiến trúc 2 tầng Localhost (`ADR-002`, `ADR-004`):** C# `.NET 8.0` Blazor Interactive Server (`http://localhost:5000`, 0 Node.js/npm/CDN) + Python 3.12 AI Engine Sidecar (`127.0.0.1:8001`) + `llama-server.exe` cô lập (`127.0.0.1:8081`, Win32 Job Object 0 zombie).
  2. **Đa hướng & Chất lượng hội nghị (`v1.0–v1.2`):** 6 chiều `VI ↔ EN ↔ ZH`, đọc trọn 100% câu (Iron Law `0` continuation drop), WSOLA `1.0x→1.55x` giữ cao độ, lá chắn tên riêng 3 lớp (tên Thái/nước ngoài chuẩn xác), 0 prompt leak, 0 ảo giác `"Silence"`, hot-swap loa mặc định Windows `73–85 ms`, Auto-Ducking `pycaw` tự khôi phục âm lượng.
  3. **Ngữ nghĩa câu hỏi & Ngắt nghỉ chuẩn cabin (`v1.3`, `ADR-008`):** `SemanticFragmentCoalescer` (Dynamic EVS tối đa `750 ms` chỉ cho mảnh cắt dang dở), bảo vệ thanh điệu $F_0$ tiếng Việt/Trung (0 câu hỏi giả), **6/6 câu hỏi thật** đúng nghi vấn, và nhịp ngắt nghỉ ToBI **`120 / 260 / 320 ms`** (sàn `80 / 180 / 220 ms`, fade-out `12 ms`).
  4. **Đàn hồi phần cứng & Không phụ thuộc sạc (`v1.4`, `ADR-009`):** `PowerProfileWatcher` tự hoán đổi nóng ASR khi rút sạc giữa cuộc họp (`≤ 2 s`, chống nhấp nháy `5 s`), `llama.cpp` Flash Attention + Q8_0 KV Cache + Intel P-Core (`6` nhân), tầng **`gpu_battery`** đạt **`12/12` gate nghiêm ngặt (`p50 534 ms / p95 1417 ms`, VRAM `1916 MB`)**, và tầng **`cpu_edge` chạy độc lập `0.00 MB` VRAM** trên laptop không GPU rời (`V2V_DEVICE_PREFERENCE=cpu`).
- **Khởi chạy 1-Click:** Nhấp đúp `D:\BTL\start_interpreter.bat` (dừng sạch bằng `D:\BTL\stop_interpreter.bat`).
