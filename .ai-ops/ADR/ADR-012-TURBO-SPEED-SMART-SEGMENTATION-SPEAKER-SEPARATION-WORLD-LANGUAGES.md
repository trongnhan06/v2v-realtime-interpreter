# ADR-012: Turbo Translation Acceleration, High-Precision Sentence Segmentation, CPU Multi-Speaker Diarization & Overlap Separation, and 10-Language World Expansion (`v1.7-turbo-diarization-world`)

- **Date:** `2026-12-29`
- **Author:** Gemini Neon (Technical Director & Orchestrator)
- **Status:** Accepted — Supersedes language-only restriction in `CONSTITUTION.md §1.3` (additive expansion from 3 to 10 world languages) while preserving 100% of `ADR-002`..`ADR-011` and `feat/teacher-feedback` (`STABLE_2_3S`, manual TTS speed lock, domain glossaries, CPU mic noise suppression)
- **Active Branch:** `feat/teacher-feedback` (base HEAD `17f3715`)

---

## 1. Context & User Request

Following the completion of `v1.6-studio-flow` (`36/36` tasks) and the `feat/teacher-feedback` field upgrades (`STABLE_2_3S`, manual speed lock, domain glossaries, CPU mic noise suppression), the user requested four high-impact production upgrades:
1. **Faster translation speed** (lower end-to-end TTFA across ASR, MT, and TTS without sacrificing meaning or breaking `STABLE_2_3S`).
2. **Higher sentence segmentation accuracy** (eliminating mid-word cuts like `"for most r.."` / `"requests."`, dangling connector timeouts like `"failed because"` + `"Because..."`, and multi-sentence run-ons observed in `benchmarks/continuous_realtime_report.json`).
3. **Multi-speaker voice separation when multiple people speak in parallel** (diarization + mid-turn interruption splitting + simultaneous overlap isolation, strictly within the RTX 3050 6 GB `<= 4.80 GB` VRAM ceiling).
4. **Expansion to major world languages** beyond `vi` / `en` / `zh`.

---

## 2. Architectural Decisions (Backed by Empirical Codebase & Hardware Audit)

### 2.1. Pillar 1 — Turbo Translation Acceleration (Target `ULTRA_FAST` TTFA `p50 < 400 ms / p95 < 850 ms`)
Empirical audit of `benchmarks/continuous_realtime_report.json` (`p50 474.24 ms / p95 990.24 ms`) and `backend/app/` identified five concrete latency bottlenecks:
1. **ASR token ceiling & partial contention:** `FasterWhisperBackend` fixed `max_new_tokens=96` regardless of audio length, and on AC power `partial` decodes could occupy the single GPU lock right before a `final` arrived.
   - **Fix:** Scale `max_new_tokens` dynamically to audio duration (`clamp(ceil(duration_s * 16), 24, 96)`), and add **zero-stall partial throttling** in `PipelineOrchestrator` (skip queueing/decoding a partial whenever a final is waiting, when the active VAD segment is already past `soft_commit_min_frames`, or when recent ASR latency exceeded `220 ms` in `ULTRA_FAST`).
2. **MT sampling & first-clause latency:** `LlamaMtClient` used `temperature=0.1` even in `ULTRA_FAST`, `llama-server` lacked explicit `--batch-size 512 --ubatch-size 256` and startup KV-cache prefill, and `StreamingClauseChunker` held `6 words / 10 CJK chars` before releasing Clause 0.
   - **Fix:** Enable **greedy decoding (`temperature=0.0`)** in `ULTRA_FAST`, add `--batch-size 512 --ubatch-size 256`, use persistent keep-alive `httpx.Limits`, prewarm `STATIC_SYSTEM_PROMPT` KV cache during `_preload_models` (in parallel with ASR & TTS loading!), and tighten `ULTRA_FAST` first-clause release to **`4 words / 7 CJK chars`** (guarded so dangling particles/articles/question tails are never orphaned).
3. **CPU TTS thread under-utilization:** `main.py` capped Piper/Kokoro at `min(4, p_cores)` despite Intel i7-13620H having **6 physical P-cores**.
   - **Fix:** Raise CPU TTS thread budget to `min(6, p_cores)` (keeps `0.00 MB` VRAM and drops Piper TTFA ~20–30%).
