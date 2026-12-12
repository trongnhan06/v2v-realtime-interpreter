# Audit Review: P1-T02

- **Task ID:** `P1-T02`
- **Attempt Audited:** `1`
- **Auditor:** Gemini Neon (Technical Director)
- **Timestamp:** `2026-12-12 15:46`
- **VERDICT:** **`APPROVED`**

---

## 1. Audit Summary

GLM-5.4 delivered a rigorous, transparent, scientifically airtight empirical ASR benchmark on the real RTX 3050 6GB GPU with strict subprocess isolation, NVML verification, and 110 passing tests.

### Verified Empirical Results (`benchmarks/asr_benchmark.json`)
1. **Candidate A — `faster-whisper large-v3-turbo INT8` (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`):**
   - **VRAM:** `delta = 1338.53 MB` (`peak = 1481.53 MB / 6144 MB`), comfortably **PASSES** the `≤ 1700 MB` ASR VRAM ceiling. GPU cleanly returned to `143.0 MB` baseline after worker exit.
   - **Accuracy (24 Golden Clips):** `EN WER = 2.70%`, `ZH CER = 2.23%`, `VI WER = 9.51%` (mostly digit-vs-word formatting like `99%` vs `99 phần trăm`; 16/24 exact matches, only 3 genuine lexical errors across 24 clips).
   - **Live Glossary Biasing:** Technical term hit rate improved **`83.33% → 100.00%`** (`5/6 → 6/6`, fixing `API Getaway → API gateway`) at only `+2–13 ms` latency cost.
   - **Latency (Standard `int8`, `beam_size=1`, default multi-temp fallback):** Clause-commit `p50/p95 = 388.44 / 422.00 ms` (short clauses `372.90 / 408.37 ms`); LocalAgreement-2 tail-commit `p50/p95 = 392.85 / 428.99 ms`; `82.48%` of tokens already stable before final step; `mean RTF = 0.1077`.
   - **Hallucination Stress (`stress_01`..`stress_05`):** `5/5` no-speech clips emitted `"Thank you."` with `no_speech_prob = 0.0`, and keyboard clicks triggered multi-temperature fallback (`2781 ms`).
2. **Candidate B — `Qwen3-ASR-0.6B` (`skipped_incompatible`):**
   - Verified via 3 concrete blockers: streaming requires `vLLM` (0 Windows wheels on PyPI); PyPI Windows `torch` cp312 wheel is CPU-only; `qwen-asr==0.0.6` downgrades `huggingface-hub` (`2.7.0 → 0.36.2`) and `tokenizers` (`0.23.3 → 0.22.2`). `.venv` remained 100% untouched.
3. **Tests & Linting (Independently Re-Verified):**
   - `pytest -c backend/pyproject.toml tests/test_bench_asr.py -q` → **110 passed in 4.11s** (284 total PASS; `onnxruntime` CPU-only & `pip check` clean).
   - `ruff check` → **All checks passed!**.
   - Strict Scope Lock & append-only `PROGRESS_LOG.md` verified.

---

## 2. Technical Director Decisions on Findings in Report §6

1. **Candidate B (`Qwen3-ASR-0.6B`) Eliminated:** Permanently ruled out for Windows localhost deployment (no Windows vLLM streaming wheel & dependency conflicts). **`faster-whisper large-v3-turbo`** is the winning ASR architecture.
2. **Addressing the `388–393 ms` ASR Decode Latency (Action for `P1-T05`):**
   - The nearly constant `~370–415 ms` decode time across 2.5 s–6.1 s clips stems from Whisper's fixed 30 s Mel encoder running in `compute_type="int8"` (plus default multi-temperature fallback & timestamps).
   - In **`P1-T05`** (Joint Co-Residency & Latency Proof), we will empirically test `compute_type="int8_float16"` and `"float16"` (leveraging RTX 3050 Ampere FP16 Tensor Cores) + `temperature=0.0` + `without_timestamps=True` + **early partial dispatch to MT** (leveraging the proven `82.5%` pre-final token stability!) to bring ASR contribution cleanly inside the `< 1000 ms` E2E TTFA budget while keeping total system Peak VRAM `≤ 4.80 GB`.
3. **Mandatory Hallucination & Latency Guardrails for Phase 3 (`P3-T01` / `P3-T02`):**
   - CPU Silero VAD v5 gating BEFORE ASR is non-negotiable (blocks `5/5` no-speech phantom triggers).
   - Always pass `temperature=0.0` (disable temperature fallback retries) in production ASR to eliminate multi-second spikes on background noise.
   - Number normalization is NOT needed before MT (modern MT models translate `"99%"` and `"20%"` naturally and accurately!).

---

## 3. Next Action
- Execute Save Point `savepoint/P1-T02` and push to GitHub `origin`.
- Issue Work Order `P1-T03` (MT Benchmark: `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF` on isolated `llama-server.exe` with KV Prompt Cache across all 6 VI↔EN↔ZH directions; Recommended GLM-5.4 Effort: **`High`**).
- Remind user to open a fresh ZCode chat tab (2 tasks completed since last milestone: `P1-T01` & `P1-T02`).
