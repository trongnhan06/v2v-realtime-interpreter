# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P1-T05` APPROVED, `ADR-004` khóa model Phase 1 — chuẩn bị Save Point `savepoint/P1-T05` + `milestone/phase-1` & mở Phase 2 `P2-T01`)
- **Save Point gần nhất:** `savepoint/P1-T05` (`milestone/phase-1`)
- **Phase / Task hiện hành:** `P1` DONE (`5/5`, `8/26` — `30.8%`) → mở **Phase 2 (`P2-T01`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Bộ 4 Engine Đã Khóa (`ADR-004` — Verified Co-Residency `2.74 GB / 4.80 GB` VRAM, Ultra-Fast TTFA `544 / 943 ms`):**
  - CPU Silero VAD v5 (`0.0 MB` VRAM, 5/5 silence/noise gated)
  - GPU `faster-whisper large-v3-turbo int8` (`1.31 GB`, `temperature=0.0`, `without_timestamps=True`)
  - Isolated GPU `llama-server.exe b13171` (`:8081`) + `HY-MT1.5-1.8B-Q4_K_M.gguf` (`1.29 GB`, `100%` KV cache)
  - CPU TTS Router: `sherpa-onnx==1.13.4` Piper VI/EN/ZH (`0.0 MB` VRAM, mặc định Ultra-Fast) + `VieNeu-TTS v3 Nano` (`Minh Quân`, 24 kHz, tùy chọn Balanced VI)
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** tại ranh giới Phase 1 → Phase 2, Complexity **`Deep-Focus`**) thực thi **`P2-T01`**: Unified 16kHz/32ms Audio Ring Buffer (`backend/app/audio/ring_buffer.py`) & Windows Audio Device / Meeting Process Discovery Service (`backend/app/audio/discovery.py`).
