# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P2-T01` DONE & synced `savepoint/P2-T01` @ `50c9dea`; đang giao **`P2-T02` `Deep-Focus`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P2-T01` (`50c9dea`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P2` / **`P2-T02`** (`ASSIGNED`, Attempt 1, Complexity: **`Deep-Focus`**) — Tiến độ: **`9 / 26` (`34.6%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả Phase 2:**
  - `P2-T01` (`DONE`): `backend/app/audio/ring_buffer.py` (O(1) 16 kHz / 512-sample ring buffer, `0.135 ms`/block) + `discovery.py` (WASAPI + COM-safe `pycaw`/`psutil` meeting process discovery, 21/21 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (Complexity **`Deep-Focus`**) thực thi [P2_T02.md](file:///D:/BTL/.ai-ops/tasks/P2_T02.md): `backend/app/audio/capture.py` (`ProcessLoopbackCapture` Windows 11 WASAPI + `MicrophoneCapture` + `BrowserTabAudioIngestor` + `create_capture_source`) + `tests/test_audio_capture.py` với kiểm chứng sống 0% echo loop.
