# RESUME CONTEXT — Realtime V2V Interpreter (`D:\BTL`)

- **Trạng thái hiện tại:** `RUNNING` (`P4-T03` DONE & synced `savepoint/P4-T03` + **`milestone/phase-4`** @ `c6bc97a`; mở **Phase 5** — giao **`P5-T01` `Standard`** cho `DEEPSEEK`)
- **Save Point gần nhất:** `savepoint/P4-T03` + `milestone/phase-4` (`c6bc97a`, GitHub synced: `true`)
- **Phase / Task hiện hành:** `P5` / **`P5-T01`** (`ASSIGNED`, Attempt 1, Complexity: **`Standard`** — task `1 / 3` của Phase 5) — Tiến độ: **`20 / 26` (`76.9%`)**
- **Worker đang thực thi:** `DEEPSEEK` (**DeepSeek V4.1 Flash trên OpenCode**)
- **Thành quả vừa hoàn tất — Phase 4 (`3 / 3` DONE, `milestone/phase-4`):**
  - `P4-T01` (`DONE`): `pipeline_orchestrator.py` — 4-task overlapped MT ∥ TTS orchestrator (22/22 PASS).
  - `P4-T02` (`DONE`): `backend/app/api/{exporter,runtime,routes}.py` — đủ 11 REST endpoints chuẩn `camelCase` + xuất `.txt`/`.md`/`.srt` UTF-8 (22/22 PASS).
  - `P4-T03` (`DONE`): `backend/app/api/websockets.py` (`/ws/events`, `/ws/audio-in`) + `backend/app/main.py` (strict CORS `localhost:5000`, lifespan `runtime.shutdown()`, import-safe 0 MB VRAM, 21/21 PASS).
- **Bước kế tiếp ngay khi `RESUME` / `next`:**
  - DeepSeek V4.1 Flash (**mở phiên OpenCode mới `/new`** tại ranh giới Phase 4 → Phase 5, Complexity **`Standard`**) thực thi [P5_T01.md](file:///D:/BTL/.ai-ops/tasks/P5_T01.md): tạo `web/V2VInterpreter.Web` (`ASP.NET Core 8.0 Blazor Interactive Server`, `http://localhost:5000`, SDK `8.0.428` qua `web/global.json`, ZERO Node.js/CDN) + `SidecarApiClient` (11 REST) + `SidecarEventStreamClient` (`/ws/events`, `IAsyncDisposable`) + Companion Shell tiếng Việt + 15–20 xUnit tests (`dotnet build -warnaserror` + `dotnet test` 100% PASS).
