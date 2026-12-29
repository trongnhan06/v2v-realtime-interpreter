# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` — **Phase 13 (`ADR-012` — `v1.7-turbo-diarization-world`)** đang thực thi trên nhánh **`feat/teacher-feedback`** (base HEAD `17f3715`, gồm `v1.6` + `STABLE_2_3S` + Glossaries + Mic Noise Suppression).
- **Save Point gần nhất:** `savepoint/P12-T02` / `milestone/v1.6-studio-flow`
- **Phase / Task hiện tại:** `P13` / **`P13-T01`** (`ASSIGNED`, Attempt 1, `Standard`) — Tiến độ: **`36 / 40` (`90.0%`)**
- **Lượt tiếp theo (`next_actor`):** **`DEEPSEEK`** (mở phiên OpenCode mới `/new`, dán `PROMPT_DEEPSEEK_OPENCODE.md` rồi gõ `next`)
- **Mục tiêu Phase 13 (`ADR-012` — 4 nâng cấp lõi, Peak VRAM vẫn `<= 4.80 GB`):**
  1. **`P13-T01` (`Standard` — ĐANG GIAO):** Contract v1.5 (10 ngôn ngữ + speaker/overlap), `scripts/setup_world_models.ps1` tải model CPU diarization & TTS thế giới, tăng tốc dịch (ASR dynamic tokens + zero-stall partial, MT greedy `temperature=0.0` + batch/ubatch + KV prewarm, chunker 4 từ/7 CJK, 6 P-cores TTS, parallel preload).
  2. **`P13-T02` (`Deep-Focus`):** Ngắt câu chính xác cao (VAD energy-valley cut + 96 ms seam overlap + seam dedup + multi-sentence split + 10-lang shield) & động cơ 10 ngôn ngữ (`vi/en/zh/ja/ko/fr/de/es/it/ru`).
  3. **`P13-T03` (`Deep-Focus`):** Tách giọng nhiều người nói 100% CPU (`0 MB` VRAM) với `pyannote-3.0` + `3D-Speaker` (`diarize` chạy song song GPU ASR = `0 ms` TTFA; `focusDominant` tách giọng nói đè) + xuất `.MD`/`.TXT`/`.SRT` theo người nói.
  4. **`P13-T04` (`Standard`):** C# `.NET 8.0` Blazor Web Cockpit (10 ngôn ngữ, thẻ màu người nói, cảnh báo nói song song, nút ưu tiên giọng) + E2E + `milestone/v1.7-turbo-diarization-world`.
