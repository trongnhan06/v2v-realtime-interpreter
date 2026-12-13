# Execution Report: P3-T04

- **Task ID:** P3-T04 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 13:33

## 1. Summary of Changes

- Added `context.py` with three thread-safe (or buffer-scoped) components: `SlidingContextManager` (max 3 turns / 600 chars, newest-first budgeting, safe single-turn truncation with `...`), `MtGlossaryFormatter` (language-pair filtering incl. `AUTO`, case-insensitive de-dup, present-in-source relevance ranking, `max_entries`/`max_chars` budget, short-notes suffix), and `StreamingClauseChunker` (frozen `ADR-004` ULTRA_FAST/BALANCED thresholds, punctuation + word-safe soft splits, CJK char counting, doubled soft limit after clause 0, hot speed switch, `flush()`/`reset()`).
- Added `ContextTurn`, `ClauseChunk`, `ClauseReason` frozen types and the four default constants; no dependency on ASR internals (CJK helper duplicated locally).
- Exported 16 new public symbols from `backend/app/pipeline/__init__.py` (context classes, constants, `ClauseReason`).
- Added `tests/test_pipeline_context.py`: 19 tests incl. a real 8-thread concurrency test and a full context→glossary→prompt→SSE→chunker integration test.
- No forbidden file touched (`vad.py`, `asr.py`, `mt_server.py`, `mt_client.py`, `audio/`, `core/`, `web/`, `benchmarks/`, `scripts/` unchanged); no new packages.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/context.py` | Created | `SlidingContextManager`, `MtGlossaryFormatter`, `StreamingClauseChunker`, `ContextTurn`, `ClauseChunk` |
| `backend/app/pipeline/__init__.py` | Modified | Public exports of `context.py` |
| `tests/test_pipeline_context.py` | Created | 19 unit/thread/integration tests |
| `.ai-ops/reports/P3_T04_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_context.py -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_context_keeps_three_most_recent_turns PASSED               [  5%]
backend::test_context_skips_empty_and_normalizes_whitespace PASSED       [ 10%]
backend::test_context_respects_char_budget PASSED                        [ 15%]
backend::test_context_truncates_single_oversized_turn PASSED             [ 21%]
backend::test_context_clear_and_validation PASSED                        [ 26%]
backend::test_context_and_glossary_are_thread_safe PASSED                [ 31%]
backend::test_glossary_filters_language_pair_and_dedupes PASSED          [ 37%]
backend::test_glossary_relevance_prioritizes_mentioned_terms PASSED      [ 42%]
backend::test_glossary_respects_entry_and_char_budgets PASSED            [ 47%]
backend::test_glossary_notes_auto_source_and_empty_result PASSED         [ 52%]
backend::test_glossary_rejects_auto_target PASSED                        [ 57%]
backend::test_chunker_ultra_fast_punctuation_and_soft_limit_en PASSED    [ 63%]
backend::test_chunker_balanced_thresholds_en PASSED                      [ 68%]
backend::test_chunker_doubles_soft_limit_after_first_clause PASSED       [ 73%]
backend::test_chunker_never_splits_latin_words PASSED                    [ 78%]
backend::test_chunker_chinese_cjk_thresholds PASSED                      [ 84%]
backend::test_chunker_flush_preserves_content_and_resets PASSED          [ 89%]
backend::test_chunker_hot_speed_switch_and_validation PASSED             [ 94%]
backend::test_context_glossary_sse_pipeline_releases_first_clause_before_stream_end PASSED [100%]

============================= 19 passed in 1.34s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_vad.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 62%]
............................................                             [100%]
116 passed in 3.92s
```

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_context.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: `git.exe -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M backend/app/pipeline/__init__.py
?? .ai-ops/tasks/P3_T04.md
?? backend/app/pipeline/context.py
?? tests/test_pipeline_context.py
```
`RESUME_CONTEXT.md`, `TASK_BOARD.md`, `tasks/P3_T04.md` and the assign fields of `STATE.json` are Neon's uncommitted `P3-T04` issuance; this worker added `context.py`, `tests/test_pipeline_context.py`, extended `__init__.py`, appended the log and changed `next_actor`/`updated_at`.

## 4. DoD Self-Checklist

- [x] Acceptance 1 — 3-turn ceiling proven (4th turn evicts the 1st), 600-char budget honored, oversized single turn truncated with `...`, empty turns ignored, `clear()` empties, 8-thread stress test passes (`test_context_keeps_three_most_recent_turns`, `...respects_char_budget`, `...thread_safe`).
- [x] Acceptance 2 — Pair filtering (`en→vi`, `auto→vi`, `en→zh` isolated), case-insensitive de-dup (`SLA`/`sla` once), relevance ranking moves `kw15z`/`kw27z` to lines 1–2 of a 30-term glossary under the 12-entry budget, `max_chars` respected, no match → `None`, `target_lang="auto"` rejected.
- [x] Acceptance 3 — ULTRA_FAST punctuation at 3 words / soft at 6; BALANCED 5 / 10; zh punctuation at 5 CJK / soft at 10 and 9 / 18 balanced; soft limit doubles after clause 0 (verified 6 → 12); character-by-character drip never splits a Latin word; VI/EN/ZH chunk joins preserve 100% of words.
- [x] Acceptance 4 — Integration test proves `messages[0] == STATIC_SYSTEM_PROMPT`, glossary precedes context precedes source in the user message, and clause 0 is emitted while the SSE stream is still open (`first_clause_before_stream_end is True`); captured `cache_n=11` final event unaffected.
- [x] Acceptance 5 — 19 sharp tests PASS; regression 116/116 PASS; `ruff` 0 errors; `git status -s` only Allowed Files (plus Neon's pre-existing control-plane edits).
- [x] Zero placeholders in `context.py` (`TODO`/`FIXME`/empty `pass`/`NotImplementedError`/mock data) — verified by grep.
- [x] Full type hints; frozen slots dataclasses; `pathlib` not needed (no I/O); `LanguageCode`/`SpeedMode` enums accepted as either enum or matching string; `"auto"` rejected where a concrete target is required.
- [x] Strict Scope Lock + no git commit/tag/push.

## 5. Notes / Risks for Gemini Neon

- Budget semantics: `format_context_block()` keeps the newest contiguous suffix that fits and truncates only when even the newest turn alone exceeds 600 chars; older turns are dropped rather than fragmented. `MtGlossaryFormatter` skips a single line that cannot fit `max_chars` and keeps scanning shorter lines, so the 420-char budget is a hard ceiling.
- `StreamingClauseChunker` deliberately refuses a Latin soft cut at the very end of the buffer (`candidate < len(buffer)`) because token boundaries may split an unfinished word; the tail is always released by `flush()`. CJK soft cuts are safe at any character boundary.
- Clause indices are per sentence: `flush()` resets `clause_index`, so `ClauseChunk.index` restarts at 0 for the next utterance — useful as a TTS utterance key.
- For `P3-T05`: consume `MtTokenEvent.delta` straight into `feed()`, synthesize `ClauseChunk.text` immediately when `is_first` (keeping terminal punctuation for prosody), and call `flush()` on the final MT event to guarantee no word is lost. Map `SpeedMode` to the `1.0x→1.25x` adaptive catch-up and keep `sherpa-onnx==1.13.4` pinned with `num_threads=4` (CPU-only, 0 MB VRAM); prewarm all VI/EN/ZH voices before the first clause to avoid cold-start latency inside TTFA.
