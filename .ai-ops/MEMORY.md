# TECHNICAL MEMORY & WINDOWS/CUDA/WASAPI PITFALLS (`D:\BTL\.ai-ops\MEMORY.md`)

> Maintained by **Gemini Neon**. Read by **GLM-5.4** before every Work Order to avoid repeating known workstation/OS/AI runtime traps.

---

## 1. Workstation Facts & Shell Gotchas (Verified by `P0-T01` Audit)

1. **Verified Hardware & OS (`benchmarks/env_audit.json`):**
   - **OS:** Windows 11 Build `26200` → WASAPI Per-Process Loopback (`>= 20348`) is **SUPPORTED**.
   - **CPU / RAM / Disk:** Intel Core i7-13620H (16 logical cores), `15.71 GB` RAM, `663.08 GB` free on `D:\`.
   - **GPU:** NVIDIA GeForce RTX 3050 6GB Laptop GPU (`6144 MiB`), Driver `610.78`, **CUDA `13.3`** (backward compatible with CUDA 12.x wheels & `llama.cpp` CUDA 12.4 binaries).
   - **Node / npm / Git / winget:** Node `v26.15.0`, npm `11.21.3`, Git `2.56.1`, `winget` `v1.30.320`.
   - **Automation Mode:** Locked to `GUI_RELAY` (no public ZCode CLI; do not touch undocumented internal Electron bundles).
2. **CRITICAL — Python 3.12 Virtual Environment Mandate (No MSVC C++ Compiler):**
   - Default `python` on `PATH` is **Python 3.14.6** (`WindowsApps` alias), which lacks prebuilt Windows wheels for several AI/audio native extensions.
   - **MSVC C++ Build Tools, `cmake`, `ffmpeg`, and `uv` are NOT installed** (VS 2022 Community exists without C++ workload).
   - **Python 3.12** IS already installed (`py -3.12` → `C:\Users\Admin\AppData\Local\Python\pythoncore-3.12-64\python.exe`).
   - **Rule:** ALL backend work MUST run inside `D:\BTL\.venv` created with **Python 3.12** (`D:\BTL\.venv\Scripts\python.exe`), installing prebuilt binary wheels only (avoid source compilation).
3. **`nvidia-smi` Banner Format on Driver 610.78:**
   - Driver `610.78` prints `CUDA UMD Version: 13.3` instead of legacy `CUDA Version: X.Y`. Always parse both formats.
4. **Git Path & Dubious Ownership on `D:\BTL`:**
   - `git.exe` is at `C:\Program Files\Git\cmd\git.exe`.
   - `D:\BTL` ownership (`BUILTIN/Administrators` vs `MSI/Admin`) can trigger `dubious ownership` in restricted shells. `scripts/savepoint.ps1` now passes `-c safe.directory=D:/BTL` on all 9 Git invocations.
5. **Windows PowerShell 5.1 Compatibility:**
   - NEVER use bash chaining (`&&`, `||`) or POSIX commands (`rm -rf`, `grep`, `head`, `tail`, `export`).
   - Use `;` and check `$LASTEXITCODE` / `$?`, use `Remove-Item`, `Select-String`, `$env:VAR = "..."`.
   - Use `pathlib.Path` in all Python code; avoid raw POSIX path strings.
   - In PowerShell 5.1, `Get-Content` defaults to ANSI encoding unless `-Encoding UTF8` is passed; ASCII-escaped JSON (`ensure_ascii=True`) prevents mojibake on `®`/Vietnamese/Chinese chars when printed via PowerShell 5.1.

---

## 2. CUDA, RTX 3050 6GB VRAM & Process Isolation Rules

1. **Strict Process Isolation for `llama-server`:**
   - Never run `llama-cpp-python` (CUDA) in the same Python process as `faster-whisper` (`ctranslate2` CUDA) or `torch` CUDA. Mixed CUDA runtime/cuBLAS DLL versions on Windows frequently trigger `0xC0000005` access violations or DLL load failures.
   - Always run prebuilt `llama-server.exe` (stored in git-ignored `D:\BTL\models\llama-bin\`) as a separate subprocess on `127.0.0.1:8081` with a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) so crash/exit cannot leave zombie GPU processes consuming VRAM.
2. **VRAM Headroom Reality on Windows 11:**
   - Windows 11 DWM + Browser + Zoom/Teams typically consume 0.6–1.1 GB of VRAM on an RTX 3050 6GB. Exceeding **4.80 GB** total system VRAM triggers Windows Shared GPU Memory spilling to system RAM, causing latency to jump from ~300ms to > 4000ms.
   - Keep Silero VAD v5 and ALL TTS engines strictly on CPU (0 MB VRAM) using `onnxruntime` (CPU provider) — never install `onnxruntime-gpu` accidentally and steal VRAM.
3. **Qwen3 Thinking Mode Trap:**
   - If `Qwen3` models are ever evaluated for MT, Thinking Mode (`<think>...</think>`) destroys TTFT. It MUST be explicitly disabled via chat template / `/no_think` / reasoning budget = 0.

---

## 3. Windows Audio (WASAPI / `pycaw` / `sounddevice`) Rules

1. **COM Apartment Threading (`pycaw` & WASAPI):**
   - Any background thread touching `pycaw` or WASAPI MUST call `comtypes.CoInitialize()` at thread entry and `comtypes.CoUninitialize()` at exit; otherwise Windows throws `COMError (-2147221008, CoInitialize has not been called)`.
2. **Auto-Ducking Safety:**
   - Never leave a meeting app permanently muted or ducked if the interpreter crashes or stops. Always record the exact initial volume per PID before ducking, and restore it inside `finally`, `atexit`, signal handlers, and FastAPI lifespan shutdown.
3. **WASAPI Per-Process Loopback:**
   - Requires Windows 10 Build 20348+ / Windows 11 (verified: this machine is Build `26200`). Target process must exist and emit audio; handle target process exit gracefully (emit clean `source_disconnected` event instead of crashing the audio thread).

---

## 4. Whisper / ASR Hallucination Patterns (VI / EN / ZH)

- Low-energy silence, fan noise, or keyboard clicks frequently make Whisper emit phantom YouTube/subtitle phrases:
  - **VI:** `"Cảm ơn các bạn đã xem video"`, `"Hãy đăng ký kênh"`, `"Hẹn gặp lại các bạn"`, `"Subscribe cho kênh"`
  - **EN:** `"Thank you for watching"`, `"Please subscribe"`, `"Subtitles by"`, `"MBC News"`
  - **ZH:** `"谢谢观看"`, `"请不吝点赞"`, `"订阅转发"`, `"字幕由"`, `"优优独播剧场"`
- Always combine VAD speech-ratio gating + RMS gating + logprob/no_speech_prob gating + blocklist + n-gram loop filtering.
