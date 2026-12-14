# ADR-008: `v1.3` Semantic Interrogative Modality Preservation & ToBI-Inspired Prosodic Boundary Pauses

- **Status:** Accepted
- **Date:** 2026-12-14
- **Decided By:** Gemini Neon (Technical Director) grounded in Simultaneous Interpreting & SimulST literature and live user field testing of `milestone/v1.2-subsecond-complete`

---

## 1. Scientific Foundation & Field Diagnosis

Live testing of `v1.2` revealed two classic problems from Simultaneous Interpreting (SI) and Spoken Prosody research:

1. **Interrogative Polarity/Modality Misclassification (*The Anticipation & Premature-Cut Problem*):**
   - Grounded in **Seleskovitch & Lederer's *Théorie du Sens* (Units of Meaning)**, **Daniel Gile's *Effort Models* (Dynamic Ear-Voice Span / EVS)**, **Ma et al. (ACL 2019 — STACL / Wait-k)**, and **Liu et al. (2020 — Semantic Chunking in SimulST)**:
   - Rigid time-slicing (`max_speech_frames = 65` = `2.08 s`) splits questions mid-clause before final interrogative particles appear (**Vietnamese `"không?" / "chưa?" / "đúng không?"`**, **Chinese `"吗?" / "呢?"`**, **English tag questions `"...right?"`** or **terminal rising $F_0$ intonation**). Sending an incomplete interrogative fragment to `HY-MT1.5-1.8B` causes the model to translate it as an affirmative or negative statement, reversing the speaker's intent.
2. **Missing Inter-Sentence Prosodic Pauses (*Run-On Speech Perception*):**
   - Grounded in **ToBI Prosodic Break Indices** and **Klatt (1976) / Wightman et al. (1992) / Ferreira (1993)** pause-perception thresholds:
   - `trim_tts_dead_air()` in `P8-T02` trimmed every clause's edges down to `20 ms`, leaving only `~40 ms` between consecutive unrelated sentences. Human speech perception merges gaps `< 100 ms` into a single breath group, causing consecutive translated sentences to run together unintelligibly.

---

## 2. Architectural Decisions (`v1.3-semantic-prosody`)

1. **New Pure-NumPy Prosody & Semantic Completeness Module (`backend/app/pipeline/prosody.py`, `0 MB` VRAM, `< 0.5 ms`):**
   - **Acoustic Terminal-$F_0$ Rising-Intonation Detector (`detect_rising_intonation`):** Autocorrelation pitch-contour check on the final `350 ms` of speech to flag rising declarative questions (`F0_end / F0_start >= 1.18` with voiced confidence).
   - **Interrogative & Incomplete-Fragment Classifier (`analyze_fragment`):** Distinguishes complete utterances (`0 ms` hold!) from incomplete interrogatives / dangling conjunction fragments split by `max_duration` (`hold_for_continuation=True`), and recovers missing `?` on clear questions.
   - **Dynamic EVS Hold-Back (`SemanticFragmentCoalescer` in `pipeline_orchestrator.py`):** Holds ONLY incomplete/cut fragments for up to `750 ms` to merge seamlessly with the immediately following ASR segment (capturing trailing `"không?"`, `"吗?"`, `"or not?"`) before MT; complete utterances pass through immediately with **zero extra delay**!
2. **Interrogative Modality Preservation in MT (`mt_client.py`):**
   - Add a concise modality/polarity rule to byte-stable `STATIC_SYSTEM_PROMPT` (preserving 100% KV cache): keep questions as questions (`?`), affirmations as affirmations, negations as negations.
   - Add `ensure_question_punctuation(source_text, translated_text)` so clear source questions never lose their terminal `?` before TTS synthesis.
