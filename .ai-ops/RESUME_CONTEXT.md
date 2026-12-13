# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P1-T03` APPROVED — chuẩn bị Save Point `savepoint/P1-T03` & mở `P1-T04`)
- **Save Point gần nhất:** `savepoint/P1-T03`
- **Phase / Task hiện hành:** `P1` / `P1-T03` (`DONE`) → kế tiếp **`P1-T04`** (Complexity: **`Standard`**)
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Kết quả thực nghiệm Phase 1 đến hiện tại (`6 / 26` tasks — `23.1%`):**
  - `P1-T01`: 30 Golden WAV (`16 kHz PCM_16`, `3.66 MB`) + `harness.py`.
  - `P1-T02` (ASR): **`faster-whisper large-v3-turbo`** (`delta VRAM 1.34 GB`, EN WER `2.7%`, ZH CER `2.2%`, Glossary `100%`; tối ưu `int8_float16`+`temp=0` ở `P1-T05`).
  - `P1-T03` (MT): **`HY-MT1.5-1.8B Q4_K_M`** thắng (`delta VRAM 1.29 GB`, TTFT `87/120 ms`, first-phrase `264/403 ms`, `55.4 tok/s`, `100%` KV cache & Glossary). Dự kiến ASR + MT ≈ `2.77 GB` VRAM (dư > 2 GB dưới trần 4.80 GB).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (OpenCode) thực thi `P1-T04`: Benchmark CPU TTS (`VieNeu-TTS` & `sherpa-onnx` Piper VI + `sherpa-onnx` Kokoro-82M / Piper EN & ZH, ép 0 MB VRAM).
