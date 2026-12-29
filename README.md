# Phiên Dịch Tai Nghe Realtime — Personal Meeting Interpreter `v1.7-turbo-diarization-world`

Web App **localhost** dịch **song hướng Voice-to-Voice** trên **10 ngôn ngữ thế giới** (`vi/en/zh/ja/ko/fr/de/es/it/ru`, đủ **90 cặp dịch**), phân biệt người nói và tách giọng khi nói đè **100% CPU (`0 MB` VRAM)**, chạy độc lập cạnh **Zoom / Microsoft Teams / Google Meet** hoặc dùng trong họp trực tiếp, với **Processing TTFA < 1 giây**, **100% mô hình Open-Source chạy nội bộ** (không cloud, không fine-tuning), tối ưu cho **NVIDIA RTX 3050 6GB + Intel Core i7-13620H**.

---

## 1. Tính năng chính

- **Dịch tai nghe tức thời:** phụ đề song ngữ **mới nhất luôn ghim trên cùng** + giọng đọc bản dịch trong tai nghe, trễ trung bình `~0.59 s` (đo thật), có ô **Độ trễ loa** trung thực (TTFA + âm thanh còn xếp hàng).
- **3 nguồn âm thanh sạch:** WASAPI Per-Process Loopback (Zoom/Teams/Zalo), Browser Tab Capture (Meet/YouTube), Micro vật lý.
- **3 chế độ thu / 10 ngôn ngữ (90 cặp dịch):** `vi`, `en`, `zh`, `ja`, `ko`, `fr`, `de`, `es`, `it`, `ru` + `Tự nhận diện` nguồn, chuyển hướng nóng giữa phiên.
- **Đầu ra theo hệ thống Windows:** `OutputDeviceId = null` → tự chuyển theo loa mặc định mới trong **`72.75–85.27 ms`** khi cắm/rút tai nghe hoặc đổi Bluetooth (`P7-T02`), vẫn cho phép ghim cố định 1 thiết bị.
- **Âm thanh thông minh:** Auto-Ducking tự giảm âm ứng dụng họp (luôn khôi phục âm lượng gốc) + Adaptive TTS Speed `1.0x → 1.55x` (WSOLA giữ cao độ, điều khiển bởi cả WPM người nói và độ sâu hàng đợi).
- **v1.2 — Đọc trọn câu (Iron Law `ADR-006`):** khi một câu đã bắt đầu phát, **mọi mệnh đề nối tiếp đều được đọc hết** (`0` continuation drops), kèm cắt khoảng lặng chết của TTS và nén tuyến tính `time_scale_wsola` để bám kịp người nói nhanh `1.25x`.
- **v1.3 — Bảo toàn câu hỏi & ngắt nghỉ chuẩn cabin (`ADR-008`):** bộ phát hiện lên giọng cuối câu ($F_0$) + `SemanticFragmentCoalescer` giữ tối đa `750 ms` **chỉ** với mảnh câu hỏi/mệnh đề bị cắt dang dở (câu trọn nghĩa đi thẳng `0 ms`), quy tắc bảo toàn nghi vấn/khẳng-phủ định trong prompt MT và `ensure_question_punctuation` — **6/6 câu hỏi thật** ra đúng dạng nghi vấn; kèm khoảng nghỉ ngữ điệu **`120 / 260 / 320 ms`** sau mệnh đề / câu / câu hỏi (sàn `80 / 180 / 220 ms` khi đọc nhanh) để các câu không bị đọc dính vào nhau.
- **v1.4 — Edge-AI co giãn & KHÔNG cần sạc (`ADR-009`):** thang tính toán 3 tầng `gpu_ac` / `gpu_battery` / `cpu_edge` tự dò GPU, VRAM, nguồn điện và P-core Intel; **`PowerProfileWatcher`** phát hiện rút sạc giữa cuộc họp trong `<= 2.0 s`, tắt ngay phụ đề tạm trên GPU và **hoán đổi nóng ASR `large-v3-turbo → small:int8`** giữa 2 câu (giải phóng ~800 MB VRAM, không mất phiên, không còn cú spike `7,146 ms`), chống nhiễu cắm lại bằng hysteresis `5.0 s`; `llama-server` bật **`-fa on -ctk q8_0 -ctv q8_0 --threads <P-core>`** (giảm ~47% KV cache & điện năng GPU); chạy được **`0 MB` VRAM** trên laptop không có GPU rời bằng `V2V_DEVICE_PREFERENCE=cpu` (`faster-whisper-small:int8` CPU P-core + `llama-server -ngl 0` + VAD/TTS CPU).
- **v1.5 — Bộ dịch Cabin đồng thời (`ADR-010`, `0 MB` VRAM thêm):** lớp neuro-symbolic thuần Python/NumPy giữ mạch hội thoại xuyên các lát cắt VAD — lược từ đệm/nói lắp (`um/uh/ờm`, `"we we"` → `"we need"`), **Salami + keo liên kết** (`DiscourseStateTracker` + `apply_discourse_bridge`, không lặp keo), **dự phóng cấu trúc** (`Not only → but also`, `Although → contrast`, `If → consequence`, chủ ngữ nặng kiểu `"The committee, which..."`), **bẻ lái mượt không "xin lỗi"** (`however/actually/is a complete myth`) và **Treo giọng an toàn thanh điệu** (dấu `,` cho Piper VITS + nghỉ `75 ms` sàn `50 ms` + fade `4 ms` khi mệnh đề còn mở, giữ nguyên `120/260/320 ms` cho câu trọn nghĩa; **KHÔNG dịch cao độ $F_0$ trên tiếng Việt/Trung**).
- **v1.6 — Văn bản liền mạch & 13 giọng Studio (`ADR-011`):** phụ đề mặc định chuyển sang **Văn bản liền mạch** kiểu gõ bàn phím (con trỏ nhấp nháy `▍`, tự xuống đoạn khi nghỉ `>= 6 s` / đổi chiều ngôn ngữ / đủ `420` ký tự hết câu, tự cuộn êm + nút **↓ Về cuối văn bản**, bật/tắt **Hiện bản gốc**), vẫn giữ toggle **Dạng thẻ chi tiết** để soi latency từng lát cắt; thêm dropdown **Giọng đọc bản dịch** chọn nóng trong **13 giọng CPU `0 MB` VRAM** có sẵn trên đĩa (`7` tiếng Việt gồm 6 giọng VieNeu 24 kHz Studio, `3` tiếng Anh + `3` tiếng Trung gồm Kokoro-82M Studio), hot-switch giữa phiên qua `PATCH /api/session/config`; đồng thời **triệt tiêu thừa từ nối** (`"và "` spam), **chống lặp lại câu cũ** trên mảnh ngắn, sửa **câu gián tiếp** bị biến thành `?` và **nén từ vựng phát âm** ngắn gọn giữ nguyên 100% nghĩa.
- **v1.7 — 10 ngôn ngữ thế giới & Tách giọng đa người nói CPU (`ADR-012`):** mở rộng **10 ngôn ngữ** (`vi/en/zh/ja/ko/fr/de/es/it/ru`, 90 cặp dịch) cùng **26 giọng CPU `0 MB` VRAM** (nạp lười theo ngôn ngữ đích; `scripts/setup_world_models.ps1` tải sẵn bộ model thế giới); **Phân biệt người nói** bằng `pyannote-segmentation-3-0` + `3D-Speaker` ONNX CPU (`0.00 MB` VRAM delta, 8/8 = 100% phân biệt giọng thật, chạy song song GPU ASR) với thẻ màu **Người nói 1/2/...**, cảnh báo **`Nói song song`**, tự xuống đoạn khi đổi người nói và nút **ghim 1 chạm "Ưu tiên giọng này"** để tách giọng chính khi nói đè bằng STFT Wiener thuần CPU (`0.8205 → 0.8741` tương quan giọng đích, `0.7379 → 0.5160` giọng đè); xuất `.TXT/.MD/.SRT` kèm tên người nói khi phiên có dữ liệu phân biệt giọng (phiên 1 giọng giữ nguyên định dạng cũ 100%).
- **v1.2 — Chế độ Thông minh Dùng Pin (`ADR-007`):** tự phát hiện sạc/pin; khi dùng pin tự chuyển ASR sang `faster-whisper-small` (`int8`, nhẹ hơn ~3.3x), tạm bỏ phụ đề tạm trên GPU để bản dịch cuối không phải chờ, tắt Windows EcoQoS để TTS/VAD chạy trên P-core và giữ máy không ngủ sâu — vẫn đạt **`< 1.0 s`** ngay khi không cắm sạc.
- **Chất lượng hội nghị:** Hallucination Shield 4 lớp (0 ảo giác trên clip im lặng), 3-sentence Sliding Context, **Live Glossary** áp dụng tức thì cho ASR + MT, ô ghim nhanh **Tên riêng cần giữ nguyên** (`Name → Name`).
- **Barge-in:** ngắt bản dịch đang đọc bằng 1 nút.
- **Xuất biên bản:** `.TXT` / `.MD` / `.SRT` (UTF-8, luôn xuôi thời gian).
- **1-Click launcher + `stop_interpreter.bat`** cho Windows 11: tự dọn phiên cũ thuộc `D:\BTL`, từ chối an toàn cổng của app lạ, tắt sạch 100% tiến trình khi dừng.

