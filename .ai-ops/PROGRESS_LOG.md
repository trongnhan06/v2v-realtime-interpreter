# LIVE PROGRESS & DRIFT LOG (`D:\BTL\.ai-ops\PROGRESS_LOG.md`)

> **QUY TẮC GHI LOG:**
> - **GLM-5.4:** CHỈ ĐƯỢC GHI NỐI TIẾP (APPEND-ONLY) vào cuối tệp ở 4 mốc: `[START]`, `[CHECKPOINT]`, `[DEVIATION/BLOCKER]`, `[SUBMIT]`. **CẤM XÓA HOẶC SỬA DÒNG CŨ.**
> - **Gemini Neon:** Đọc tệp này mỗi lượt audit/kiểm tra giữa chừng và ghi nối tiếp các mốc `[NEON-ASSIGN]`, `[NEON-AUDIT]`, `[NEON-CORRECTION]`, `[NEON-REPLAN]`, `[NEON-SAVEPOINT]`.

---

### [2026-12-12 10:25] [BOOTSTRAP] [P0-T00] [NEON-SAVEPOINT]
- **Việc vừa làm:** Khởi tạo Git repository sạch trên nhánh `main`, tạo `.gitignore`, `README.md`, `scripts/savepoint.ps1`, bộ Control Plane (`STATE.json`, `RESUME_CONTEXT.md`, `PROGRESS_LOG.md`) và lưu sẵn 2 Master Prompts trong `.ai-ops/prompts/`.
- **Save Point Tag:** `savepoint/P0-T00-bootstrap`
- **Tình trạng so với Plan:** ĐÚNG PLAN — Sẵn sàng cho Gemini Neon khởi chạy Phase 0.
