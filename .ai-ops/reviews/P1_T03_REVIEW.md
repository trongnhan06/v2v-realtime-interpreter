# Audit Review: P1-T03

- **Task ID:** `P1-T03`
- **Attempt Audited:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Auditor:** Gemini Neon (Technical Director)
- **Timestamp:** `2026-12-13 09:10`
- **VERDICT:** **`APPROVED`**

---

## 1. Audit Summary

DeepSeek V4.1 Flash delivered an exemplary first task on OpenCode: crisp, high-signal, scientifically thorough, and token-efficient (~207-line report, 26 sharp tests passing in 2.48 s, `ruff` 0 errors, zero scope violations).

### Verified Empirical Results (`benchmarks/mt_benchmark.json`)
1. **Candidate A — `tencent/HY-MT1.5-1.8B-GGUF` (`HY-MT1.5-1.8B-Q4_K_M.gguf`, 1.13 GB):**
   - **VRAM:** `peak = 1429.53 MB`, `delta = 1286.53 MB` — **PASSES** `≤ 1800 MB` MT ceiling with `513 MB` margin.
   - **Speed:** `TTFT p50/p95 = 86.7 / 120.3 ms`, `first_phrase p50/p95 = 264.2 / 402.8 ms`, `55.4 tok/s`, **`100%` KV Prompt Cache hit rate** (`mean_cache_n = 49.8` tokens).
   - **Quality & Guardrails:** `mean chrF = 55.24`, **`100%` clean rate** (0 `<think>`, 0 meta leaks), **`100%` Glossary preservation** (`8/8`, `+21 ms` mean overhead).
2. **Candidate B — `mradermacher/translategemma-4b-it-GGUF` (`Q4_K_M`, 2.49 GB):**
   - **VRAM:** `peak = 2835.53 MB`, `delta = 2692.53 MB` — **EXCEEDS** `1800 MB` MT ceiling by `+892 MB`.
   - **Speed:** `TTFT p50/p95 = 224.0 / 266.3 ms`, `first_phrase p50/p95 = 522.0 / 681.2 ms`, `28.0 tok/s`, **`0%` KV prefix cache hit rate**.
   - **Quality:** `mean chrF = 57.17` (+1.93 over HY-MT overall, yet regressed on `vi->en`, `en->zh`, and mistranslated Friday→Thursday in `zh_05->vi`).
3. **Process Isolation & Independent Re-Verification:**
   - Zero residual `llama-server.exe` PIDs; GPU returned cleanly to `143.0 MB` baseline after each candidate.
   - Independently verified: `pytest -c backend/pyproject.toml tests/test_bench_mt.py` → **26 passed in 2.48 s**, `ruff check` → **All checks passed!**, `git status -s` strictly within `Allowed Files`.

---

## 2. Technical Director Decision (For Phase 1 Final Lock-In ADR at `P1-T05`)

1. **Preliminary MT Winner:** **`HY-MT1.5-1.8B (Q4_K_M)`** is the clear winner on RTX 3050 6GB: 2× faster TTFT/first-phrase, 2× higher tok/s, 100% KV prefix caching, and `1.29 GB` delta VRAM (yielding projected ASR + MT co-residency of only **`~2.77 GB` total system VRAM**, > 2.0 GB below our `4.80 GB` ceiling!).
2. **First-Phrase p95 Optimization for `P1-T05`:** HY-MT's `first_phrase p50 = 264 ms` is already strong, while `p95 = 403 ms` was pulled up by Vietnamese subword expansion hitting the 10-word soft boundary. In `P1-T05` & `P3-T04`, lowering Ultra-Fast soft boundary to `6–7 words` (`vi`/`en`) / `10 chars` (`zh`) will pull `first_phrase p95` cleanly under `~280 ms`.

---

## 3. Next Action
- Execute Save Point `savepoint/P1-T03` (`-NoPush`) + GitHub push.
- Issue Work Order `P1-T04` (CPU TTS Benchmark: `VieNeu-TTS` + `sherpa-onnx` VI Piper vs `sherpa-onnx` Kokoro-82M / Piper EN & ZH; 0 MB VRAM enforced; Complexity: **`Standard`**).
