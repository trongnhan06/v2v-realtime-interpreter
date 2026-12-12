# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P0-T01` APPROVED — chuẩn bị Save Point & chuyển sang `P0-T02`)
- **Save Point gần nhất:** `savepoint/P0-T01`
- **Phase / Task hiện hành:** `P0` / `P0-T01` (`DONE`) → kế tiếp `P0-T02`
- **Chế độ điều phối (`automation_mode`):** `GUI_RELAY` (1 từ khóa `next` giữa Antigravity & ZCode)
- **Phần cứng & môi trường đã xác thực (`benchmarks/env_audit.json`):**
  - Windows 11 Build `26200` (WASAPI Per-Process Loopback SUPPORTED), i7-13620H (16 cores), `15.71 GB` RAM, `663.08 GB` trống trên `D:\`.
  - RTX 3050 6GB Laptop GPU (`6144 MiB`), Driver `610.78`, CUDA `13.3`.
  - Node `v26.15.0`, Git `2.56.1`, `winget` `v1.30.320`; thiếu `uv`/`ffmpeg`/`cmake`/MSVC C++ build tools.
  - **Quyết định bắt buộc:** Tạo `D:\BTL\.venv` bằng **Python 3.12** (`py -3.12`) + chỉ cài binary wheels + tải bản binary Windows CUDA dựng sẵn của `llama-server.exe` vào `D:\BTL\models\llama-bin\`.
- **Tiến độ:** `1 / 26` tasks (`3.8%`) — Chưa có chỉ số benchmark (Phase 1).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - GLM-5.4 thực thi `P0-T02` (khởi tạo `.venv` Python 3.12, cài dependencies, tải `llama-server.exe` CUDA dựng sẵn và dựng khung thư mục `backend/`).
