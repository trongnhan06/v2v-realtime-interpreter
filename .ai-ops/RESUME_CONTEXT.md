# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `COMPLETED` — **HOÀN TẤT 100% (`40 / 40` tasks across 14 Phases) — Đã phát hành `milestone/v1.7-turbo-diarization-world` (`ADR-012`) trên nhánh `feat/teacher-feedback`!**
- **Save Point gần nhất:** `savepoint/P13-T04` / **`milestone/v1.7-turbo-diarization-world`** (GitHub synced: `true`)
- **Thành quả trọn gói `v1.7-turbo-diarization-world` (`ADR-012`):**
  1. **Tăng tốc độ dịch thực chiến (`P13-T01`):** Độ trễ xử lý p50 `474 → 422–444 ms` / p95 `990 → 871 ms`, độ trễ cảm nhận p95 **`1409 → 1059 ms` (`-350 ms`!)**, nạp song song + làm nóng KV cache, greedy `ULTRA_FAST`, 6 P-cores CPU TTS; giữ nguyên `Ổn định 2–3s` (`STABLE_2_3S`) & `Peak VRAM 2028.5 MB <= 4800 MB`.
  2. **Ngắt câu chính xác cao (`P13-T02`):** VAD cắt tại điểm trũng giữa từ + gối biên `96 ms`, nối & khử lặp mép từ, tách đa câu bảo vệ chữ viết tắt, khóa $F_0$ cho ngôn ngữ thanh điệu (`vi/zh/ja`), khiên chống ảo giác 10 ngôn ngữ.
  3. **Tách giọng nhiều người nói 100% CPU (`0.00 MB` VRAM, `P13-T03` + `P13-T04`):** `pyannote-3.0` (`43 ms`) + `3D-Speaker` (`100%` phân biệt 2 giọng) + lọc tách giọng nói đè STFT Wiener (`focusDominant`), thẻ màu `Người nói 1 / 2 / ...`, tự tách đoạn khi đổi người, cảnh báo `Nói song song`, bấm 1 chạm ưu tiên giọng + xuất `.MD`/`.TXT`/`.SRT` kèm tên người nói.
  4. **10 ngôn ngữ thế giới (`90` cặp dịch, `26` giọng đọc CPU nạp lười `0 MB` VRAM):** Việt, Anh, Trung, Nhật, Hàn, Pháp, Đức, Tây Ban Nha, Ý, Nga.
- **Kiểm chứng cuối cùng 100% PASS:** `dotnet build -warnaserror` `0W/0E`, **`213/213` C# xUnit**, **`1109` Python pytest**, **`12/12` STRICT battery gates**, live **`start_interpreter.bat -SmokeTest` PASS (`0` zombies)**.
- **Cách mở dùng ngay:** Nhấp đúp [start_interpreter.bat](file:///d:/BTL/start_interpreter.bat) (`http://localhost:5000`); dừng bằng [stop_interpreter.bat](file:///d:/BTL/stop_interpreter.bat).
