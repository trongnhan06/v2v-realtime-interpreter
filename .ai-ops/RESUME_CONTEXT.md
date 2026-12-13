# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P1-T04` APPROVED — chuẩn bị Save Point `savepoint/P1-T04` & mở `P1-T05 Deep-Focus`)
- **Save Point gần nhất:** `savepoint/P1-T04`
- **Phase / Task hiện hành:** `P1` / `P1-T04` (`DONE`) → kế tiếp **`P1-T05`** (Complexity: **`Deep-Focus`**, task cuối Phase 1)
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Kết quả thực nghiệm Phase 1 (`7 / 26` tasks — `26.9%`):**
  - `P1-T02` (ASR): `faster-whisper large-v3-turbo` (`delta 1.34 GB` VRAM, EN `2.7%` WER, ZH `2.2%` CER, Glossary `100%`).
  - `P1-T03` (MT): `HY-MT1.5-1.8B Q4_K_M` (`delta 1.29 GB` VRAM, TTFT `87 ms`, first-phrase `264/403 ms`, `55.4 tok/s`, `100%` KV cache).
  - `P1-T04` (TTS CPU — `0.0 MB VRAM`, pin `sherpa-onnx==1.13.4`): Piper EN `64 ms` / ZH `88 ms` / VI `67 ms` (RTF `0.03`), `VieNeu-TTS v3 Nano` VI `148 ms` (RTF `0.055`, 24 kHz).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`**, Complexity **`Deep-Focus`**) thực thi `P1-T05`: tinh chỉnh `compute_type` ASR (`int8` vs `int8_float16` vs `float16`), chạy đồng thời cả 4 engine (CPU Silero VAD + GPU ASR + GPU `llama-server` MT + CPU TTS Router) chứng minh **Peak VRAM ≤ 4.80 GB** & **Processing TTFA Ultra-Fast p50 < 850 ms / p95 < 1000 ms**.
