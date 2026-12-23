# Roadmap to a finished project

Audit date: 2026-12-23. Baseline: restructure commit `f3b1d25`; 172 tests pass.

## What the audit found

| # | Finding | Evidence | Status |
|---|---|---|---|
| 1 | The Antigravity provider cannot take images, but `inspect_media` still sent it image questions. All 47 of its media observations came back "unclear, no image" and were stored as `observation_status: ok`. | `runs/run-20261213T110304Z-a1920fbb`: 15 of 108 Antigravity cases degraded (14%), 18 more "ok" cases have no visual evidence at all. | **Fixed** in `campaign_agent/media.py` (+ test). |
| 2 | The 160-case production run mixes three code versions and two providers. 19 pilot checkpoints were merged in without their traces. | Evaluator: 32 `trace.integrity` failures, 19 "trace file not found". | Not reusable; regenerate (phase 4). |
| 3 | With no LLM judge, `judge.semantic` is "not assessed" and mandatory, so **every** case is FAIL, including cases with no failed deterministic check. | `evaluator/common.py:verdict`. Codex pilot: 20/20 FAIL, but only 2 have a failed check. | Decision needed (phase 3). |
| 4 | Codex pilot (20 cases): 2 deterministic failures. case_251 "requested experiment is missing" (the question asks about applying an already-tested edit, so this may be an evaluator over-trigger on "before the next flight"). case_642 claim bound to the wrong record. | `evaluator.main --pilot` on `run-20261213T092327Z-062cd1f7`. | Open (phase 2). |
| 5 | Two Codex holds in the main run: case_63 (entity binding and literal numbers in prose), case_68 (visual claim without a media observation). | Case checkpoints. | Open (phase 2). |
| 6 | Antigravity and Copilot runs are not checked for tool use. Only Copilot detects tool-use violations; Antigravity relies on the prompt plus `--sandbox`. | `campaign_agent/llm.py`. | Open (phase 1). |
| 7 | Minor: unused imports (fixed), one unused local in `compose.py:96`, `scripts/analyze_run.py` opened a file without an encoding (fixed). | `ruff`. | Mostly fixed. |

## Phases

### 1. Provider policy (small, no live calls)
- Final run uses image-capable providers only (Claude, Codex, Copilot). Keep Antigravity for text-only experiments.
- Make `cli.py` refuse `--provider antigravity-cli` on a media request set unless `--allow-text-only` is passed.
- Add tool-use detection for Antigravity, or document it as unverified.
- Copilot: model `auto` makes the resolved model vary between calls. Pin a model before any scored use.

### 2. Triage the open failures offline (no live calls)
- For case_63, case_68, case_251, case_642 and the 15 Antigravity holds, read the saved checkpoint and trace and classify each as agent bug, evaluator over-trigger, or genuinely missing evidence.
- Every agent bug gets a regression test. Every evaluator over-trigger gets a test in `evaluator/tests/`.
- Exit gate: each case has a written root cause.

### 3. Decide the verdict rule
- Option A: keep the judge mandatory and run it on the final run (needs quota).
- Option B: report deterministic verdicts separately from semantic ones, so no-judge runs can reach `PASS_WITH_WARNINGS`.
- Exit gate: a run with no failed deterministic checks does not show as a blanket FAIL.

### 4. Pilot, then the full run (needs live quota)
- Re-run the 20-case pilot on one image-capable provider with the current code, then run the evaluator on it.
- Gate to proceed: at most 1 degraded case and 0 failed mandatory deterministic checks.
- Run all 500 cases from a fresh run ID. Do not reuse the old checkpoints. Resume with `--resume` if interrupted.
- Check quota for roughly 500 cases (the pilot gives tokens per case) before starting.

### 5. Evaluate and finish
- Run the evaluator on the full run, fix systematic failures, regenerate only the affected cases.
- Add measured results (coverage, degraded rate, cost per case, evaluator outcomes) to the README.
- Optional: `AGENTS.md` with project conventions, a LICENSE, a short demo of one case end to end.

## Open questions for the owner
- Inference quota available for about 500 cases, and which provider to use.
- Option A or B in phase 3.
