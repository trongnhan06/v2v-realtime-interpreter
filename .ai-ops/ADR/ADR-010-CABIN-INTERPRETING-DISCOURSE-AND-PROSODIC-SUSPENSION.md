# ADR-010: Simultaneous Cabin-Interpreting Discourse Engine & Prosodic Suspension (`v1.5-cabin-interpreter`)

- **Status:** Accepted
- **Date:** 2026-12-15
- **Author:** Gemini Neon (Technical Director & Orchestrator)
- **Extends:** `ADR-004`, `ADR-006`, `ADR-008`, `ADR-009`

---

## 1. Context & Problem Statement

Following `v1.4-elastic-edge` (`33/33` DONE), real-world English/Vietnamese/Chinese speech testing confirmed high ASR accuracy and sub-second latency, while exposing three **discourse-level simultaneous interpreting gaps** that separate a literal chunk translator from a senior conference cabin interpreter:

1. **Loss of Cohesion across 2–3 s VAD cuts:** Complex sentences (relative clauses, participial modifiers, parallel clauses) split by VAD (`2.08 s` ceiling) lose their syntactic glue and read as choppy, disconnected mini-sentences.
2. **Lack of Structural Anticipation & Seamless Pivoting:** Without cross-chunk expectation tracking (Chernov, 2004; Jörg, 1997; Setton & Dawrant, 2016), correlative pairs (`Not only... → but also...`, `Although... → however...`, `If... → then...`), heavy left-branching subjects (`The committee, which... → decided...`), and late contrasts/negations (`...is a complete myth`) break coherence when split across chunks.
3. **Premature Falling Intonation ("Hạ giọng sớm"):** In `v1.4`, `compute_boundary_pause_ms()` treated every `item.clause.is_final` (last MT clause of a *VAD chunk*) as a completed sentence (`260 ms` pause + `12 ms` fade-out + `.` falling intonation in Piper VITS), tricking the listener's brain into thinking the thought was finished right before the continuation arrived.

---

## 2. Scientific & Late-2026 Model Evaluation

### 2.1 Why Neuro-Symbolic Architecture over Replacing `HY-MT1.5-1.8B`
- Late-2026 local GGUF model audit (`HY-MT1.5-1.8B` vs `TranslateGemma-4B` vs `Seed-X-7B` vs `Qwen3-1.7B/3.5`):
  - **`HY-MT1.5-1.8B-Q4_K_M` (`1.13 GB`, `~24 ms` warm TTFT, `q8_0` KV cache)** remains the optimal edge translation engine for `VI ↔ EN ↔ ZH` under `2 GB` VRAM, `30 W` battery, and `0 MB` VRAM `cpu_edge`. Larger `4B–7B` models fail RTX 3050 co-residency or battery latency SLAs (`P1-T03`).
  - However, a `1.8B` specialized translation model **cannot** safely execute verbose multi-paragraph meta-instructions without leaking prompt prose (`P8-T01`).
- **Solution — Neuro-Symbolic Simultaneous Interpreter (`0 MB` extra VRAM, `< 1 ms` CPU):**
  - Keep `HY-MT1.5-1.8B-Q4_K_M` with a **compact, byte-stable `STATIC_SYSTEM_PROMPT`** (preserving `100%` KV cache hits) + native multi-turn context.
  - Place **Anticipation, Cohesion, Pivoting, Disfluency Compression, and Continuation-vs-Terminal Prosody** in a deterministic, pure-Python/NumPy symbolic layer (`backend/app/pipeline/discourse.py` + `prosody.py` + `tts.py`)!

### 2.2 Feasibility & Design of the 5 User Techniques + 3 Expert Supplements