4. **Zero-overhead concurrency for Diarization:** Run CPU speaker embedding extraction **concurrently** with GPU Whisper ASR (`asyncio.gather` / worker thread) in `diarize` mode so speaker ID adds **`~0 ms`** to TTFA.

### 2.2. Pillar 2 — High-Precision Acoustic + Semantic Sentence Segmentation
Empirical defects observed in `continuous_realtime_report.json`:
- `utt-15`/`utt-16`: `"with latency under 1 second for most r.."` + `"requests."` (blind `max_duration` cut mid-syllable).
- `utt-11`/`utt-12`: `"Last night's production deployment failed because"` + `"Because the Kubernetes cluster ran out of memory."` (dangling conjunction duplicated across seam).
- `utt-38`: Vietnamese YouTube phantom `"Hãy subscribe cho kênh Ghiền Mì Gõ..."` bypassed Layer-4 blacklist.

**Architectural Fix:**
1. **Energy-Valley Inter-Word Smart Cut (`backend/app/pipeline/vad.py`):** Instead of hard-cutting blindly at `max_speech_frames`, scan a short trailing valley window (`valley_search_frames = 6` frames = `192 ms` grace/lookback) to split at the minimum RMS / minimum VAD probability dip between words, and carry a **`96 ms` (3-frame) acoustic seam overlap** into the next segment on forced `max_duration` cuts.
2. **Seam Word Deduplicator & Multi-Sentence Splitter (`backend/app/pipeline/prosody.py`, `asr.py`):**
   - Repair truncated seam words (`r..` + `requests.`) and deduplicate repeated seam connectors (`...failed because` + `Because the cluster...`).
   - Split multi-sentence `BALANCED`/`STABLE_2_3S` transcripts on strong terminal punctuation (`.!?。！？`) with abbreviation protection (`Mr.`, `Dr.`, `e.g.`, `v1.6`, `99.9%`, decimals).
   - Expand Layer-4 `HallucinationShield` to block Vietnamese YouTube channel phantoms and world-language Whisper outro phantoms (`ja`, `ko`, `fr`, `de`, `es`, `it`, `ru`).

### 2.3. Pillar 3 — 100% CPU Multi-Speaker Diarization & Simultaneous Overlap Separation (`0.00 MB` VRAM)
**Constraint:** System Peak VRAM MUST stay `<= 4.80 GB` (currently `~1.92–2.74 GB`). Running GPU SepFormer/MossFormer2 would add `1.5–2.0 GB` VRAM and break sub-second latency.
**Verified Local Capability:** `sherpa-onnx==1.13.4` is already installed in `.venv` with native C++ CPU ONNX support for `SpeakerEmbeddingExtractor`, `SpeakerEmbeddingManager`, and Pyannote segmentation.

**Three-Mode CPU Multi-Speaker Engine (`0.00 MB` VRAM):**
- **`SpeakerSeparationMode.OFF` (`"off"`):** Zero overhead, byte-identical legacy single-stream behavior.
- **`SpeakerSeparationMode.DIARIZE` (`"diarize"`):**
  - Uses `sherpa-onnx-pyannote-segmentation-3-0/model.onnx` (`CPUExecutionProvider`, ~6 MB, ~15–25 ms per 2–4 s segment) to detect per-frame multi-speaker activity, speaker-change boundaries, and simultaneous overlap ratio (`isOverlappingSpeech`).
  - Uses `3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx` via `sherpa_onnx.SpeakerEmbeddingExtractor` (`CPUExecutionProvider`, ~25 MB, ~18–35 ms) with online cosine-similarity + EMA centroid clustering (`spk-1`, `spk-2`, ..., `spk-8`) running **in parallel with GPU ASR**.
  - When a single VAD segment contains an abrupt mid-chunk speaker interruption (2 non-overlapping turns inside one segment), splits the audio at the Pyannote speaker-change timestamp and transcribes both turns cleanly with separate `speakerId` / `speakerLabel`.
- **`SpeakerSeparationMode.FOCUS_DOMINANT` (`"focusDominant"`):**
  - When simultaneous overlapped speech is detected (`overlap_ratio >= 0.15`), runs a pure-CPU (`0 MB` VRAM) **Spectral-Envelope & Pitch-Harmonic Dominant-Speaker Wiener Separator** (`backend/app/audio/speaker_separation.py`) anchored by each speaker's non-overlapped spectral profile (or instantaneous dominant harmonic voice) to isolate the primary (or user-pinned `focusedSpeakerId`) voice before Whisper ASR, preventing garbled crosstalk transcripts while tagging `isOverlappingSpeech: true`.
