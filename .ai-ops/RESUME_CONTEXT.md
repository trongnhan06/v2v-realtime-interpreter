# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P1-T02` APPROVED — chuẩn bị Save Point `savepoint/P1-T02` & mở `P1-T03`)
- **Save Point gần nhất:** `savepoint/P1-T02`
- **Phase / Task hiện hành:** `P1` / `P1-T02` (`DONE`) → kế tiếp **`P1-T03`** (Effort khuyến nghị: **`High`**)
- **Kết quả thực nghiệm Phase 1 đến hiện tại:**
  - `P1-T01`: 30 Golden WAV (`8 vi`, `8 en`, `8 zh`, `6 stress`, `3.66 MB`) + `harness.py`.
  - `P1-T02` (ASR): **`faster-whisper large-v3-turbo`** thắng (loại `Qwen3-ASR-0.6B` do thiếu wheel vLLM/CUDA Windows). Số đo `int8`: delta VRAM **`1.34 GB`** (peak `1.48 GB`, trần `1.70 GB`), EN WER `2.70%`, ZH CER `2.23%`, VI WER `9.51%`, Glossary `100%`, clause p50/p95 `388/422 ms` (sẽ tối ưu `int8_float16` + `temperature=0.0` ở `P1-T05`). Bắt buộc chặn CPU Silero VAD trước ASR (5/5 clip im lặng bịa `"Thank you."`).
- **Tiến độ:** `5 / 26` tasks (`19.2%`) — Đạt mốc 2 tasks mới (`P1-T01` & `P1-T02`), nhắc mở tab ZCode mới!
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - GLM-5.4 (tab ZCode mới, Effort **`High`**) thực thi `P1-T03`: Benchmark MT (`HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF`) trên `llama-server.exe` cô lập có KV Prompt Cache qua cả 6 chiều `VI↔EN↔ZH`.
