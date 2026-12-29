# Execution Report: P13-T02

- **Task ID:** P13-T02 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-29 22:59

## 1. Summary of Changes
- **Pillar 2A — VAD energy-valley smart cut & 96 ms seam (`vad.py`):** `VadModeProfile` gains `valley_search_frames=6` / `max_duration_overlap_frames=3` (validated `>= 0`); `max_duration` now waits up to 192 ms for an inter-word RMS/probability dip, picks the lowest-score valley frame in `[max - valley .. frame_count]`, and carries up to 3 frames plus grace-window frames into `_pre_speech` for the next segment. `valley_search_frames=0` + `overlap=0` reproduces legacy hard-cut behavior byte-for-byte.
- **Pillar 2B — Prosody (`prosody.py`):** added `stitch_boundary_seam()` (truncated `r..`/`r...`/`r-` repair + 1-2 word / 1-3 char CJK duplication removal, wired into `_join_fragments`), `deduplicate_leading_seam()` (strips duplicated seam words/chars, capitalizes, never empty), and abbreviation-safe `split_complete_sentences()` (protects `Mr./Mrs./Dr./Prof./e.g./U.S./v3.5/99.9%/...`, attaches `<2`-word / `<3`-CJK orphans). Added world-language question openers/endings/dangling rules for `ja/ko/fr/de/es/it/ru`, `_NON_TONAL_F0_LANGS = {en,fr,de,es,it,ru,ko}` (rising-$F_0$ strictly never used for `vi/zh/ja`), Kana-aware CJK ranges, `？` for `zh/ja`, and `、`/`，`/`,` continuation punctuation.
- **Pillar 2C — ASR shield (`asr.py`):** Layer-4 hard phantoms now cover the Vietnamese YouTube phantoms (`hãy subscribe cho kênh`, `ghiền mì gõ`, ...) and Whisper outros for `ja/ko/fr/de/es/it/ru`; `LocalAgreementTracker` treats `zh` and `ja` as character-tokenized (`ko` and all others word-based); added optional `utterance_suffix` on `AsrTranscriptEvent`.
- **Pillar 4 — 10-language engine:** `mt_client.py` supports all 10 targets with complete EN/ZH target names + world leak leaders (`traduction/übersetzung/traducción/traduzione/перевод/翻訳/번역`); `context.py` supports 10 languages, Kana-aware chunker (`zh`/`ja` char-based, `ko` word-based), Japanese/Korean bare question tails; `discourse.py` supports 10 languages for disfluency cleanup, structural expectations, bridges, leading connectives, replay stripping, with safe passthrough in `condense_spoken_translation`; `pipeline_orchestrator.py` adds seam dedupe after `max_duration` (<= 3.5 s), multi-sentence splitting with unique `utt-<id>-<n>` suffixes, and ja CJK speaking-rate estimation.
- **Pillar 4 — Lazy CPU TTS (`tts.py`):** `SUPPORTED_TTS_LANGS` = 10; `CORE_TTS_LANGS=("vi","en","zh")` stays the only default preload; world backends lazy-load on first `synthesize` under per-language locks; fixed Kokoro `am_michael=16`, `zf_xiaobei=45`; added 13 world voices (`ja` Kokoro `jf_alpha/jm_kumo` with `lang="ja"`, `ko_mimic3_kss`, `fr/de/es/it/ru` Piper + Kokoro studio voices) = 26 catalog voices; `unload()` releases every lazy backend + `gc.collect()`.
- **Tests:** new `tests/test_world_languages_and_segmentation.py` (18 sharp tests incl. live CPU TTS across all 7 new languages with 0.00 MB VRAM delta and live RTX 3050 MT across 10 world-language pairs); updated allowed tests for newly valid language codes / 26-voice catalog / legacy VAD hard-cut profile.

## 2. Modified / Created Files
| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/vad.py` | Modified | Energy-valley smart cut + 96 ms seam overlap |
| `backend/app/pipeline/prosody.py` | Modified | Seam stitch/dedupe, sentence splitter, 10-lang prosody + tonal F0 guard |
| `backend/app/pipeline/asr.py` | Modified | 10-lang phantom shield + ja char tokenization + `utterance_suffix` |
| `backend/app/pipeline/context.py` | Modified | 10-lang context/chunker/glossary + Kana + world question tails |
| `backend/app/pipeline/discourse.py` | Modified | 10-lang disfluency/discourse/bridges/replay |
| `backend/app/pipeline/mt_client.py` | Modified | 10 target languages, names, world leak leaders |
| `backend/app/pipeline/tts.py` | Modified | 10-lang lazy CPU TTS, 26 voices, Kokoro fixes/multi-lang `lang` |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | Seam dedupe, multi-sentence split, ja rates, 10-lang support |
| `tests/test_world_languages_and_segmentation.py` | Created | 18 tests incl. live CPU TTS + live RTX 3050 MT |
| `tests/test_pipeline_vad.py` | Modified | Legacy hard-cut profile pinned explicitly |
| `tests/test_pipeline_tts.py` | Modified | Unknown-language example updated (`fr` -> `xx`) |
| `tests/test_pipeline_context.py` | Modified | Unknown-language example updated |
| `tests/test_pipeline_mt.py` | Modified | Unknown-language example updated |
| `tests/test_cabin_precision_and_voices.py` | Modified | 26-voice catalog + new default voices |
| `benchmarks/continuous_realtime_report.json` | Modified | Regenerated live RTX 3050 battery benchmark |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)
### Command 1: Ruff
`D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend D:\BTL\tests\test_world_languages_and_segmentation.py D:\BTL\tests\test_pipeline_vad.py D:\BTL\tests\test_pipeline_tts.py D:\BTL\tests\test_cabin_precision_and_voices.py D:\BTL\tests\test_pipeline_context.py D:\BTL\tests\test_pipeline_mt.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 2: New Focused Suite (`-q --tb=short`, live tests included)
`D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_world_languages_and_segmentation.py -q --tb=short`
- **Exit Code:** `0`
```text
..................                                                       [100%]
18 passed in 23.54s
```
(Live `-s` output captured: `TTS all-7 world elapsed=8.28s delta_vram=0.00MB`; `MT en->ja ... en->ko ... fr ... de ... es ... it ... ru ... ja->vi ... ko->vi ... fr->vi` all non-empty, `LLAMA_AFTER=0`.)

