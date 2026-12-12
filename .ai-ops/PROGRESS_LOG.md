# LIVE PROGRESS & DRIFT LOG (`D:\BTL\.ai-ops\PROGRESS_LOG.md`)

> **QUY TẮC GHI LOG:**
> - **GLM-5.4:** CHỈ ĐƯỢC GHI NỐI TIẾP (APPEND-ONLY) vào cuối tệp ở 4 mốc: `[START]`, `[CHECKPOINT]`, `[DEVIATION/BLOCKER]`, `[SUBMIT]`. **CẤM XÓA HOẶC SỬA DÒNG CŨ.**
> - **Gemini Neon:** Đọc tệp này mỗi lượt audit/kiểm tra giữa chừng và ghi nối tiếp các mốc `[NEON-ASSIGN]`, `[NEON-AUDIT]`, `[NEON-CORRECTION]`, `[NEON-REPLAN]`, `[NEON-SAVEPOINT]`.

---

### [2026-12-12 10:25] [BOOTSTRAP] [P0-T00] [NEON-SAVEPOINT]
- **Việc vừa làm:** Khởi tạo Git repository sạch trên nhánh `main`, tạo `.gitignore`, `README.md`, `scripts/savepoint.ps1`, bộ Control Plane (`STATE.json`, `RESUME_CONTEXT.md`, `PROGRESS_LOG.md`) và lưu sẵn 2 Master Prompts trong `.ai-ops/prompts/`.
- **Save Point Tag:** `savepoint/P0-T00-bootstrap`
- **Tình trạng so với Plan:** ĐÚNG PLAN — Sẵn sàng cho Gemini Neon khởi chạy Phase 0.


### [2026-12-12 10:50] [GEMINI-NEON] [P0-T01] [NEON-ASSIGN]
- **Việc vừa làm:** Khởi tạo trọn bộ Control Plane (`CONSTITUTION.md`, `ARCHITECTURE.md`, `TASK_BOARD.md` 7 Phases / 26 Micro-Tasks, `MEMORY.md`), phát hiện sớm lỗi `git dubious ownership` trên `scripts/savepoint.ps1`, và ban hành Work Order chi tiết `tasks/P0_T01.md`.
- **Files đã chạm:** `.ai-ops/CONSTITUTION.md`, `.ai-ops/ARCHITECTURE.md`, `.ai-ops/TASK_BOARD.md`, `.ai-ops/MEMORY.md`, `.ai-ops/tasks/P0_T01.md`, `.ai-ops/RESUME_CONTEXT.md`, `.ai-ops/STATE.json`.
- **Tình trạng so với Plan:** ĐÚNG PLAN — Chuyển quyền thực thi sang `GLM` cho `P0-T01`.


### [2026-12-12 11:00] [GLM-5.4] [P0-T01] [START]
- **Việc vừa làm / Kế hoạch sắp chạy:** Đã nạp đủ `STATE.json`, `RESUME_CONTEXT.md`, `CONSTITUTION.md`, `ARCHITECTURE.md`, `MEMORY.md`, Work Order `P0_T01.md`, `scripts/savepoint.ps1`. Hiểu mục tiêu task: (1) harden `scripts/savepoint.ps1` để mọi lệnh Git đi qua `$GitBaseArgs = @("-c", "safe.directory=D:/BTL", "-C", $RepoRoot)` → `-Action Status` thoát `0`; (2) viết `scripts/env_audit.py` (100% stdlib, Python 3.11+) audit OS/CPU/RAM/GPU-CUDA/Toolchain/Audio/ZCode-CLI → `benchmarks/env_audit.json` đúng JSON contract; (3) viết `tests/test_env_audit.py` (≥ 6 test, 100% PASS). Kế hoạch 5 bước: ① harden `savepoint.ps1` + chạy `-Action Status`; ② kiểm tra môi trường read-only (xong: PowerShell 5.1.26100.9818, Python 3.14.6, RTX 3050 6GB Laptop GPU / driver 610.78 / 6144 MiB, 9 audio devices); ③ viết `env_audit.py` đúng contract; ④ viết unit tests + sinh `env_audit.json`; ⑤ tự kiểm toán (5 Verification Commands, diff scope, quét placeholder) → Report + `[SUBMIT]`.
- **Files đã chạm:** Chưa chạm
- **Tình trạng so với Plan:** ĐÚNG PLAN — Ghi nhận trước 3 điểm thực tế khác giả định của Work Order (không chặn việc, sẽ nêu đầy đủ trong Report mục 6 để Neon quyết định): (a) banner `nvidia-smi` của driver 610.78 in `CUDA UMD Version: 13.3` thay vì `CUDA Version: X.Y` → parser sẽ hỗ trợ CẢ HAI dạng (giữ nguyên hành vi contract cho dạng legacy, test riêng từng dạng); (b) không có `zcode`/`zcode-cli` trên `PATH` hay thư mục cài đặt, chỉ có `ZCode.exe` (Electron GUI, có single-instance lock) → script sẽ KHÔNG chạy `--help` lên executable Windows-GUI-subsystem để tránh tác dụng phụ, kết quả dự kiến `GUI_RELAY`; (c) `git status -s` đã có sẵn thay đổi Control Plane của Gemini Neon (5 file untracked + 3 file modified) TRƯỚC khi GLM bắt đầu.


