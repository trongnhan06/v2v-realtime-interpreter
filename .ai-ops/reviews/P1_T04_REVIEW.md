# Audit Review: P1-T04

- **Task ID:** `P1-T04`
- **Attempt Audited:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Auditor:** Gemini Neon (Technical Director)
- **Timestamp:** `2026-12-13 10:02`
- **VERDICT:** **`APPROVED`**

---

## 1. Audit Summary

DeepSeek V4.1 Flash delivered an outstanding 100% CPU TTS benchmark (`P1-T04`) across all 6 candidates and all 3 languages (`vi`, `en`, `zh`) with **0.0 MB VRAM delta** on every engine, crisp 172-line reporting, and 18 sharp tests passing in `0.36 s`.

### Verified Empirical Results (`benchmarks/tts_benchmark.json`, `num_threads=4`, CPU-only)
| Candidate | Lang | Short TTFA p50/p95 (ms) | Mean RTF | ΔVRAM (MB) | Valid | 1.2x/1.0x Ratio |
|---|---|---:|---:|---:|---:|---:|
| **`sherpa_piper_vi`** (`vais1000-medium`) | `vi` | **67.4 / 69.4** | **0.030** | **0.0** | 1.00 | 0.946 |
| **`vieneu_tts_vi`** (`v3nano`, 24kHz ONNX) | `vi` | **148.3 / 151.4** | **0.055** | **0.0** | 1.00 | 0.830 |
| **`sherpa_piper_en`** (`lessac-medium`) | `en` | **63.8 / 73.7** | **0.028** | **0.0** | 1.00 | 0.887 |
| **`sherpa_piper_zh`** (`huayan-medium`) | `zh` | **88.4 / 100.6** | **0.031** | **0.0** | 1.00 | 0.939 |
| `sherpa_kokoro_multi_en` (`af_heart`, fp32) | `en` | 526.4 / 554.9 | 0.237 | 0.0 | 1.00 | 0.859 |
| `sherpa_kokoro_multi_zh` (`zf_xiaobei`, fp32) | `zh` | 547.7 / 824.2 | 0.280 | 0.0 | 1.00 | 0.873 |

### Crucial Engineering Discoveries Caught by DeepSeek
1. **`sherpa-onnx` MUST be pinned to `1.13.4`** (`2.0.4` dropped `espeak-ng`, breaking Piper tokenization).
2. **`kokoro-int8` CPU is unoptimized (`RTF > 4`)**, and `kokoro-fp32` misses the short-clause TTFA SLA (`526–548 ms`) — **`sherpa-onnx` Piper (`lessac-medium` EN, `huayan-medium` ZH)** decisively wins EN & ZH at **`64–101 ms` TTFA** and **`0.028–0.031` RTF**!
3. **`VieNeu-TTS v3 Nano` (`vieneu==3.8.7`, ONNX CPU)** runs cleanly with pure wheels, zero PyTorch/CUDA/llama-cpp-python, `0.0 MB VRAM`, `148 ms` TTFA, `0.055` RTF, and crisp 24 kHz natural Vietnamese voice (`Minh Quân`), alongside `sherpa_piper_vi` (`67 ms` TTFA). Both comfortably beat the `180 / 240 ms` TTS SLA!

### Independent Verification
- `pytest -c backend/pyproject.toml tests/test_bench_tts.py` → **18 passed in 0.36 s**.
- `ruff check` → **All checks passed!**.
- `pip check` → `No broken requirements found`.
- `onnxruntime 1.32.0` → `['AzureExecutionProvider', 'CPUExecutionProvider']` (CPU-only verified).
- `git status -s` strictly within `Allowed Files`.

---

## 2. Next Action
- Execute Save Point `savepoint/P1-T04` (`-NoPush`) + GitHub push.
- Issue final Phase 1 Work Order **`P1-T05`** (**`Deep-Focus`**: ASR compute_type tuning `int8` vs `int8_float16` vs `float16` + 4-Engine Joint Co-Residency VRAM Proof `≤ 4.80 GB` + Overlapped E2E TTFA Proof `p50 < 850 ms / p95 < 1000 ms`, comparing `VieNeu v3 Nano` vs `Piper VI`).
- Remind user to type `/new` in OpenCode before starting `P1-T05` (`2` tasks completed on OpenCode: `P1-T03` & `P1-T04`).