### Command 3: Full Python Regression Suite
`D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests -q --tb=short`
- **Exit Code:** `0`
```text
1087 passed, 21 subtests passed in 119.58s (0:01:59)
```

### Command 4: Live RTX 3050 Continuous Realtime Battery Gate Check
`$env:V2V_POWER_PROFILE="battery"; D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\verify_continuous_realtime.py --output D:\BTL\benchmarks\continuous_realtime_report.json`
- **Exit Code:** `0`
```text
Continuous realtime: utterances=36/36 detected | voiced=36 dropped_cont=0 | processing p50=443.91 ms / p95=871.24 ms | perceived p50=459.81 ms / p95=1058.91 ms | max_queue=3.47 s | voiced=75 dropped=0 | hallucinations=0 | peak_vram=2028.5 MB | zombies=0 | all_passed=True
Power tier: profile=battery on_ac=True battery=100% asr=faster-whisper-small:int8 skip_partial_asr=True
gates: True passed: 12 / 12 ttfa: 443.91 871.24 perceived: 459.81 1058.91 vram: 2028.5 zombies: 0
```
Hardware: baseline `279.45 MB`, peak `2028.5 MB`, delta `1749.05 MB`, avg/peak CPU `15.37% / 100%`; cleanup `zombie_llama_processes=0`, `session_stopped=True`; power `active_power_profile=battery`, `compute_tier=gpu_battery`, `asr_model=faster-whisper-small:int8`.

### Command 5: Scope, Placeholder & Zombie Audit
```text
ZERO_PLACEHOLDER_HITS   (backend/app/**/*.py; Select-String TODO|FIXME|NotImplementedError|NotImplementedException)
LLAMA_PROCESS_COUNT=0   (Get-Process llama-server)
git status -s: modified = backend/app/pipeline/{vad,asr,prosody,context,discourse,mt_client,tts}.py,
 backend/app/orchestrator/pipeline_orchestrator.py, tests/{test_world_languages_and_segmentation(untracked/new),
 test_pipeline_vad,test_pipeline_tts,test_cabin_precision_and_voices,test_pipeline_context,test_pipeline_mt}.py,
 benchmarks/continuous_realtime_report.json, .ai-ops/{PROGRESS_LOG.md,STATE.json,RESUME_CONTEXT.md}.
```

## 4. Hardware & Latency Metrics
- **Peak VRAM:** `2028.5 MB / 4800 MB` ceiling (Delta `1749.05 MB`); world CPU TTS live delta **`0.00 MB`** (threshold 25 MB) with 7 lazy languages + 2 studio Kokoro voices.

| Language | Default voice (live) | Engine / Sample rate | TTFA | Audio | RTF | VRAM delta |
|---|---|---|---|---|---|---|
| `ja` | `jf_alpha` (Kokoro studio) | `sherpa_kokoro` / 24 kHz | 712.4 ms | 1.92 s | 0.371 | 0.00 MB |
| `ko` | `ko_KO-kss_low` (mimic3 VITS) | `sherpa_piper` / 22.05 kHz | 122.1 ms | 2.20 s | 0.056 | 0.00 MB |
| `fr` | `fr_FR-siwis-medium` | `sherpa_piper` / 22.05 kHz | 68.6 ms | 1.61 s | 0.043 | 0.00 MB |
| `de` | `de_DE-thorsten-medium` | `sherpa_piper` / 22.05 kHz | 71.4 ms | 1.72 s | 0.042 | 0.00 MB |
| `es` | `es_ES-davefx-medium` | `sherpa_piper` / 22.05 kHz | 68.3 ms | 1.62 s | 0.042 | 0.00 MB |
| `it` | `it_IT-paola-medium` | `sherpa_piper` / 22.05 kHz | 67.2 ms | 1.30 s | 0.052 | 0.00 MB |
| `ru` | `ru_RU-irina-medium` | `sherpa_piper` / 22.05 kHz | 96.3 ms | 2.12 s | 0.046 | 0.00 MB |