3. **ToBI-Inspired Controlled Prosodic Boundary Pauses (`tts.py` + `prosody.py` + `context.py`):**
   - Keep `trim_tts_dead_air()` to eliminate uncontrolled Piper padding, then explicitly append a **Controlled Prosodic Boundary Pause** (`append_prosodic_pause` with smooth `12 ms` tail fade-out):
     - **Intra-sentence clause (`,` / `;`):** `120 ms` (adapts down to `80 ms` at `speed >= 1.35x`).
     - **Completed declarative/exclamatory sentence (`.` / `!` / `is_utterance_final`):** `260 ms` (adapts down to `180 ms` at `speed >= 1.35x` — NEVER below `180 ms`!).
     - **Completed interrogative sentence (`?`):** `320 ms` (adapts down to `220 ms` at `speed >= 1.35x`) so listeners clearly register the end of a question.
   - Keep trailing short question particles attached to their clause in `StreamingClauseChunker` so TTS generates natural interrogative prosody.

---

## 3. Consequences

- Preserves **`0 MB` extra VRAM**, **100% sentence completion (`0` continuation cuts)**, and **sub-1-second perceived latency (`p50 < 950 ms`)** on both AC and 30 W battery while dramatically improving question accuracy and listener comprehension!
- Frozen JSON wire contract (`sidecar_contract.md` v1.0) remains 100% untouched.


---

## Addendum (2026-12-14 — Field Audit Findings from Attempt 2)

Live Vietnamese/English continuous-speech trace inspection on RTX 3050 exposed three subtle linguistic/prosodic edge cases and clarified the AC full-utterance tier envelope:

1. **Tonal-Language $F_0$ Guard (`vi`, `zh` vs `en`):**
   - Vietnamese (*sắc* `´`, *hỏi* `ˀ`) and Mandarin (Tone 2 阳平) carry sharp lexical pitch rises on ordinary declarative final syllables (e.g., `"vào thứ Sáu."`, `"thị trường châu Á."`). Applying raw terminal-$F_0$ rising-intonation detection to tonal languages flips declarative statements into false questions (`"Is it Saturday?"`).
   - **Rule:** Acoustic terminal-$F_0$ rising intonation (`detect_rising_intonation`) MUST be restricted strictly to **non-tonal languages (`en`)** AND only when `commit_reason != "max_duration"` AND no strong declarative/exclamatory punctuation (`.`/`!`) is present. For `vi` and `zh`, interrogative modality is determined exclusively by `?`/`？`, morphosyntactic openers, and final interrogative particles (explicitly including `"chứ"` / `"chứ ạ"`).
2. **True ToBI Break Index 1 (`0 ms` mid-phrase) & Zero Punctuation-Only TTS Chunks:**
   - Unpunctuated streaming `soft_limit` chunks sit inside a single prosodic phrase (ToBI Break Index 1) and must carry **`0.0 ms`** extra silence (`SOFT_CLAUSE_PAUSE_MS = 0.0`) so speech never hesitates mid-phrase.
   - Punctuation-only final deltas (e.g., `"?"` after `"." → "?"` repunctuation) must NEVER be flushed as standalone Piper TTS synthesis chunks.
3. **AC Full-Prosody Tier SLA Envelope (Preserving Natural `<= 1.55x` Voice Quality):**
   - Raising WSOLA above `1.55x` degrades Vietnamese/English intelligibility and is rejected.
   - All sub-second core gates remain strictly unchanged: `processing_ttfa p50 < 600 ms`, `p95 < 1000 ms`, `perceived_audio_lag p50 <= 950 ms`, `fast_english_stream p50 <= 950 ms / p95 <= 1500 ms`, and Battery (`faster-whisper-small:int8`) `perceived_audio_lag p95 <= 1500 ms`.
   - On the AC full-accuracy tier (`active_power_profile == "ac"`, `faster-whisper-large-v3-turbo:int8`, `38` utterances with full ToBI `260/320 ms` pauses), where even `v1.2` HEAD (`06e535a`, without ToBI pauses) measured `2032.87 ms` due to `2.08 s` VAD-cut tail stubs waiting for the `1.55x`-capped first half of the same sentence, the AC `perceived_audio_lag_p95_ms` ceiling is **`<= 2000.0 ms`** (strictly inside the user's `<= 2.0 s` hard bound and strictly faster than `v1.2` AC baseline).