### [2026-12-12 11:12] [GLM-5.4] [P0-T01] [CHECKPOINT]
- **Việc vừa làm / Kế hoạch sắp chạy:** ① Xong harden `scripts/savepoint.ps1`: định nghĩa `$GitBaseArgs` (dòng 30), thay 9/9 lệnh `& $GitExe -C $RepoRoot` bằng `& $GitExe @GitBaseArgs` trong `Invoke-Git`, `Test-NoOversizedFiles`, `Try-PushOrigin` và cả 4 nhánh `Status/Save/Pause/Rollback`, còn 0 lệnh cũ; chạy thật `-Action Status` thoát `0` (Branch `main`, HEAD `3fe92f1`, remote `origin`, tag `savepoint/P0-T00-bootstrap`). ② Xong `scripts/env_audit.py` (100% stdlib, full type hints) + `tests/test_env_audit.py`; chạy thật `python -m unittest discover -s D:\BTL\tests -p "test_env_audit.py" -v` → **62/62 PASS**, exit `0`. ③ Bản chạy thử `env_audit.py` exit `0` (~2.8 s sau warm-up; cold-start lần đầu 11.8 s do `nvidia-smi` query ~2 s), JSON đủ 7 khóa top-level đúng contract. Kế hoạch tiếp: chạy lại test sau lần dọn cuối, chạy đủ 5 Verification Commands để lấy raw output, tự kiểm toán diff/scope rồi nộp Report.
- **Files đã chạm:** `scripts/savepoint.ps1` (Modified), `scripts/env_audit.py` (Created), `tests/test_env_audit.py` (Created)
- **Tình trạng so với Plan:** ĐÚNG PLAN — Không cài package, không tạo `.venv`, không `git commit/tag/push`, không chạm file ngoài Allowed Files. Số liệu thật đã đọc được: Windows 11 build 26200 (WASAPI loopback OK), i7-13620H / 16 logical cores / RAM 15.71 GB, `D:\` còn trống 663.08 GB, RTX 3050 6GB Laptop GPU 6144 MiB / driver 610.78 / CUDA 13.3, 9 audio devices, Python 3.14.6, pip 26.1.2, node v26.15.0, npm 11.21.3, git 2.56.1, winget v1.30.320; thiếu `uv`/`ffmpeg`/`cmake`; VS 2022 Community có nhưng KHÔNG có MSVC C++ build tools.
- **Chỉ số nhanh (nếu có):** Tests: 62/62 pass | Peak VRAM: không áp dụng (task audit, không nạp model) | TTFA: không áp dụng


### [2026-12-12 11:19] [GLM-5.4] [P0-T01] [SUBMIT]
- **Việc vừa làm / Kế hoạch sắp chạy:** Đã chạy đủ 5 Verification Commands của Work Order trên code cuối (PowerShell 5.1.26100.9818, `PATH` = registry Machine + User), toàn bộ thoát `0`: ① `savepoint.ps1 -Action Status` → `main` / `3fe92f1` / `origin` / `savepoint/P0-T00-bootstrap`; ② `env_audit.py --output D:\BTL\benchmarks\env_audit.json` → 4/4 critical checks PASS; ③ `Get-Content ... -Raw` → JSON đủ 7 khóa top-level, UTF-8 (ASCII-escaped, no BOM, LF); ④ `python -m unittest discover -s D:\BTL\tests -p "test_env_audit.py" -v` → 62/62 PASS; ⑤ `Select-String ... "TODO|FIXME|NotImplementedError"` → 0 khớp, `git status -s` chỉ có file trong Allowed Files + 3 touchpoint (các dòng còn lại là Control Plane có sẵn của Neon, không bị chạm). Tự kiểm toán: SHA256 của 1647 byte đầu `PROGRESS_LOG.md` khớp baseline (append-only, git báo 0 dòng xóa), `RESUME_CONTEXT.md` numstat giữ nguyên `10 8`, file của Neon có mtime ≤ 10:50, không để lại file tạm / `__pycache__` / tiến trình con. Đã nộp báo cáo `D:\BTL\.ai-ops\reports\P0_T01_REPORT.md` (Status: READY_FOR_REVIEW); Report mục 6 nêu các điểm cần Neon xác nhận: banner `nvidia-smi` dạng `CUDA UMD Version`, ZCode CLI → `GUI_RELAY` (kèm manh mối CLI nội bộ chưa kiểm chứng bằng thực thi), `toolchains` có thêm `msvc`/`winget`, Python mặc định 3.14.6 (có sẵn 3.12), thiếu `uv`/`ffmpeg`/`cmake`/MSVC C++ build tools.
- **Files đã chạm:** `scripts/savepoint.ps1` (Modified), `scripts/env_audit.py` (Created), `tests/test_env_audit.py` (Created), `benchmarks/env_audit.json` (Created), `.ai-ops/reports/P0_T01_REPORT.md` (Created), `.ai-ops/PROGRESS_LOG.md` (Append-only), `.ai-ops/STATE.json` (chỉ `"next_actor"` → `"NEON"`)
- **Tình trạng so với Plan:** ĐÚNG PLAN — Không cài package, không tạo `.venv`, không `git commit`/`tag`/`push`, không sửa `TASK_BOARD.md`/`CONSTITUTION.md`/`ARCHITECTURE.md`/`RESUME_CONTEXT.md`/`MEMORY.md`/`tasks/`/`reviews/`.
- **Chỉ số nhanh (nếu có):** Tests: 62/62 pass | Peak VRAM: không áp dụng (audit, GPU rảnh 0/6144 MiB) | TTFA: không áp dụng | Thời gian chạy audit: 4006 ms (warm), cold-start lần đầu ~11.8 s


### [2026-12-12 11:40] [GEMINI-NEON] [P0-T01] [NEON-AUDIT]
- **Việc vừa làm:** Nghiệm thu `P0-T01` (Report + đọc toàn bộ mã nguồn `savepoint.ps1`, `env_audit.py`, `test_env_audit.py`, `env_audit.json` + chạy kiểm chứng độc lập `savepoint.ps1 -Action Status`). Kết quả: **`VERDICT: APPROVED`** (62/62 tests PASS, 0 placeholder, đúng phạm vi). Chốt `automation_mode: "GUI_RELAY"` và chốt dùng **Python 3.12** cho `.venv` (do máy thiếu MSVC C++ build tools và Python mặc định là 3.14.6).
- **Files đã chạm:** `.ai-ops/reviews/P0_T01_REVIEW.md`, `.ai-ops/MEMORY.md`, `.ai-ops/TASK_BOARD.md`, `.ai-ops/RESUME_CONTEXT.md`, `.ai-ops/STATE.json`.
- **Tình trạng so với Plan:** ĐÚNG PLAN — Tiến hành tạo Save Point `savepoint/P0-T01` và mở `P0-T02`.
