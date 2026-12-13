# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (**Phase 1 DONE** `milestone/phase-1` @ `603b8da`, `ADR-004` locked; đang giao **Phase 2 `P2-T01` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P1-T05` / **`milestone/phase-1`** (`603b8da`, GitHub synced: `true`)
- **Phase / Task hiện hành:** **`P2`** / **`P2-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`**) — Tiến độ: **`8 / 26` (`30.8%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Bộ 4 Engine Đã Khóa (`ADR-004` — Co-Residency `2.74 GB / 4.80 GB` VRAM, Ultra-Fast TTFA `544 / 943 ms`):**
  - CPU Silero VAD v5 (`0.0 MB` VRAM, 5/5 silence/noise gated)
  - GPU `faster-whisper large-v3-turbo int8` (`1.31 GB`, `temperature=0.0`, `without_timestamps=True`)
  - Isolated GPU `llama-server.exe b13171` (`:8081`) + `HY-MT1.5-1.8B-Q4_K_M.gguf` (`1.29 GB`, `100%` KV cache)
  - CPU TTS Router: `sherpa-onnx==1.13.4` Piper VI/EN/ZH (`0.0 MB` VRAM, mặc định Ultra-Fast) + `VieNeu-TTS v3 Nano` (`Minh Quân`, 24 kHz, tùy chọn Balanced VI)
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** tại ranh giới Phase 1 → Phase 2, Complexity **`Deep-Focus`**) thực thi [P2_T01.md](file:///D:/BTL/.ai-ops/tasks/P2_T01.md): `backend/app/audio/ring_buffer.py` & `backend/app/audio/discovery.py` + `tests/test_audio_foundation.py`.
