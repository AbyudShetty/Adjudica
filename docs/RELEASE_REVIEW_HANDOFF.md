# Release review handoff (for Codex)

Written 2026-12-23. Purpose: an independent review of the implementation, the evaluator, test coverage, unresolved limitations and production readiness **before** the code is frozen and the 500-case benchmark is run. Please do not start the benchmark.

Read first: `README.md`, `docs/ACCEPTANCE.md` (criteria and gates), `docs/VALIDATION_LOG.md` (what was found and fixed), `docs/EXECUTION_PLAN.md` (measured inference), `docs/contracts.md`.

## 1. What the system does

For each request the agent decides which ads to fund, in which eligible scopes, with how much budget, using only evidence published by the request's `as_of` date.
- `campaign_agent/evidence.py` joins records through the case's own scopes and removes anything after `as_of`.
- `campaign_agent/interpret.py` (+ `prompts/interpret.md`): a model turns the request and records into a typed `DecisionSpec`, using tools (`get_record`, `inspect_media`, calculators, `what_if`). `spec.py` validates it (verbatim citations, selectors, dates, quote-number fidelity, coverage); `obligations.py` forces media inspection where eligibility depends on what is shown. Failures become unresolved obligations that **hold** the affected pair (fail closed).
- `metrics.py`, `optimize.py`: exact arithmetic (`Fraction`), HiGHS LP/MILP, lexicographic objectives, exact re-verification of the plan. `relaxation_effects` answers "would lifting this limit alone change the plan?".
- `compose.py` (+ `prompts/synthesize.md`): a model writes prose from a facts sheet; code fills every computed field, rejects numbers not in the sheet and ids that are not visible, and records a claim receipt per number.
- `validate.py`: schema, reconciliation, caps, evidence visibility, serialization.
- `evaluator/` re-derives checks independently from the documented contracts and the raw dataset (it must not import `campaign_agent`). It has an optional model judge (Codex).
- Providers (`llm.py`): Claude (used), Codex, Copilot, Antigravity. Antigravity is text-only and refused unless `--allow-text-only`.

## 2. What changed in this validation stage

Everything is in git history after the restructure commit (`f3b1d25`); the list with classification and tests is in `docs/VALIDATION_LOG.md`. The changes most worth your scrutiny:

1. **Evaluator relaxations.** Each removed a false positive; each could have made the evaluator too permissive.
   `evaluator/receipts.py` (`split_clauses`, comparison-clause rule, funnel claims from placeholder reports), `evaluator/semantics.py` (`EXPERIMENT` cue narrowed from 168 to about 117 matching request texts, `REFUSAL` words, percent claims skip lifts and per-delivery rates, display-rounding slack of 50 ms, result-deadline pattern), `evaluator/judge.py` (policy text), `evaluator/providers.py` (judge runs with `--disable hooks --disable plugins`).
2. **Sensitivity facts.** `optimize.relaxation_effects` solves the model again with one limit lifted by a large amount. Question: is "large" safe for MILP bookings, shared caps and `>=` rows, and is the key naming stable?
3. **Spec guard.** `spec.validate_spec` now rejects discarding the *latest* report of a series (authority `superseded`/`not_authoritative`) unless the reason, a quote or the record's own definition says it was replaced, withdrawn or a placeholder (`SUPERSESSION_CUE`). Found live (case_189). Checked against 64 saved specs with assessments: one hit, the defect itself.
4. **Provenance.** Facts for test prices, bookings and ad limits now cite the signed note behind them (`record_ids`). Claim receipts use the emitted output position.
5. **Repairs.** One targeted repair round for a satisfied-but-uncited eligibility obligation; proposed tests must carry a decision rule and identical proposals collapse (`dedupe_proposals`).
6. **Bounded pending cohort** (found live, cases 642/643, systematic across 5 runs). `EvidenceAssessment.known_numerator`/`max_additional` (`spec.py`, validated against the cited text and the cohort size) -> `metrics.pair_metrics` computes `PairMetric.bound`/`bound_clears` -> the gate in `spec.compile_spec` uses `clears_secondary`. The report stays pending and `meets_limit` stays null. `evaluator/decisions.bound_clears` re-derives it. Question: can a model abuse this to launder an unverified count into a funded pair (it must quote the text, but the quote is the request itself)? Does `>=` handle the adverse end correctly? Pooling across several deliveries?
7. **Operations.** `--limit`, manifest environment record, `scripts/usage_summary.py`, trace `reply_shape`.