| # | Technique (Interpreting Science) | Feasibility | Production Implementation (`ADR-010`) |
| :---: | :--- | :---: | :--- |
| **1** | **Salami + Cohesive Glue** (*Jones; Setton & Dawrant*) | **High (95%)** | `DiscourseStateTracker` tracks open unfinished utterances (`max_duration` cut, dangling modifier/conjunction, heavy subject without verb). When the continuation chunk arrives, `apply_discourse_bridge()` prepends a concise, natural, target-language cohesive bridge (`"và trên cơ sở đó, "`, `"đồng thời, "`, `"và từ đó, "`, `"and therefore, "`, `"同时，"`) ONLY if the MT output does not already open with a connective. |
| **2** | **Structural Anticipation Tracker** (*Chernov 2004; Jörg 1997; Liontou 2012*) | **High (90%)** | Deterministic frame tracker for EN/VI/ZH correlatives (`not only → but also`, `although/though/while → contrast`, `either → or`, `neither → nor`, `if/unless → consequence`, `on the one hand → on the other hand`) plus `heavy_subject` (`The committee, which...` / long pre-verbal NP). Satisfies expectations when the partner arrives and guides cohesive bridging. |
| **3** | **Linearity & Selective Neutral Opening** (*Setton 1999; Gile 2009*) | **Med-High (80%)** | **Guarded against filler bloat:** Never inject verbose stalling phrases on short/normal sentences (which would inflate TTS duration and break `< 1.0 s`). Instead: (a) add a crisp 1-sentence **linear spoken-order** directive to `STATIC_SYSTEM_PROMPT`; (b) on `heavy_subject` cut fragments (`>= 6` words, no finite verb, `max_duration`), keep the output syntactically open (comma `,` instead of `.`) so the continuation attaches linearly without inversion. |
| **4** | **Seamless Pivoting / Self-Repair** (*Cabin Self-Correction without "Sorry"*) | **High (85%)** | Detect late contrast/negation/refutation triggers (`however`, `but`, `actually`, `in fact`, `is a myth`, `contrary to`, `not at all`, `nhưng thực tế`, `tuy nhiên`, `hoàn toàn không phải`, `但是`, `实际上`, `恰恰相反`) immediately following an affirmative open/recent turn. Prepend a crisp, zero-apology pivot cue (`"tuy nhiên, thực tế là "`, `"however, in reality, "`, `"不过实际上，"`) when MT lacks an explicit pivot; NEVER output apology phrases. |
| **5** | **Prosodic Suspension ("Treo giọng")** (*ToBI `H-` Continuation vs `L-L%` Terminal*) | **Very High (95%)** | **Two-Layer Tonal-Safe Suspension:**<br>• **Layer A (VITS Punctuation Conditioning):** When `is_continuation_open=True`, replace premature terminal `.`/`。` with continuation comma `,`/`，` before feeding Piper VITS/eSpeak-ng so VITS natively predicts a non-final continuation contour instead of terminal falling pitch!<br>• **Layer B (Acoustic Envelope & Dual Pause Hierarchy):** Replace `260 ms` full-stop pause with **`75 ms` continuation breath** (floor `50 ms`), shorten tail fade-out from `12 ms` → **`4 ms`** (preventing energy drop-off), and apply a subtle **`+4%` (~0.7 semitone) continuation sustain ONLY for non-tonal `en`** — **NEVER shifting pitch on tonal `vi`/`zh`** so lexical tones (`sắc`/`huyền`/`hỏi`/`ngã`/`nặng`, Mandarin Tones 1–4) stay 100% pure! |
| **6** | **Expert Supplement 1 — Spoken Disfluency Compression** (*Gile 2009; Sunnari 1995*) | **Very High (98%)** | `clean_spoken_disfluencies()` strips hesitation fillers (`um`, `uh`, `er`, `ah`, `ờm`, `ừm`, `那个那个`) and immediate word stutters (`"we we need"` → `"we need"`) BEFORE MT, cutting MT tokens & TTS duration while sounding crisp and authoritative. |
| **7** | **Expert Supplement 2 — Cross-Chunk Entity/Pronoun Coreference Continuity** (*InfiniSST*, ACL 2025) | **High (90%)** | When `is_continuation=True`, preserve 1-turn native multi-turn context EVEN for short `<= 3`-word predicate continuations (while retaining the exact-duplicate ASR echo guard), preventing lost pronouns (`"they"`/`"it"`/`"họ"`) across Salami cuts. |
| **8** | **Expert Supplement 3 — Semantic Sentence-End vs VAD-Chunk-End Separation** | **Very High (100%)** | Decouple `is_vad_chunk_final` from `is_semantic_sentence_end` inside `PipelineOrchestrator._tts_loop`: only completed semantic thoughts receive `260/320 ms` ToBI Break Index 4 pauses and terminal intonation; open mid-sentence chunks receive Prosodic Suspension (`75 ms` breath + `,` conditioning). |

---

## 3. Hard Guardrails (Zero Regression!)

- **VRAM:** `0 MB` extra VRAM (`Peak VRAM <= 1950 MB` on `gpu_battery`, `0.00 MB` on `cpu_edge`).
- **Latency & Charger-Free Policy (`ADR-009`):** `12/12` strict continuous gates MUST pass on `gpu_battery` (`V2V_POWER_PROFILE=battery`, ZERO charger needed: Processing TTFA `< 600 / < 1000 ms`, Perceived Lag `p50 <= 950 / p95 <= 1500 ms`, `shed_events == 0`, `0` continuation drops).
- **Zero Prompt Leakage & Zero Hallucinations:** Byte-stable `STATIC_SYSTEM_PROMPT` (`cache_hit=True`), `0/6` prompt leaks, `6/6` live RTX 3050 questions preserved, `0` tonal false questions, `0` lone-punctuation chunks, `0` zombies.
- **Frozen Wire Contract:** `web/` (.NET 8.0) and `sidecar_contract.md` stay 100% unchanged (`155/155` xUnit PASS).
