# Roadmap to a finished project

Audit date: 2026-12-23. Baseline: restructure commit `f3b1d25`. The release path below supersedes the first plan; findings 1-7 are historical audit results.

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

## Path to a portfolio-ready release

Verified results and unverified claims are kept apart throughout: a number goes in the README only if a run ledger, an evaluator report or a test produced it, and the report names which.

| Stage | What happens | Exit gate | State |
|---|---|---|---|
| 1. Acceptance criteria | Fixed before live work: `docs/ACCEPTANCE.md`. | Written, dated. | **Done** |
| 2. Iterative live development | Run the validation set on Claude, evaluate deterministically and with the Codex judge, root-cause each finding (agent defect, evaluator defect, provider limitation, ambiguity), fix generally, add a test, re-run only affected cases. | Iteration gate in ACCEPTANCE.md met on a coherent run. | **In progress** (iterations 1-6 run, deterministic checks clean on the final fixes; judge coverage incomplete because the Codex window is exhausted until 11:01 PM; see `docs/VALIDATION_LOG.md`) |
| 3. Execution plan | Measured inference per case and stage, projections for 500 cases, quota-window strategy: `docs/EXECUTION_PLAN.md`. | Measured and estimated values separated. | **Done**, update after the last iteration |
| 4. Independent release review | Handoff document for Codex: `docs/RELEASE_REVIEW_HANDOFF.md`. Codex reviews agent, evaluator, tests and claims and writes `docs/release_review_findings.md`. | Every material finding fixed or explicitly accepted with a reason. | **Two review passes complete** (2026-12-26): 8 + 7 decision-affecting findings in `docs/release_review_findings.md` and `..._pass2.md`; triage and fixes in `docs/VALIDATION_LOG.md`, including the stated threat model. Remaining items are listed there. |
| 5. Release-candidate freeze | Run the validation set plus the 37 sample cases on the final code; evaluator and judge; tests green in the `torch` environment. Then no code change without a new RC. | Release-candidate gate in ACCEPTANCE.md. | Not started |
| 6. Fresh 500-case benchmark | New run id, `--limit` windows, `--resume` across quota windows; deterministic evaluation of all 500 and a stratified judge sample. **Only with the owner's explicit approval.** | Run complete; evaluator report; usage report. | Not started |
| 7. Reproducibility verification | Re-run a sample of cases from a clean checkout and compare the deterministic parts byte for byte (allocations, metrics, plan); model prose is expected to vary. Record Python and package versions. | Deterministic parts identical. | Not started |
| 8. Results and presentation | README results from the benchmark ledger only; architecture document; one worked example end to end; known limitations; optional LICENSE. | Every number traces to a report. | Not started |

## Known limitations carried forward
- The Codex judge is itself a model: it can lack images, misread policy, or be stricter than the request. Findings are adjudicated, not counted blindly (ACCEPTANCE.md).
- Antigravity has no tool-use check and no image input; Copilot's `auto` model can vary. Neither is used for the benchmark.
- The release benchmark is judged on a sample, not on all 500 cases, because of judge cost (EXECUTION_PLAN.md).

## Open questions for the owner
- Inference quota available for about 500 cases, and whether a first `--limit 150` window is acceptable.
- Approval to start the benchmark once the release-candidate gate is met.
