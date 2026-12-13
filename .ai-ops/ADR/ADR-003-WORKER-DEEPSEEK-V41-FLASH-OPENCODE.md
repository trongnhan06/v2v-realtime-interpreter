# ADR-003: Execution Worker Migration — DeepSeek V4.1 Flash (OpenCode) & Balanced Quality-Efficiency Protocol

- **Date:** `2026-12-13`
- **Status:** `ACCEPTED`
- **Author:** Gemini Neon (Technical Director)
- **Trigger:** User request to transition execution from GLM-5.4 (ZCode) to DeepSeek V4.1 Flash (OpenCode) with balanced quality and smart token efficiency (no crippling throttles).

---

## 1. Context

Phases 0 (`P0-T01..P0-T03`, `milestone/phase-0`) and early Phase 1 (`P1-T01`, `P1-T02`, `savepoint/P1-T02`) were executed cleanly by GLM-5.4 on ZCode. While code quality was high, several execution artifacts became unnecessarily verbose (e.g., 1,200-line reports, 1,600-line test suites with 110–151 tests per task, full `pip freeze` dumps), consuming large token volumes.

The user has requested migrating the execution worker to **DeepSeek V4.1 Flash running on OpenCode**, keeping **100% of completed progress (`P0-T01` through `P1-T02`)**, maintaining high product quality without imposing harsh token throttles that would degrade engineering rigor.

---

## 2. Decision

1. **Clean Worker Handoff Starting at `P1-T03`:**
   - Execution worker becomes **DeepSeek V4.1 Flash (OpenCode)** (`STATE.json`: `"active_worker": "DeepSeek V4.1 Flash (OpenCode)"`, `"next_actor": "DEEPSEEK"`).
   - Zero rollback: `P0-T01`, `P0-T02`, `P0-T03` (`milestone/phase-0`), `P1-T01`, and `P1-T02` (`savepoint/P1-T02`) remain `DONE` and untouched.
   - New worker Master Prompt created at `D:\BTL\.ai-ops\prompts\PROMPT_DEEPSEEK_OPENCODE.md`; orchestrator prompt updated at `D:\BTL\.ai-ops\prompts\PROMPT_GEMINI_NEON.md`.

2. **Balanced Quality-Efficiency Engineering Protocol (No Crippling Throttles):**
   Instead of restricting the worker's ability to think or verify, we eliminate **structural token waste** while raising first-attempt accuracy:
   - **Front-Loaded Architecture (`Standard` vs `Deep-Focus`):** Gemini Neon embeds explicit pseudocode, thread-safety locks, and teardown sequences in `Deep-Focus` Work Orders (`P1-T05`, `P2-T01..T03`, `P3-T02..T03`, `P4-T01`, `P6-T02`, and any Attempt 2) so DeepSeek V4.1 Flash succeeds cleanly on Attempt 1.
   - **Right-Sized Sharp Testing:** Target **10–25 high-signal unit/integration tests** per task covering contracts, edge cases, and cleanup rather than 100+ repetitive parameterized tests.
   - **Compact Terminal & Report Discipline:** Use `pytest -q --tb=short` (regression), `dotnet test --nologo --verbosity minimal`, and compact JSON summary commands; target concise **80–180 line** Execution Reports containing 100% real exit codes, metrics, and DoD evidence.
   - **Context Hygiene & Prefix Caching:** Read only `Required Reading`, `Allowed Files`, and the last 20 lines of `PROGRESS_LOG.md`. Start a fresh OpenCode session (`/new`) every **2–3 completed tasks** (or at Phase boundaries) to prevent context rot and maximize prompt-cache hits.
   - **3-Attempt Self-Loop Guard:** Stop spinning after 3 identical environment/CUDA/library failures and escalate via `[DEVIATION/BLOCKER]` to Gemini Neon.
   - **Pragmatic Balanced Audit Bar:** Enforce all hard engineering gates rigorously (tests/lint/build pass, VRAM ≤ 4.8 GB, TTFA < 1.0 s, zero placeholders/mocks, scope lock, Windows resource cleanup), while never triggering wasteful rejection loops for minor stylistic nitpicks.

---

## 3. Impact
- `STATE.json`, `CONSTITUTION.md`, `TASK_BOARD.md`, `RESUME_CONTEXT.md`, `PROGRESS_LOG.md`, and `tasks/P1_T03.md` updated cleanly for DeepSeek V4.1 Flash (OpenCode).
- All technical budgets (RTX 3050 ≤ 4.80 GB VRAM, Processing TTFA < 1.0 s, CPU VAD & TTS, C# .NET 8.0 Blazor Interactive Server + Python 3.12 Sidecar `:8001`) remain **100% unchanged**.
