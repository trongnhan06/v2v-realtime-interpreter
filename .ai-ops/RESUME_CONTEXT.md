# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P1-T01` APPROVED — chuẩn bị Save Point `savepoint/P1-T01` & mở `P1-T02`)
- **Save Point gần nhất:** `savepoint/P1-T01`
- **Phase / Task hiện hành:** `P1` / `P1-T01` (`DONE`) → kế tiếp **`P1-T02`** (Effort khuyến nghị: **`High`**)
- **Chế độ điều phối:** `GUI_RELAY` (1 từ khóa `next` giữa Antigravity & ZCode)
- **Thành quả Phase 1:**
  - `P1-T01`: Bộ 30 Golden Audio WAV (`8 vi`, `8 en`, `8 zh`, `6 stress`, `16 kHz mono PCM_16`, `3.66 MB`) + `benchmarks/harness.py` (WER/CER/p50-p95/`VramPeakMonitor` 50 ms) — 264 pytest PASS, 67 xUnit PASS.
- **Ngân sách cứng:** Peak VRAM ≤ 4.80 GB (ASR ≤ 1.70 GB, MT ≤ 1.80 GB, VAD & TTS = 0 MB CPU), Processing TTFA p50 < 850 ms / p95 < 1000 ms.
- **Tiến độ:** `4 / 26` tasks (`15.4%`).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - GLM-5.4 (Effort **`High`**) thực thi `P1-T02`: Benchmark thực nghiệm ASR (`faster-whisper large-v3-turbo INT8` Clause + Overlapped Streaming vs `Qwen3-ASR-0.6B`) trên 30 Golden clips.