- **UI & Export:** Color-coded speaker badges (`Người nói 1`, `Người nói 2`, ...) + `Nói song song` indicator + automatic paragraph break on speaker change in `Văn bản liền mạch` + speaker attribution in `.MD`/`.TXT`/`.SRT` exports.

### 2.4. Pillar 4 — 10 Global World Languages (`0.00 MB` Extra GPU VRAM)
`faster-whisper` (99 languages) and `HY-MT1.5-1.8B-Q4_K_M.gguf` (33 core languages) already reside on disk with **zero additional VRAM**. We expand `LanguageCode` from 3 to **10 major world languages** (covering all 4 teacher-requested languages `fr/it/ru/ko` plus `ja/de/es` and existing `vi/en/zh`, yielding **90 directed pairs**):

| Code | Language | ASR + MT | Fast CPU TTS (`0 MB` VRAM, Lazy-Loaded) | Studio CPU TTS (`0 MB` VRAM) |
|---|---|---|---|---|
| `vi` | Tiếng Việt | Ready | Piper `vi_VN-vais1000-medium` | 6 VieNeu 24 kHz presets |
| `en` | Tiếng Anh | Ready | Piper `en_US-lessac-medium` | Kokoro `af_heart` (3), `am_michael` (16) |
| `zh` | Tiếng Trung | Ready | Piper `zh_CN-huayan-medium` | Kokoro `zf_xiaobei` (45), `zm_yunxi` (50) |
| `ja` | Tiếng Nhật | Ready | Kokoro `jf_alpha` (37) / `jm_kumo` (41) *(on disk)* | Kokoro `jf_alpha` / `jm_kumo` |
| `ko` | Tiếng Hàn | Ready | `sherpa-onnx` VITS `ko` (`vits-mms-kor` / Piper-VITS) | — |
| `fr` | Tiếng Pháp | Ready | Piper `fr_FR-siwis-medium` | Kokoro `ff_siwis` (30) *(on disk)* |
| `de` | Tiếng Đức | Ready | Piper `de_DE-thorsten-medium` | — |
| `es` | Tiếng Tây Ban Nha | Ready | Piper `es_ES-davefx-medium` | Kokoro `ef_dora` (28), `em_alex` (29) *(on disk)* |
| `it` | Tiếng Ý | Ready | Piper `it_IT-paola-medium` | Kokoro `if_sara` (35), `im_nicola` (36) *(on disk)* |
| `ru` | Tiếng Nga | Ready | Piper `ru_RU-irina-medium` | — |

*(Note: Also fixes the `tts.py` Kokoro speaker-ID mismatch found during model metadata inspection: `am_michael=16` instead of `15`, `zf_xiaobei=45` instead of `46`. Non-core TTS voices lazy-load on demand and degrade gracefully to subtitle-only mode with clear status if an optional voice pack has not been downloaded yet. Rising-$F_0$ intonation detection stays strictly restricted to non-tonal languages `en/fr/de/es/it/ru/ko`, never `vi/zh/ja`.)*

---

## 3. Phase 13 Execution Plan (4 Micro-Tasks)

| Task ID | Scope | Complexity |
|---|---|---|
| `P13-T01` | Contract v1.5 (Python + C#), `scripts/setup_world_models.ps1`, & Turbo Speed Upgrade (ASR/MT/TTS/Preload) | `Standard` |
| `P13-T02` | High-Precision Acoustic+Semantic Sentence Segmentation & 10-Language Pipeline Engine (`vad`, `asr`, `prosody`, `context`, `discourse`, `mt_client`, `tts`) | `Deep-Focus` |
| `P13-T03` | 100% CPU Multi-Speaker Diarization (`pyannote` + `3D-Speaker`) & Overlapped Speech Separation + Orchestrator/Exporter Wiring | `Deep-Focus` |
| `P13-T04` | C# `.NET 8.0` Blazor Cockpit (10 Languages, Speaker Badges, Overlap Isolation, Focus Speaker) + Full E2E Regression & `milestone/v1.7-turbo-diarization-world` | `Standard` |