---

## 2. Kiến trúc 2 tầng

```text
┌──────────────────────────────┐        HTTP/JSON (camelCase)        ┌──────────────────────────────┐
│  C# .NET 8.0 Blazor          │  ───────────────────────────────▶  │  Python 3.12 AI Sidecar      │
│  ASP.NET Core Interactive    │     127.0.0.1:8001 (REST + WS)     │  FastAPI + Uvicorn           │
│  Server + SignalR            │  ◀───────────────────────────────  │  (app.main:app)              │
│  http://localhost:5000       │                                    │  VAD · ASR · MT · TTS        │
└──────────────────────────────┘                                    └──────────────┬───────────────┘
                                                                                   │ child process
                                                                   ┌───────────────▼──────────────┐
                                                                   │ llama-server.exe b13171      │
                                                                   │ HY-MT1.5-1.8B Q4_K_M         │
                                                                   │ 127.0.0.1:8081 (Win32 Job)   │
                                                                   └──────────────────────────────┘
```

| Tầng | Công nghệ | Chi tiết |
|---|---|---|
| **Web Cockpit** | C# `.NET 8.0` (SDK `8.0.428` pin qua `web/global.json`) | ASP.NET Core **Blazor Interactive Server** + SignalR; đúng **3 file JS vanilla** (`AudioWorklet` 16 kHz cho Tab Capture + cuộn êm văn bản liền mạch). **Không Node.js / npm / React / Vite / CDN.** Giao diện 10 ngôn ngữ, thẻ màu người nói + nút ghim 1 chạm. |
| **AI Engine Sidecar** | Python `3.12.10` (`.venv`) | FastAPI `127.0.0.1:8001`, 12 REST endpoint `camelCase` (gồm `GET /api/tts/voices`) + `/ws/events` + `/ws/audio-in`; pipeline 3 tầng chồng lấn, inference GPU/CPU chạy ngoài event loop. |
| **VAD** | Silero VAD v5 (`onnxruntime` CPU) | `0 MB` VRAM, đóng/mở câu theo `ULTRA_FAST` 320 ms / `BALANCED` 640 ms + cắt valley năng lượng / `96 ms` seam overlap. |
| **ASR** | `faster-whisper large-v3-turbo` (`int8`) | GPU `1.31 GB` delta, 10 ngôn ngữ, Hallucination Shield 4 lớp, biasing theo glossary. |
| **MT** | `HY-MT1.5-1.8B Q4_K_M` trên `llama-server.exe` | GPU `1.29 GB` delta, KV prompt cache 100%, SSE streaming, `CancelledError` barge-in, 10 ngôn ngữ. |
| **TTS** | `sherpa-onnx==1.13.4` (Piper) + `VieNeu-TTS v3 Nano` 24 kHz + Kokoro-82M Studio | `0 MB` VRAM, **26 giọng CPU** (10 ngôn ngữ, nạp lười), `73–83 ms` TTFA/câu ngắn, WSOLA giữ cao độ khi tăng tốc. |
| **Diarization & Separation** | `pyannote-segmentation-3-0` + `3D-Speaker` ONNX CPU + STFT Wiener | **`0.00 MB` VRAM delta** (`CPUExecutionProvider`, chỉ nạp khi bật `diarize`/`focusDominant`): phát hiện nói đè `0.9867`, phân biệt giọng `100%` (8/8), `pyannote` ấm `43.04 ms`, tách giọng chính `focusDominant` thuần CPU. |

