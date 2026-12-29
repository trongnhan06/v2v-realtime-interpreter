# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` — **Phase 13 (`ADR-012` — `v1.7-turbo-diarization-world`)** trên nhánh **`feat/teacher-feedback`**
- **Save Point gần nhất:** `savepoint/P13-T02` (commit `b80dc77`, GitHub synced: `true`)
- **Phase / Task hiện tại:** `P13` / **`P13-T03`** (`ASSIGNED`, Attempt 1, **`Deep-Focus`**) — Tiến độ: **`38 / 40` (`95.0%`)**
- **Lượt tiếp theo (`next_actor`):** **`DEEPSEEK`** (nên gõ `/new` trên OpenCode, dán `PROMPT_DEEPSEEK_OPENCODE.md` rồi gõ `next`)
- **Thành quả vừa khóa (`P13-T02`):**
  - Ngắt câu chính xác cao: VAD energy-valley + `96 ms` seam overlap, seam stitch/dedup, tách đa câu bảo vệ viết tắt, tonal-safe $F_0$ (`vi/zh/ja` khóa tuyệt đối), khiên chống ảo giác 10 ngôn ngữ.
  - Mở rộng đủ **10 ngôn ngữ thế giới** (`vi/en/zh/ja/ko/fr/de/es/it/ru`, `90` cặp dịch, `26` giọng CPU nạp lười `0.00 MB` VRAM).
  - Live RTX 3050 battery benchmark: Processing TTFA **`443.9 / 871.2 ms`**, Perceived Lag **`459.8 / 1058.9 ms`** (`-350 ms` p95!), VRAM **`2028.5 MB`**, **`12/12` gates PASS**, **`1087` pytest PASS**.
- **Nhiệm vụ đang giao (`P13-T03`, `Deep-Focus`):** Tách giọng & phân biệt nhiều người nói 100% CPU (`0 MB` VRAM) với `pyannote-3.0` + `3D-Speaker` (`diarize` song song ASR + `focusDominant` lọc tách giọng khi nói đè) + xuất `.MD`/`.TXT`/`.SRT` theo người nói.