## 3. Evidence (all from run ledgers or evaluator reports)

See the table in `docs/VALIDATION_LOG.md`. In short: on the 30-case validation set the Claude agent finished 30/30 `ok` in iterations 3 and 4, and 37/37 sample cases match the worked answers. Deterministic verdicts and judge findings are listed there with their classification. **An `ok` checkpoint is not a correct prediction.** Iteration 4 produced a decision-affecting error (case_189) that iteration 3 did not, from the same prompts: model output varies run to run, so one clean run proves little.

## 4. Known limitations (please challenge these)

- Run-to-run variance: the same case can pass once and fail once. The release gate uses a coherent run on the final code, but no case-level repeatability measurement exists yet.
- The judge is a model. It sometimes lacks frames, misreads policy, or is stricter than the request. Four creative domains were "not assessed" for lack of frames.
- Cases 86 and 126 are "not assessed" deterministically because delivered footage governs approval.
- Only about 117 request texts trigger the experiment cue; any request phrased differently may slip through both the agent and the evaluator.
- Antigravity has no tool-use check; Copilot's `auto` model can vary. Neither is used for the benchmark.
- Judge cost forces a stratified sample at benchmark scale (`docs/EXECUTION_PLAN.md`).
- The `torch` environment was rebuilt by something else while I worked (Python 3.10.19 to 3.12.16, same pinned packages). Tests pass on both. Manifests now record versions.

## 5. What I would like reviewed

1. **Evaluator independence and strictness.** Read the diff of every evaluator file since `f3b1d25`. For each relaxation: is the new rule correct, is it tested in both directions, could it hide a real defect?
2. **Test coverage.** `python -m pytest -q` (212 tests). Which behaviour is covered only by live runs? Which of the new tests pass vacuously (an earlier one did, when its clause named two arms)?
3. **Fail-closed behaviour.** Find a path where a pending, retired, post-cutoff or unverified record can still reach an allocation. The `SUPERSESSION_CUE` guard is one such path; are there others (maturity flags, pooling exclusions, `exclude_from_pooling`)?
4. **Sensitivity facts.** Construct a model where `relaxation_effects` gives a wrong answer.
5. **Provider paths.** Anything in `llm.py` that could mix providers silently, lose usage records, or checkpoint a transport failure.
6. **Resume safety.** `--limit` plus `--resume` across code or prompt changes; manifest identity.
7. **Claims in docs.** Anything in `README.md` or `docs/` stronger than the evidence.

## 6. How to run

```
python -m pytest -q
python -m evaluator.main --run-dir runs/<run_id> --pilot --report-dir runs/<run_id>/evaluation-det     # deterministic, free
python -m evaluator.main --run-dir runs/<run_id> --pilot --judge codex --judge-model gpt-6.2-sol --judge-workers 3
python scripts/usage_summary.py <run_id>
```
Validation runs listed in `docs/VALIDATION_LOG.md` are under `runs/` (gitignored). Please do not run the agent on the 500 cases.

## 7. Reporting

Write `docs/release_review_findings.md`: one entry per finding with severity (decision-affecting, factual, completeness), evidence (file, line, run, case), and a proposed fix. Say explicitly what you did not check.

## 8. Second pass (after the first review's fixes)
`docs/release_review_findings.md` is the first pass. Its triage and the fixes are in `docs/VALIDATION_LOG.md` ("Release review triage"). For the second pass:
1. Re-attempt every first-pass reproduction (D01-D08 and F01, F03, F04) against the current code and say which still work.
2. Attack the new guards: `count_bound_problem`/`bound_problem`, `CONTROL_CUE`/`EXCLUDE_CUE`, `uncovered_caps`, the booking gates, `covers` for all-unclear observations, the Codex/Copilot failed-turn rule, `_select_cap_versions`, `relaxation_effects`, and the resume-identity check in `campaign_agent/cli.py`. Look for both bypasses (spend still unlocked) and false holds (a legitimate case now blocked).
3. Confirm or contest the items marked open (D03 evaluator side, D06 citation placement, F02, F05, C01 cue, C02 tests).
Write `docs/release_review_findings_pass2.md` with the same format. Same hard rules as pass one.