**Live RTX 3050 `HY-MT1.5-1.8B-Q4_K_M` world pairs (first request cold-start 909 ms, subsequent TTFT 18-27 ms):**

| Pair | TTFT | Sample translation |
|---|---|---|
| en->ja | 909.1 ms | こんにちは。会議が始まります。 |
| en->ko | 22.9 ms | 안녕하세요, 회의가 이제 시작됩니다. |
| en->fr | 18.6 ms | Bonjour, la réunion commence maintenant. |
| en->de | 26.7 ms | Guten Morgen, die Besprechung beginnt jetzt. |
| en->es | 24.1 ms | Buenos días. La reunión comienza ahora. |
| en->it | 18.8 ms | Buon giorno, la riunione inizia ora. |
| en->ru | 22.5 ms | Доброе утро. Заседание начинается сейчас. |
| ja->vi | 23.1 ms | Hãy bắt đầu cuộc họp thôi. |
| ko->vi | 22.9 ms | Hãy bắt đầu cuộc họp này thôi. |
| fr->vi | 18.0 ms | Hãy bắt đầu cuộc họp này thôi. |

## 5. DoD Self-Checklist
- [x] `vad.py`: energy-valley smart cut lands on the inter-word dip (synthetic test `commit_reason=max_duration`, `speech_frames=17`, quiet tail) + 96 ms carry-over into `_pre_speech`; legacy `0/0` profile byte-equivalent.
- [x] `prosody.py`: `stitch_boundary_seam`, `deduplicate_leading_seam`, abbreviation-safe `split_complete_sentences`, 10-lang interrogative/dangling rules, strict tonal/pitch-accent F0 exclusion (`vi`/`zh`/`ja`).
- [x] `asr.py`: blocks Vietnamese YouTube phantom + world-language outro phantoms (`ja/ko/fr/de/es/it/ru`); `ja` char tokenization verified.
- [x] All 10 languages wired across `mt_client/context/discourse/tts/pipeline_orchestrator`; core-only TTS preload verified (`loaded_languages == ('en','vi','zh')` right after `load()`), lazy world load, fixed `am_michael=16` / `zf_xiaobei=45`.
- [x] `tests/test_world_languages_and_segmentation.py`: **18 tests** (15-25) incl. live CPU TTS all 7 new languages (0.00 MB VRAM delta) and live RTX 3050 MT across 10 world pairs.
- [x] Full pytest 1087 + 21 subtests PASS, ruff 0 errors on exact command, 12/12 battery gates PASS (Peak VRAM 2028.5 MB <= 4800, 0 zombies), strictly within Allowed Files (0 placeholders).

## 6. Notes / Risks for Gemini Neon
1. **Kokoro Japanese phonemization:** `sherpa-onnx 1.13.4` `OfflineTtsKokoroModelConfig(lang='ja', lexicon='')` validates and produces valid 24 kHz audio (verified live for `jf_alpha` & `jm_kumo`), but emits C++ OOV warnings for a few kanji (`会/議/始`) and its first-clause TTFA is ~712 ms (RTF 0.371 at 4 threads) - acceptable for studio voice; if `P13-T04` needs sub-300 ms Japanese, the Kokoro studio path may need higher thread count or a dedicated note.
2. **Tonal guard:** `analyze_fragment` only accepts rising-$F_0$ questions for `en/fr/de/es/it/ru/ko`; `vi/zh/ja` never infer `?` from F0 (unit-tested). Question endings/particles are recognised from text rules instead.
3. **VAD profile change:** default `valley_search_frames=6` / `max_duration_overlap_frames=3` holds up to 6 extra frames (192 ms) before a `max_duration` cut; the existing synthetic hard-cut test was pinned to a legacy `0/0` profile (allowed file). Benchmark `34 -> 36` detected utterances and TTFA `443.91 / 871.24 ms` (p95 improved vs P13-T01 `963.70 ms`), all 12 gates green.
4. **KR asset:** Korean TTS uses `models/tts/vits-mimic3-ko_KO-kss_low/ko_KO-kss_low.onnx` (the verified `vits-mimic3-ko_KO-kss_low` package from P13-T01; `vits-mms-kor` does not exist in the k2-fsa release).
5. **Updated allowed tests for newly-valid languages:** places that used `"fr"` as an "unknown language" example now use `"xx"`; the 13-voice catalog assertion is now 26 entries (13 core IDs unchanged byte-for-byte + 13 world voices, 10 default voice IDs).
6. **Transient timing test:** `tests/test_pipeline_vad.py::test_scoring_latency_stays_under_budget` failed once at `0.69 ms/frame` under load, then passed on every subsequent run (including the full 1087-test suite); it is a wall-clock-sensitive existing test.
7. **VRAM headroom:** Peak `2028.5 MB` leaves `2771.5 MB` below `4800 MB`, ready for P13-T03 CPU-only diarization (`0 MB` GPU).