Chi tiết quyết định kiến trúc: `.ai-ops/ADR/ADR-002` (stack) và `ADR-004` (khóa mô hình Phase 1). Hợp đồng API: `.ai-ops/contracts/sidecar_contract.md`.

---

## 3. Hiệu năng đo thật trên RTX 3050 6GB

| Chỉ số | Kết quả thật | Trần / SLA |
|---|---|---|
| **Peak VRAM toàn hệ thống** (NVML) | **2740 MB** | ≤ 4800 MB |
| VRAM drift sau soak mật độ cao | `+4.0 MB` | — |
| **TTFA Siêu nhanh** (6 chiều, E2E `P6-T01`) | **p50 592 ms / p95 675 ms** | < 850 / < 1000 ms |
| **TTFA soak** (36 lượt / 6 chiều, `P6-T02`) | **p50 583 ms / p95 611 ms** | < 850 / < 1000 ms |
| **Đọc trọn câu** (`v1.2`, `P8-T02`) | **0 continuation drops / voiced = detected** | 100% câu |
| **Tốc độ đọc** (`v1.2`) | **1.0x → 1.55x** (WSOLA giữ cao độ) | 440 Hz ± 1.5 Hz |
| **Chế độ pin 30 W** (`v1.2`, `ADR-007`) | **Processing p50 574.0 / p95 643.8 ms**, Perceived p50 593.4 / p95 1316.9 ms, VRAM **1938 MB** | `p50 < 600 / p95 < 1000 ms` |
| **Latency `v1.2`** | `benchmarks/continuous_realtime_report.json` (EN + Fast EN 1.25x + VI) | `p50 < 950 ms` |
| **Độ trễ cảm nhận liên tục** (`P7-T01`) | **p50 589.1 ms / p95 1401.4 ms** | — |
| **Hot-swap loa mặc định Windows** (`P7-T02`) | **72.75–85.27 ms** (FIFO nguyên vẹn) | < 85 ms (mục tiêu) |
| Hallucination stress (im lặng / HVAC / gõ phím) | **0 ảo giác** | 0 |
| **Fault-injection sống** | **5/5 PASS** | 5/5 |
| **10 ngôn ngữ / 90 cặp dịch / 26 giọng CPU** (`v1.7`, `P13-T02`) | **Pin `gpu_battery`: TTFA p50 443.91 ms / p95 871.24 ms**, Perceived `459.81 / 1058.91 ms`, Peak VRAM **2028.5 MB**, `12/12` gates PASS | `< 850 / < 1000 ms` |
| **Tách giọng đa người nói CPU** (`v1.7`, `P13-T03`) | **`0.00 MB` VRAM delta**, `pyannote` ấm **43.04 ms**, phân biệt giọng **8/8 (100%)**, nói đè **0.9867**, tách đè target `0.8205 → 0.8741` / đè `0.7379 → 0.5160` | `0 MB` VRAM |
| Bộ kiểm thử | **213 xUnit** + **1109 pytest** (+21 subtests) | 100% PASS |

