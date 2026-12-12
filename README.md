# Realtime Voice-to-Voice Personal Meeting Interpreter (VI ↔ EN ↔ ZH)

Ứng dụng Web Localhost phiên dịch hội nghị quốc tế theo thời gian thực (**Processing Latency < 1 giây**), chạy độc lập cạnh Zoom / Microsoft Teams / Google Meet / Họp trực tiếp, tối ưu cho **NVIDIA RTX 3050 6GB VRAM + Intel Core i7-13620H CPU** với 100% mô hình Open-Source Plug-and-Play.

## Kiến trúc AI Tự động (Gemini Neon ↔ GLM-5.4)
- **Bộ não / Giám sát:** Gemini Neon (Google Antigravity) — quản trị kiến trúc, giao Micro-Task, phát hiện lệch Plan, tạo Save Point và đồng bộ GitHub.
- **Kỹ sư Thực thi:** GLM-5.4 (ZCode) — triển khai mã nguồn, chạy kiểm thử/benchmark thật, ghi nhật ký tiến độ liên tục.
- **Control Plane:** Toàn bộ trạng thái điều phối nằm trong `.ai-ops/`:
  - `.ai-ops/STATE.json` — Máy trạng thái trung tâm (`next` / `PAUSE` / `RESUME`)
  - `.ai-ops/RESUME_CONTEXT.md` — Hồ sơ khôi phục nhanh < 60 dòng
  - `.ai-ops/PROGRESS_LOG.md` — Nhật ký tiến độ sống & cảnh báo lệch Plan
  - `.ai-ops/prompts/PROMPT_GEMINI_NEON.md` — Master Prompt cho Gemini Neon (Google Antigravity)
  - `.ai-ops/prompts/PROMPT_GLM_5_4.md` — Master Prompt cho GLM-5.4 (ZCode)

## Kết nối & Đẩy Kho Lưu trữ lên GitHub (Chỉ làm 1 lần duy nhất)
1. Truy cập https://github.com/new và tạo một repository trống (ví dụ: `v2v-realtime-interpreter`, chọn **Private** hoặc **Public**, **KHÔNG** tích tạo README/.gitignore).
2. Chạy 2 lệnh sau trong PowerShell tại `D:\BTL` (thay `<USERNAME>` bằng tên GitHub của bạn):
   ```powershell
   & "C:\Program Files\Git\cmd\git.exe" remote add origin https://github.com/<USERNAME>/v2v-realtime-interpreter.git
   & "C:\Program Files\Git\cmd\git.exe" push -u origin main --tags
   ```
3. Từ đó về sau, mỗi khi Gemini Neon hoàn thành 1 Save Point (`scripts/savepoint.ps1`), dự án và tất cả các thẻ `savepoint/P{x}-T{yy}` sẽ tự động đồng bộ lên GitHub!

## Lệnh Save Point Thủ công (Nếu cần)
```powershell
# Kiểm tra trạng thái Save Point hiện tại
powershell -ExecutionPolicy Bypass -File D:\BTL\scripts\savepoint.ps1 -Action Status

# Tạm dừng an toàn và lưu Save Point
powershell -ExecutionPolicy Bypass -File D:\BTL\scripts\savepoint.ps1 -Action Pause -Message "Tam dung giua chung"

# Quay ngược về một Save Point cũ
powershell -ExecutionPolicy Bypass -File D:\BTL\scripts\savepoint.ps1 -Action Rollback -Tag "savepoint/P0-T00-bootstrap"
```
