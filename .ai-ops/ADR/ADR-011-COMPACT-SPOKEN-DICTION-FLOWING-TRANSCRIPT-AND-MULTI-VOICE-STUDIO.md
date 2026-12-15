# ADR-011: Compact Spoken Diction, Anti-Replay Continuation, Continuous Typewriter Transcript & Multi-Voice Studio (`v1.6-studio-flow`)

- **Status:** Accepted
- **Date:** 2026-12-15
- **Author:** Gemini Neon (Technical Director & Orchestrator)
- **Extends:** `ADR-002`, `ADR-004`, `ADR-008`, `ADR-009`, `ADR-010`

---

## 1. Context & Real-World Field Findings (`v1.5` Screenshot Diagnosis)

Real user testing on a dense English science talk (*"However, exactly how salt performs / These transformations / is still a mystery."*) revealed four concrete defects and UX needs:

1. **Over-Gluing & Wrong Glue on Syntactic Complements (`discourse.py`):** Prepending bare `"và "` on `salami_additive` turned a direct object (`"These transformations"`) into `"và những sự biến đổi này..."`, adding unwanted syllables and breaking syntax. Wordy 5-syllable bridges (`"và trên cơ sở đó, "`) further bloated spoken TTS duration.
2. **Context-Replay Explosion on Short Continuations (`pipeline_orchestrator.py`):** Passing prior `context_turns` (`preserve_context=True`) on a 4-word continuation (`"is still a mystery?"`) caused `HY-MT1.5-1.8B` to replay the ENTIRE previous two turns (`"Vậy thì, chính xác thì những sự biến đổi này vẫn còn là một bí ẩn?"` — 15 words instead of 4!), doubling TTS lag!
3. **Embedded Indirect WH-Clause Misclassified as Question (`prosody.py`):** `"However, exactly how salt performs"` (an embedded nominal clause without subject-auxiliary inversion) and continuation predicate `"is still a mystery"` were misclassified as questions (`?`).
4. **Wordy Written Register vs Spoken Economy, Disconnected Subtitle Cards, and Single Voice:**
   - Written-style phrases (*"một cách tức thời"*, *"tiến hành xem xét"*, *"liên quan đến việc"*, *"vẫn còn là một"*, *"trì hoãn việc triển khai"*) inflate TTS syllable count by `15–30%`.
   - One card box per 2-second VAD chunk fragments reading flow; the user needs a **continuous typewriter-style flowing paragraph transcript** (default) with optional Card View.
   - Users want selectable, natural **Studio Voices** (we already have **11 VieNeu-TTS v3 Nano 24 kHz Vietnamese studio voices** + **Kokoro-82M multi-lang studio EN/ZH voices** + **3 Ultra-Fast Piper voices** on disk at `0 MB` VRAM!).

---

## 2. Architecture Decisions (`v1.6-studio-flow`)

### 2.1 Zero Over-Gluing, Anti-Replay Continuation & Embedded-WH Guard (`P12-T01`)
1. **Strict High-Value Bridging Only (Zero `"và "` Spam):**
   - **Remove bare `"và "` / `"and "` / `"并且"` prefixing from `salami_additive`!** Normal mid-sentence continuations rely on Prosodic Suspension (`,` + `75 ms` breath) and zero extra syllables.
   - Shorten all high-value bridges to **1–3 crisp syllables**:
     - `salami_relative` (ONLY when a true heavy relative clause `which/who` precedes a finite predicate, NOT on direct objects): VI `"nên "` / EN `"so "` / ZH `"因此"` (skip if verb already flows naturally or starts with a connective).
     - `correlative_but_also`: VI `"mà còn "` / EN `"but also "` / ZH `"而且"`.
     - `correlative_contrast` / `pivot_contrast`: VI `"nhưng "` / EN `"however, "` / ZH `"不过，"`.
     - `pivot_negation`: VI `"nhưng thực tế "` / EN `"actually, "` / ZH `"其实，"`.
2. **Anti-Replay Continuation Guard (`strip_context_replay()` + Short-Continuation Context Policy):**
   - Never pass `context_turns` to `HY-MT1.5-1.8B` on short fragments (`<= 5` Latin words or `<= 16` CJK chars) — prevents the 1.8B model from replaying prior turns!
   - For longer continuations (`>= 6` words) where 1-turn context IS passed, run deterministic `strip_context_replay(translated, previous_translated, target_lang)` to strip any duplicated leading overlap (`>= 3` consecutive words / `>= 6` CJK chars) copied from the previous spoken turn!
3. **Embedded Indirect WH-Clause & Continuation-Predicate Question Guard (`prosody.py`):**
   - In `analyze_fragment`: an English clause with a WH-word (`how`, `what`, `why`, `when`, `where`, `who`, `which`) is a question ONLY when the WH-word is at position `0` (not preceded by `"however"`, `"exactly"`, `"whether"`, `"that"`, `"know"`, `"understand"`) AND not a declarative subject-first clause (`"how salt performs"` has no auxiliary inversion after `"how"`!).
   - A continuation predicate starting with `"is/was/are/were"` + predicate adverb/article (`"is still..."`, `"is a..."`, `"is not..."`, `"was a..."`) when `is_continuation_from_previous=True` is NEVER turned into a Yes/No question!