5 bài fault-injection sống: kill/auto-restart `llama-server.exe` (PID mới), 20 WebSocket churn + 10 bad frame, barge-in, khôi phục âm lượng `pycaw` `1.0 → 0.25 → 1.0`, 10 Blazor circuit connect/dispose sạch.

---

## 4. Bắt đầu nhanh (1-Click)

**Yêu cầu:** Windows 11, RTX 3050 6GB (hoặc mạnh hơn), tai nghe, các mô hình đã có trong `D:\BTL\models`.

1. Nhấp đúp **`start_interpreter.bat`** ở thư mục gốc.
2. Chờ dòng `HE THONG DANG CHAY - SAN SANG PHIEN DICH` (lần đầu 40–90 giây).
3. Trình duyệt tự mở `http://localhost:5000` → chọn nguồn âm thanh, hướng dịch → **Bắt đầu phiên**.
4. Tắt an toàn bằng **`Ctrl + C`** ở cửa sổ đen hoặc nhấp đúp **`stop_interpreter.bat`** (khôi phục âm lượng + 0 zombie).
5. Lỡ đóng cửa sổ bằng nút `X`? Cứ mở lại `start_interpreter.bat`: launcher tự nhận diện & dọn phiên cũ thuộc `D:\BTL` trước khi khởi động (cổng của app lạ vẫn bị từ chối kèm tên + PID).

Launcher hỗ trợ:

