# Roadmap to a finished project

Audit date: 2026-12-23. Baseline: restructure commit `f3b1d25`. Phases 1-3 implemented offline on 2026-12-23 (177 tests pass); phases 4-5 need live inference.

## What the audit found

| # | Finding | Evidence | Status |
|---|---|---|---|
| 1 | The Antigravity provider cannot take images, but `inspect_media` still sent it image questions. All 47 of its media observations came back "unclear, no image" and were stored as `observation_status: ok`. | `runs/run-20261213T110304Z-a1920fbb`: 15 of 108 Antigravity cases degraded (14%), 18 more "ok" cases have no visual evidence at all. | **Fixed** in `campaign_agent/media.py` (+ test). |
| 2 | The 160-case production run mixes three code versions and two providers. 19 pilot checkpoints were merged in without their traces. | Evaluator: 32 `trace.integrity` failures, 19 "trace file not found". | Not reusable; regenerate (phase 4). |
| 3 | With no LLM judge, `judge.semantic` is "not assessed" and mandatory, so **every** case is FAIL, including cases with no failed deterministic check. | `evaluator/common.py:verdict`. Codex pilot: 20/20 FAIL, but only 2 have a failed check. | **Fixed**: reports and the console now show a deterministic verdict beside the strict one (Codex pilot without judge: 11 PASS, 7 PASS_WITH_WARNINGS, 2 FAIL). |
| 4 | Codex pilot (20 cases): 2 deterministic failures. case_251 was an evaluator false positive: the "test requested" pattern matched the bare text "A/B" in "Review the A/B report" (also "completed test", "test drive"). case_642 was an agent bug: claim receipts addressed the model's list positions, but dropped items compacted the emitted list, so receipts pointed at the wrong record. | `evaluator.main --pilot` on `run-20261213T092327Z-062cd1f7`. | **Fixed** (evaluator pattern; `compose.py` receipt positions; tests for both). 32 of 537 request texts matched the old pattern wrongly. |
| 5 | Two Codex holds in the main run. case_63: option ids like `dallas-ad-28` were counted as literal numbers and option facts could not be matched to prose naming `ad_28`. case_68: a visual claim about an ad that was never inspected (the model only inspected the peer ad). | Case checkpoints and traces. | case_63 **fixed** (+ test). case_68 cause is a model choice that I can't reproduce offline; the repair message now names the inspected ads. Needs a live re-run to confirm. |
| 6 | Antigravity and Copilot runs are not checked for tool use. Only Copilot detects tool-use violations; Antigravity relies on the prompt plus `--sandbox`. | `campaign_agent/llm.py`. | Open (phase 1). |
| 7 | Minor: unused imports (fixed), one unused local in `compose.py:96`, `scripts/analyze_run.py` opened a file without an encoding (fixed). | `ruff`. | Mostly fixed. |

## Phases

### 1. Provider policy (done)
- Final run uses image-capable providers only (Claude, Codex, Copilot). Keep Antigravity for text-only experiments.
- Done: `cli.py` refuses `--provider antigravity-cli` unless `--allow-text-only` is passed, and warns when Copilot's model is `auto`.
- Still open: Antigravity has no tool-use detection (unverified isolation); Copilot needs a pinned model before real use.

### 2. Triage the open failures offline (done except case_68, which needs a live re-run)
- For case_63, case_68, case_251, case_642 and the 15 Antigravity holds, read the saved checkpoint and trace and classify each as agent bug, evaluator over-trigger, or genuinely missing evidence.
- Every agent bug gets a regression test. Every evaluator over-trigger gets a test in `evaluator/tests/`.
- The 15 Antigravity holds share one cause (no image input, so media-dependent eligibility stays unresolved); the provider guard in phase 1 prevents them.
- Exit gate: each case has a written root cause.

### 3. Verdict rule (done)
- Chosen: both. The strict verdict still requires the judge; the report and console also show the deterministic verdict.
- Still open: run the judge on the final run if quota allows.

### 4. Pilot, then the full run (needs live quota)
- Re-run the 20-case pilot on one image-capable provider with the current code, then run the evaluator on it.
- Gate to proceed: at most 1 degraded case and 0 failed mandatory deterministic checks.
- Run all 500 cases from a fresh run ID. Do not reuse the old checkpoints. Resume with `--resume` if interrupted.
- Check quota for roughly 500 cases (the pilot gives tokens per case) before starting.

### 5. Evaluate and finish
- Run the evaluator on the full run, fix systematic failures, regenerate only the affected cases.
- Add measured results (coverage, degraded rate, cost per case, evaluator outcomes) to the README.
- Optional: a LICENSE and a short demo of one case end to end. `AGENTS.md` is done.

## Open questions for the owner
- Inference quota available for about 500 cases, and which provider to use.
- Whether to run the LLM judge on the final run (it costs quota).