### 2.2 Spoken Lexical Economy — Minimize Syllables with 100% Exact Meaning (`P12-T01`)
- Grounded in Gile's *Economy Principle* & Sunnari's *Lexical Condensation*:
  1. **Prompt Layer (`STATIC_SYSTEM_PROMPT`, byte-stable):** Add 1 concise sentence preferring short everyday spoken synonyms over wordy bureaucratic phrasing without dropping or distorting any factual meaning.
  2. **Deterministic Meaning-Preserving Condenser (`condense_spoken_translation(text, target_lang)` — `0 MB` VRAM, `< 0.2 ms`):** Curated phrase-exact VI/EN/ZH spoken condensation map (e.g., `"một cách tức thời" → "ngay"`, `"tiến hành xem xét" → "xem xét"`, `"liên quan đến việc " → "về "`, `"vẫn còn là một " → "vẫn là "`, `"trì hoãn" → "hoãn"`, `"ở thời điểm hiện tại" → "hiện nay"`, `"in order to " → "to "`, `"at this point in time" → "now"`, `"due to the fact that " → "because "`, `"进行审查" → "审查"`), respecting capitalization and proper-noun boundaries. Cuts spoken length `>= 15%` with `0%` meaning loss!

### 2.3 Multi-Voice Studio CPU TTS (`0 MB` VRAM, Zero Downloads — `P12-T01` + `P12-T02`)
- **Backward-compatible wire contract extension (`sidecar_contract.md` v1.1):**
  - `SessionConfigDto`: add optional `ttsVoiceId: string | null = null` (`null` = Ultra-Fast Piper default per `targetLang`).
  - New REST endpoint **`GET /api/tts/voices`** → `TtsVoicesResponse { voices: list[TtsVoiceDto] }`.
- **Curated Local Studio Voices (ALL already on disk at `D:\BTL\models\tts`, `0 MB` VRAM, lazy-loaded on demand):**
  - **Vietnamese (`vi` — 7 voices):**
    - `vi_piper_fast` (Default, Piper `vi_VN-vais1000-medium`, Nữ chuẩn · Siêu nhanh ~67 ms)
    - `vi_vieneu_minhquan` (VieNeu 24 kHz, Minh Quân · Nam Bắc tự nhiên · Studio)
    - `vi_vieneu_xuantien` (VieNeu 24 kHz, Xuân Tiên · Nữ Bắc tin tức · Studio)
    - `vi_vieneu_aihan` (VieNeu 24 kHz, Ái Hân · Nữ Nam tin tức · Studio)
    - `vi_vieneu_adam` (VieNeu 24 kHz, Adam · Nam Nam tự nhiên · Studio)
    - `vi_vieneu_trucly` (VieNeu 24 kHz, Trúc Ly · Nữ Bắc tự nhiên · Studio)
    - `vi_vieneu_huuquan` (VieNeu 24 kHz, Hữu Quân · Nam Bắc tin tức · Studio)
  - **English (`en` — 3 voices):**
    - `en_piper_lessac` (Default, Piper `en_US-lessac-medium`, Nữ Mỹ rõ nét · Siêu nhanh ~64 ms)
    - `en_kokoro_heart` (Kokoro-82M `sid=3` `af_heart`, Nữ Mỹ ấm áp · Studio)
    - `en_kokoro_michael` (Kokoro-82M `sid=15` `am_michael`, Nam Mỹ trầm ấm · Studio)
  - **Chinese (`zh` — 3 voices):**
    - `zh_piper_huayan` (Default, Piper `zh_CN-huayan-medium`, Nữ chuẩn · Siêu nhanh ~88 ms)
    - `zh_kokoro_xiaobei` (Kokoro-82M `sid=46` `zf_xiaobei`, Nữ tự nhiên · Studio)
    - `zh_kokoro_yunxi` (Kokoro-82M `sid=50` `zm_yunxi`, Nam trầm ấm · Studio)
- Hot-switching `ttsVoiceId` via `PATCH /api/session/config` switches voices live mid-session without stopping the meeting!

### 2.4 Continuous Typewriter Flowing Paragraph Transcript UI (`P12-T02`)
- **Default UI mode in `LiveSubtitlePanel.razor`:** **Văn bản liền mạch (`DocumentFlow`)**:
  - Utterances flow sequentially left-to-right into continuous paragraphs like live keyboard typing, with a blinking typing caret `▍` on the active streaming phrase!
  - Smart paragraph grouping (`TranscriptParagraph`): starts a new paragraph ONLY on `>= 6.0 s` speaker pause, language-pair switch, or `>= 420` chars at a completed sentence boundary.
  - Synchronized bilingual document layout (prominent **Bản dịch liền mạch** + accompanying **Bản gốc liền mạch**), smooth auto-scroll to active caret (pauses when user scrolls up, plus 1-click "Về cuối văn bản" jump).
  - Clean segmented toggle **`[ Văn bản liền mạch | Dạng thẻ chi tiết ]`** preserves Card View for latency inspection!

---

## 3. Execution Plan (2 Micro-Tasks)

1. **`P12-T01` (Python Sidecar — `Deep-Focus`):** Discourse/anti-replay/embedded-WH fixes + Spoken Lexical Economy + Multi-Voice Studio CPU TTS + `GET /api/tts/voices` + `ttsVoiceId` in Python contract (`schemas.py` / `routes.py` / `tts.py` / `pipeline_orchestrator.py`), proven with live RTX 3050 tests (including the user's exact *"However, exactly how salt performs / These transformations / is still a mystery."* screenshot sequence!) + `12/12` Charger-Free battery gates!
2. **`P12-T02` (C# `.NET 8.0` Blazor Cockpit — `Standard`):** C# contract sync (`SidecarContracts.cs`, `SidecarApiClient.cs`), Continuous Typewriter Flowing Paragraph Transcript (`LiveSubtitleFeedController.cs` + `LiveSubtitlePanel.razor` + `app.css`), Studio Voice Selector dropdown (`SessionControlPanel.razor` + `SessionControlController.cs`), xUnit tests, docs/launcher `v1.6`, and live 1-Click Smoke → **`milestone/v1.6-studio-flow`**!