```powershell
# Chạy bình thường, không tự mở trình duyệt
powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -NoBrowser

# Kiểm chứng toàn bộ luồng bật/tắt (Sidecar + llama-server + Blazor + export proxy)
powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -SmokeTest

# Bỏ qua bước build khi DLL Release đã có
powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -SkipBuild

# Đổi cổng khi cần
powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -SidecarPort 8001 -WebPort 5000
```

**Hướng dẫn sử dụng chi tiết + kịch bản demo 3 phút + xử lý sự cố:** xem **[USER_GUIDE.md](USER_GUIDE.md)**.

> `-SmokeTest` in ra dòng xác nhận `LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200` và thoát mã `0` — dùng được trong CI/kiểm thử tự động (không bao giờ `pause`).

---

## 5. Cấu trúc dự án

```text
D:\BTL
├── start_interpreter.bat        # 1-Click launcher (gọi scripts\start_app.ps1)
├── stop_interpreter.bat         # 1-Click tắt sạch (Sidecar + Web + llama-server thuộc D:\BTL)
├── USER_GUIDE.md                # Hướng dẫn người dùng cuối (tiếng Việt)
├── scripts/
│   ├── start_app.ps1            # Orchestrator PowerShell 5.1 (Sidecar :8001 + Web :5000)
│   ├── setup_world_models.ps1   # Tải bộ model 10 ngôn ngữ + diarization CPU (0 MB VRAM)
│   ├── savepoint.ps1            # Save point Git (dành cho Technical Director)
│   └── env_audit.py             # Kiểm toán phần cứng/môi trường
├── backend/                     # Python 3.12 AI Engine Sidecar (FastAPI)
│   └── app/{audio,pipeline,orchestrator,api,core}/
├── web/                         # C# .NET 8.0 solution
│   ├── V2VInterpreter.Contracts # DTO camelCase dùng chung
│   ├── V2VInterpreter.Web       # Blazor Interactive Server cockpit
│   └── V2VInterpreter.Tests     # xUnit (213 test)
├── tests/                       # pytest (launcher, E2E SLA, soak, REST/WS, pipeline…)
├── benchmarks/                  # Benchmark & báo cáo số liệu thật (JSON)
├── models/                      # Mô hình AI (git-ignored): ASR, MT, TTS, llama-bin
├── logs/                        # Log runtime (git-ignored)
└── .ai-ops/                     # Control Plane: STATE, Work Orders, ADR, Contracts, Reports
```

---

## 6. Dành cho lập trình viên

```powershell
# --- Python: unit/integration tests ---
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml -q --tb=short

# --- Python: lint ---
D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend D:\BTL\tests

# --- C#: build Release nghiêm ngặt + test ---
Set-Location D:\BTL\web
dotnet build D:\BTL\web\V2VInterpreter.sln --configuration Release -warnaserror --nologo
dotnet test D:\BTL\web\V2VInterpreter.sln --configuration Release --no-build --verbosity minimal --nologo

# --- Chạy thủ công 2 tầng (tương đương launcher) ---
D:\BTL\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir D:\BTL\backend --host 127.0.0.1 --port 8001
dotnet D:\BTL\web\V2VInterpreter.Web\bin\Release\net8.0\V2VInterpreter.Web.dll --urls "http://localhost:5000"
```

Biến môi trường hữu ích:

| Biến | Ý nghĩa | Mặc định |
|---|---|---|
| `Sidecar__BaseUrl` | Địa chỉ Sidecar mà Web gọi | `http://127.0.0.1:8001` |
| `V2V_VRAM_BUDGET_MB` | Trần VRAM cho telemetry (≤ 4800) | `4800` |
| `V2V_WEB_ORIGIN` | Origin được CORS tin cậy | `http://localhost:5000` |

**Nguyên tắc bắt buộc:** không cài `onnxruntime-gpu` / `llama-cpp-python`; mọi lệnh Python dùng `D:\BTL\.venv\Scripts\python.exe` (3.12.10); mọi lệnh `dotnet` chạy trong `D:\BTL\web` (SDK `8.0.428`); VAD + TTS luôn CPU (`0 MB` VRAM).

---

## 7. Trạng thái dự án

`v1.7-turbo-diarization-world` — Phase 13 (`ADR-012`, hoàn tất 40/40 tasks): **10 ngôn ngữ thế giới** (`vi/en/zh/ja/ko/fr/de/es/it/ru`, 90 cặp dịch) + **26 giọng CPU `0 MB` VRAM** nạp lười (`scripts/setup_world_models.ps1`); **cắt câu thông minh** bằng valley năng lượng + seam `96 ms` + tách đa câu bảo vệ viết tắt; **phân biệt người nói & tách giọng nói đè 100% CPU (`0.00 MB` VRAM delta)** với `pyannote-segmentation-3-0` + `3D-Speaker` + STFT Wiener `focusDominant`, thẻ màu người nói / chip `Nói song song` / ghim 1 chạm trên Web Cockpit C# `.NET 8.0`; đo thật pin `gpu_battery` (`P13-T02`): Processing TTFA **p50 443.91 ms / p95 871.24 ms**, Perceived **p50 459.81 / p95 1058.91 ms**, Peak VRAM **2028.5 MB**, **12/12 gates PASS**; `P13-T03`: `0.00 MB` VRAM delta, `pyannote` ấm **43.04 ms**, clustering **8/8 = 100%**, tách đè `0.8205 → 0.8741` (target) / `0.7379 → 0.5160` (interferer); bộ kiểm thử **213 xUnit + 1109 pytest (+21 subtests)** PASS, live `start_interpreter.bat -SmokeTest` PASS, `0` zombie. Lịch sử `v1.6-studio-flow` — Phase 12 (`ADR-011`): phụ đề **Văn bản liền mạch** kiểu gõ bàn phím + toggle **Dạng thẻ chi tiết** + **Hiện bản gốc**, dropdown **Giọng đọc bản dịch** 13 giọng Studio CPU `0 MB` VRAM (`GET /api/tts/voices`, `ttsVoiceId` hot-switch), và lớp cabin precision Python (`ADR-011`: zero over-gluing, chống lặp câu cũ, sửa câu gián tiếp, nén từ vựng phát âm VI/EN/ZH); đo thật pin `gpu_battery`: Processing TTFA **p50 474.24 ms / p95 990.24 ms**, Perceived **p50 534.46 / p95 1408.74 ms**, Peak VRAM **1918.05 MB**, **12/12 gates PASS**. Lịch sử `v1.5-cabin-interpreter` — Phase 11 (`ADR-010`): `backend/app/pipeline/discourse.py` (lược từ đệm, `DiscourseStateTracker`, keo liên kết + bẻ lái không xin lỗi), Prosodic Suspension trong `prosody.py`/`tts.py` (`,` cho VITS, nghỉ `75 ms` sàn `50 ms`, fade `4 ms`, giữ thanh điệu VI/ZH), phối hợp trong `pipeline_orchestrator.py`, câu chỉ dẫn dịch tuyến tính trong `STATIC_SYSTEM_PROMPT`. Lịch sử `v1.4-elastic-edge` — Phase 10 (`ADR-009`): `compute_tier` 3 tầng `gpu_ac`/`gpu_battery`/`cpu_edge`, `PowerProfileWatcher` hot-swap ASR giữa phiên (`<= 2.0 s`, hysteresis `5.0 s`), Q8_0 KV cache + Flash Attention + P-core threads, và `cpu_edge` `0 MB` VRAM qua `V2V_DEVICE_PREFERENCE=cpu`. Lịch sử `v1.3-semantic-prosody` — Phase 9 (`ADR-008`): $F_0$ Rising-Pitch Detector + Interrogative/Incomplete Classifier + Dynamic-EVS `SemanticFragmentCoalescer` (giữ tối đa `750 ms`, câu trọn nghĩa `0 ms`) + Modality/Polarity preservation trong `STATIC_SYSTEM_PROMPT` + `ensure_question_punctuation` + ToBI Boundary Pauses `120 / 260 / 320 ms` (sàn `80 / 180 / 220 ms`) (`P9-T01`). Lịch sử `v1.2-subsecond-complete` — Phase 8 (`ADR-006`): Native Multi-Turn HY-MT + Non-Speech Shield + Rolling ASR Context (`P8-T01`), Iron Law đọc trọn 100% câu + TTS Dead-Air Trimming + True Linear WSOLA `1.0x → 1.55x` + Dual-Signal Speaking-Rate Controller (`P8-T02`). Báo cáo kiểm chứng: `benchmarks/continuous_realtime_report.json`. Quy trình điều phối & biên bản kiểm duyệt nằm trong `.ai-ops/` (`STATE.json`, `PROGRESS_LOG.md`, `reports/`, `reviews/`).
