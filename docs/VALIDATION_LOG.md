# Validation log

Live validation of the agent (Claude `claude-sonnet-5-5`) with deterministic evaluation and the Codex judge (`gpt-6.2-sol`). All values were read from run ledgers or evaluator reports. Judge findings are model opinions and are adjudicated (see `docs/ACCEPTANCE.md`).

Validation set: `pilot/iteration1.json` (30 cases: the 20-case stratified pilot plus 10 unresolved audit findings). Sample set: the 37 sample requests, which have worked answers.

## Iterations

| Iter. | Run | Cases | Status | Deterministic verdict (judge excluded) | Notes |
|---|---|---:|---|---|---|
| 1 | run-20261223T123245Z-16f01fd3 | 30 | 28 ok, 2 degraded (case_162, case_409) | 15 FAIL at first; 5 after evaluator fixes | Execution success was not correctness. 10 of the 15 failures were evaluator defects. |
| 2 | run-20261223T125234Z-1d806825 | 10 (affected only) | 10 ok | 3 PASS, 5 PASS_WITH_WARNINGS, 2 not assessed | case_162, case_409, case_68, case_88 recovered. |
| 3 | run-20261223T131651Z-db29546e | 30 | 30 ok | 17 PASS, 11 PASS_WITH_WARNINGS, 2 not assessed | Judge: 87 non-pass findings (iteration 1: 89). Several traced to defects below. |
| 3s | run-20261223T132409Z-cf42405f | 37 sample | 37 ok | 31 PASS, 5 PASS_WITH_WARNINGS, 1 FAIL (case_636, headroom fact missing, fixed) | Allocation and balance match the worked answers on 37/37. |
| 4 | run-20261223T141758Z-bdf8a3e9 | 30 | 30 ok | 12 PASS, 13 PASS_WITH_WARNINGS, 5 FAIL | Code after the iteration-3 fixes. A decision-affecting error appeared (case_189). |
| 5 | run-20261223T143034Z-0016cc74 | 8 (affected) | 8 ok | 3 PASS, 4 PASS_WITH_WARNINGS, 1 not assessed | After the supersession guard, proposal checks and evaluator fixes. case_189, 407, 101 clean. |
| 6 | run-20261223T143544Z-77216784 | 12 (comparison-heavy) | 12 ok | 3 PASS, 7 PASS_WITH_WARNINGS, 2 not assessed | After narrowing fact sources to the right report kind. |
| 7 | run-20261224T121043Z-d7bba575 | 4 (642, 643, 189, 386) | 4 ok | 2 PASS, 2 PASS_WITH_WARNINGS | After the bounded-cohort fix: case_642 now funds ad_191, case_643 (known 1 + at most 2 = 3%) correctly holds. |
| 8 | run-20261224T121515Z-c6de7d9f | 4 (642, 643, 88, 409) | 4 ok | 4 PASS_WITH_WARNINGS | After the settlement-date source fix. |
| 9 | run-20261224T121707Z-5457bc92 | 40 unseen (stride-sampled, pilot/iteration9.json) | 40 ok | 30 PASS, 9 PASS_WITH_WARNINGS, 1 FAIL (case_520: "its" after a sentence naming two ads; prompt rule added, no evaluator change) | First look at cases outside every earlier set; no decision error found by the deterministic evaluator. Judge: 180 pass, 55 fail, 5 not assessed over 40 cases (see below). |
| 10 | run-20261224T132456Z-929228ac | 6 (546, 575, 505, 479, 355, 257) | 6 ok | 4 PASS, 2 PASS_WITH_WARNINGS | After the sensitivity fix. Judge covered 257, 355, 479 (505, 546, 575 hit the Codex usage limit: unjudged). |
| 12 | run-20261226T081714Z-cc7422a7 | 12 (media-heavy and decision cases) | 12 ok | 7 PASS, 3 PASS_WITH_WARNINGS, 2 FAIL | After review pass 2. All 12 allocations equal the earlier good runs, so the stricter media-relevance rule caused no new holds. case_86: a prohibition cited only a media observation (no restrictive requirement); case_126: the known judge-dependent optimality check. |
| 13 | run-20261226T082124Z-39dad638, run-20261226T082243Z-55284e63 | 2 (86, 126), run twice | 4 ok | both runs: only `decision.optimality` not assessed (delivered footage governs approval) | After the prohibition prompt rule: case_86 now cites the requirement and the observation in both repeats. |

"Not assessed" cases 86 and 126 need the judge: delivered footage governs approval and the evaluator cannot verify optimality from records alone.

## Defects found and how each was classified

| Finding | Class | Fix | Test |
|---|---|---|---|
| Claim receipts addressed the model's list positions after dropped items compacted the output (case_642) | agent | receipts use the emitted position | `test_claim_receipts_address_emitted_positions` |
| Booking option ids counted as numbers; option facts not matched to prose naming the ad (case_63) | agent | known ids stripped; option facts also named by their ads | `test_option_ids_are_identifiers...` |
| Prose compared the test result date with the decision deadline (case_88) | agent | prompt rule; dates cited from facts | prompt change, verified live on case_88 |
| Satisfied eligibility obligation not cited in the spec failed with no repair chance (case_162) | agent | one targeted repair round | `ungrounded_feedback` assertions |
| Peer research reports missing from the trace manifest (case_68) | agent | `visible_ids` includes peer reports | `test_trace_manifest_lists_peer_research_reports` |
| Empty synthesis reply could not be diagnosed (case_409) | agent (observability) | trace records the reply shape | covered by suite |
| Text-only provider asked to inspect images | agent/provider | refused before any call | `test_text_only_provider_is_never_asked...` |
| Claim sources omitted the signed note behind test prices, booking prices, and ad limits | agent | facts cite those records | `test_test_facts_cite_the_signed_note...` |
| "What would change the plan" was unverified prose; the first sensitivity check lifted a limit's row but not its variable bound, so it wrongly said an ad limit alone changes nothing | agent | `relaxation_effects` lifts both; the model may name only limits marked true | `test_relaxing_a_limit_lifts_its_row_and_its_variable_bound_together` |
| No headroom fact when the request asks how much room is left above the test cost (case_636) | agent | `headroom_usd` fact | `test_experiment_feasibility_...` |
| Clause splitter merged sentences that end in a decimal | evaluator | split on `.` followed by whitespace | `test_clause_split_...` |
| A comparison ("$4.54 against $6.19 for ad_93") flagged as a mis-bound placement | evaluator | allowed when the other placement sits beside its own receipted value | `test_comparison_clause_naming...` |
| Relative lifts and per-delivery rates compared with the pooled arm rate | evaluator | skipped | `test_arm_rate_claims_skip...` |
| "Test requested" pattern matched "A/B report", "completed test", "test drive", "for the next creative test" | evaluator | pattern narrowed (32 of 537 request texts) | `test_experiment_request_cue_...` |
| Prohibitions quoting "requires" or "needs" judged unrestrictive | evaluator | words added | `test_prohibition_quote_...` |
| "January 31 result deadline" not recognised as a deadline | evaluator | pattern added | `test_result_deadline_is_found...` |
| Funnel count from a placeholder report expected to be absent | evaluator | recorded value is checked | `test_funnel_claim_from_a_placeholder_report...` |
| A request gave a partly adjudicated cohort with a stated worst case ("98 adjudicated, 0 misroutes, 2 unresolved each add at most one, denominator 100; require the worst case at or below 2%") and the engine held the cheaper arm because its report is pending (cases 642 and 643 share the template). Found by the judge in iteration 4; the same wrong plan appeared in 5 independent runs, so it was systematic, not variance | agent | `EvidenceAssessment.known_numerator` + `max_additional` (validated against the cited text and the cohort size); `PairMetric.bound` / `clears_secondary`: the adverse end must meet the limit, the report stays pending and `meets_limit` stays null; new `bound_*` facts; the evaluator derives the same bound independently (`bound_clears`) | `test_a_worst_case_that_meets_the_limit_clears...`, `..._breaches_the_limit_keeps_the_pair_held`, `..._must_be_stated_in_the_cited_text...`, `test_evaluator_applies_the_same_bound_independently` |
| Evidence entry attached the October 26 settlement date of a pending audit to the outcome report (case_643) | agent | `pending_report_settles_on` cites only the report that settles on that date | `test_settlement_date_fact_cites_only_the_report_that_settles` |
| Judge called $4.02 a rounding error for 112.70/28 = 4.025 | judge | policy text states the documented half-even convention (sample 82/16 -> 5.12); no code change | judge prompt |
| `contracts/schemas/UsageRecord.schema.json` was stale (missing `reasoning_tokens`), found when regenerating schemas for the new spec fields | agent (tooling) | regenerated with `python -m campaign_agent.contracts` | schema check in the evaluator (`trace.integrity`) |
| `relaxation_effects` treated any limit of equal value as the same limit: lifting a scope cap also lifted an equal ad limit, and a single-variable scope cap was counted as an ad-limit copy | agent | the variable bound is lifted only with rows named `adlimit:`/`ub:`; found while adjudicating "raising a scope cap would change the plan" findings (505, 546, 575) | `test_a_scope_cap_equal_to_an_ad_limit_is_not_lifted_with_it` |
| Judge policy text said utilization-first for every divisible rollout | judge | text now says net-value and count objectives are primary-first | judge prompt |
| Judge output contained notices from my memory plugin (cases 157 and 642) | judge | Codex judge runs with `--disable hooks --disable plugins` (saves about 2,900 input tokens per call) | `test_codex_judge_runs_without_user_hooks_or_plugins` |

## Judge findings left as limitations or completeness items (not defects)
- Visual details the judge could not verify because it was not shown the frames (4 "not assessed" creative domains).
- Omitted qualifying-event or measurement-window details in test proposals, and similar completeness points. These are tracked; none changed an allocation.
- Prohibitions the judge calls "categorical" where the evidence is "no positive confirmation". The system holds spend when approval cannot be verified; the judge itself agrees the hold is supported.

## Iteration 4 in detail
- Deterministic: 5 FAIL. case_189 was **decision-affecting**: the model marked the latest, still-pending audit report "not authoritative", citing a quote that actually says to defer a pending ad; the metrics engine fell back to an older confirmed snapshot and funded ad_140. Fixed by `SUPERSESSION_CUE` in `validate_spec` and rerun clean in iteration 5. The others: case_101 (evaluator did not know "outside" is restrictive), case_126 (the evaluator rejected a displayed 0.1 s timestamp that rounded 9 ms past the segment edge), case_407 (the model wrote the same proposed test twice, once without a decision rule): all fixed and rerun clean.
- Codex judge: contamination from user hooks gone (0 messages, was 2). **Nine of 30 cases could not be judged** because the Codex usage window ran out (`rate_limit` after 3 attempts); the judge state is resumable and those cases are unjudged, not passed. Among the 21 judged cases: 48 non-pass findings.
- Judge findings by class (iteration 4, 21 judged cases):
  - factual and fixed: evidence entries attaching an outcome count to a secondary report or the reverse (cases 86, 93, 161, 189), now prevented by splitting fact sources; unverifiable "what would change" claims (386), fixed by sensitivity facts; case_189's decision error.
  - completeness (tracked, not fixed): omitted qualifying-event or window details in test proposals (63, 86, 138, 168, 333, 386), stock or dealer conditions the brief mentions (158, 162, 364), delivery-level omissions in comparisons (273, 364).
  - judge limitation or ambiguity: "categorical prohibition" where the evidence is "not confirmed" (86, 126, 157; the plan holds spend either way), and frames the judge did not see.

## Repeatability (free, from checkpoints)
Allocations were identical across independent runs on 28 of 30 cases (iteration 1 vs 3: 30/30; iteration 4 differs on case_157 and case_189). case_189 was the defect above. case_157 differs because iteration 4 held the whole budget, reading the placement requirement as needing first-order wording in the image; the iteration-1 judge had objected to funding ad_98 on a phone image alone, so this is evidence ambiguity, not an error.

## Iteration 9 judge findings (40 unseen cases, adjudicated)
- 55 non-pass checks: comparison_validity 17, test_and_deliverables 13, constraint_fidelity 9, report_authority 7, numeric_attribution 5, creative_and_footage 4. No case had a wrong allocation per the judge's own text, except wording around holds.
- "Raising a scope cap would change the plan" (505, 546, 575): the plan does change for 546 (the second ad, with its own $72 limit, absorbs the leftover $38 under utilization-first), so the prose was right and the judge's objection is a judge limitation. The review did find the lifting flaw above, now fixed.
- Featured-SKU or next-pickup conditions the brief mentions (155, 243, 342): completeness, tracked.
- case_257 (both iteration 9 and 10): ad_63 excluded from one carousel image; the judge calls this too categorical and the hold itself supported. Classified as sparse-frame limitation; the plan is a hold either way. Open for the release review.
- Dedup rule labelled non-material (491, 520), pooled-report wording (355, 479, 575): completeness/attribution wording, tracked.

## Status on 2026-12-26
Open before freeze: Codex independent release review (`docs/RELEASE_REVIEW_HANDOFF.md`; it must be run by a Codex session, not by this agent), then a coherent re-run of the 30-case set and 37 samples on the final code. No full benchmark has been run.

## Release review triage (Codex, 2026-12-26; `docs/release_review_findings.md`)
The code was NOT ready to freeze. Status of each finding after this round (suite: 212 passed, 1 skipped). Nothing below has been re-validated live yet.

| Finding | Status | What changed |
|---|---|---|
| D01 invented pending bound | fixed | `count_bound_problem` (agent) and `bound_problem` (evaluator, independent): the request text must state denominator, unresolved count, an adjudicated count completing the cohort and the known count; the model's reason is never proof; ceiling operators only; at least one unresolved member; case 643 mutation, role swap, negative counts tested |
| D02 bound admissibility and windows | fixed | a bound needs a genuinely pending report (null numerator, settlement date, fixed denominator); the evaluator also requires one review window |
| D03 authority and pooling bypass | fixed in the agent; evaluator side partial | the reason no longer counts as supersession proof; promoting an older report (`controlling`/`final`) or excluding a delivery needs support in the cited text (`CONTROL_CUE`, `EXCLUDE_CUE`); dashboard-placeholder records are never selected, as in the evaluator. The evaluator still trusts spec-supplied assessments for delivery exclusions (open) |
| D04 hard constraint left as a warning | fixed | `uncovered_caps`: a cap amount stated in the request but absent from the spec holds the whole plan; scanned 211 saved specs, 0 false holds |
| D05 bookings bypass checks | fixed | zero remaining capacity and per-placement rates (confirmed or projected basis) now gate booking components |
| D06 inconclusive media unlocks spend | partly fixed | an observation whose features are all `unclear` (or empty) no longer satisfies an eligibility obligation. Citation placement is still checked loosely (`grounded` accepts any spec item): open |
| D07 failed provider turn saved as ok | fixed | an explicit `turn.failed`, or a non-zero exit without `turn.completed`, is an error for Codex and Copilot, even after a valid message |
| D08 inactive replacement removes a cap | fixed | supersession is resolved only among approved, published and effective versions |
| F01 sensitivity | fixed | every spend-limit row is tried (binding or slack) with a lift large enough to admit any block; the prompt says an absent key is unknown |
| F02 evaluator attribution relaxations | **open** | same-clause wrong-attribution cases pass; needs value-span binding |
| F03 timestamp slack | fixed | slack follows the displayed precision; new test overshoots for real |
| F04 resume identity | mostly fixed | dataset fingerprint joins the identity, a missing identity or a changed case selection refuses the resume, accepted overrides are recorded in `identity_transitions.jsonl`. The evaluator does not yet compare checkpoint provenance to the manifest (open) |
| F05 telemetry | partly fixed | trace and ledger now carry the same attempt status (`rate_limited` is a flag). Usage is still lost on a timeout (reported token and cost totals are therefore a lower bound) and the duplicate trace events in the sample run are not explained (open) |
| F06 claims | fixed | the "no call failed" sentence, the "judged = verified-correct" sentence and the roadmap and README status were corrected. The sample run (`cf42405f`) has 11 error attempts; its replay is 37 FAIL on usage reconciliation |
| C01 experiment cue / fee parsing | partly fixed | the "$5 for the readout once" fee form is parsed and tested against a near neighbour. The narrowed experiment cue ("design an assignment plan for the next creative test") is still open |
| C02 relaxations lacking boundary tests | partly fixed | the Codex judge adapter revision is bumped (`codex/2`) so receipts from before the hook/plugin isolation are not reused. Near-neighbour tests for the other relaxations are still open |

Consequence: iterations 1-10 describe a revision that had these defects. Release evidence must be re-collected on one final revision.

## Release review pass 2 (Codex, 2026-12-26; `docs/release_review_findings_pass2.md`)
Verdict again: not ready. Seven decision-affecting findings, all reproduced by hand-edited specs. Status after this round (suite: 220 passed, 1 skipped):

| Finding | Status | What changed |
|---|---|---|
| D01 bound borrows unrelated numbers / quote formatting | fixed | the bound's text is only the request sentences about the cohort (adjudicated, unresolved, cohort, denominator, reviewed), and a cited quote must lie in one of them; quote matching ignores case and spacing; the evaluator mirrors this. Floors stay unsupported by policy, now stated in the prompt |
| D02 authority and exclusion cues | fixed for the reproductions | "reconcil" removed from the control cue, "exclusive" no longer reads as exclusion; an authority or exclusion cannot cite another delivery's report; "use the latest published snapshot" blocks marking an older report controlling. Not done: separate comparison exclusions from rollout exclusions, and evaluator-side typed exclusion receipts (open) |
| D03 caps | fixed | a cited quote no longer counts as enforcement (only typed caps, scope caps and database limits cover an amount); an older dated version of a cap the request itself replaces is history and needs no typed cap (removes the false hold on case 386) |
| D04 supersession | fixed | a link counts only if it names an earlier version of the same cap; self-links and later targets remove nothing |
| D05 rate override scope | fixed | the override replaces the request gate only for the pairs its selector governs; a booking component with a non-positive projected denominator blocks |
| D06 media | partly fixed | a definite answer must be on a feature sharing a word stem with the requirement that triggered the obligation; a missing `features` key no longer covers. Citation placement (`grounded`) is still loose, and the stem rule may over-hold paraphrased feature names: **must be checked on live cases 86 and 126** |
| D07 provider completion | fixed | Codex requires `turn.completed`; Copilot treats any non-zero exit as an error. Whether a real Copilot ever emits a recoverable generic error is not established |
| F01 | fixed | the budget row also lifts the model budget; capacity rows are lifted in their own units. Rate floors still have no key (unknown, not "no change") |
| F02 | fixed | each timestamp keeps its own precision |
| F03 | partly fixed | the case list is always compared (an empty manifest list no longer passes), the API route is part of the identity, transitions record old and new identity and cases. The evaluator still does not compare checkpoint provenance with the manifest (open) |
| F04 attribution exemptions | **open** | the deterministic evaluator can pass some same-sentence wrong-value claims; the judge sample is the backstop |
| F05 usage on timeout | **open** | token and cost totals remain a lower bound |
| C01 | fixed | explicit design/plan/recommend requests match the experiment cue (no extra matches on the 500 real requests) |
| C02 | partly fixed | new regressions run through `validate_spec` and `compile_spec` with unrelated-zero, near-neighbour and equal-valued cases; the restrictive-wording ("requires") and deadline-pair tests are still open |

**Threat model (stated plainly).** The guards in `validate_spec` and the lowering are keyword and number checks over a model-written spec. They are designed to stop accidental model errors, such as a discarded pending report, a missing cap or a mis-scoped override. Two review rounds showed that a spec written to satisfy the keywords without the substance can still get through; closing every such path with text heuristics is not realistic. Release claims must therefore be limited to behaviour observed on real model output, and the independent evaluator plus the Codex judge remain the backstop. A scan of 213 saved real specs after each round found only the known case_189 defect, which is the evidence for that boundary.

## Final-revision validation (2026-12-26, code `25f52a8` plus evaluator and usage-script fixes)

Measured on Claude `claude-sonnet-5-5`, 3 workers; every attempt `ok`, none retried or failed.

| Run | Cases | Allocations | Deterministic verdict | Calls/case | Input tok/case | Output tok/case | Repairs/case |
|---|---|---|---|---|---|---|---|
| 30-case set (`pilot/iteration1.json`, run `1b56b5ce`) | 30 | no allocation errors found by the judge | 16 PASS, 12 PASS_WITH_WARNINGS, 2 FAIL | 3.9 | 49.4k | 5.0k | 0.73 |
| 37 samples (run `b1a8aa7c`) | 37 | 37/37 match the worked answers | 31 PASS, 6 PASS_WITH_WARNINGS, 0 FAIL | 2.6 | 50.4k | 3.4k | 0.27 |

- The two deterministic FAILs (cases 86, 126) are the known `decision.optimality` "delivered footage governs approval" check, which only the judge can assess. They are not new defects. Every deterministic warning is `receipts.additional_statistics` ("needs semantic review").
- The reported cost differs oddly between the runs ($3.67 over 117 attempts, $5.48 over 97), so no dollar projection is quoted until that is explained. The token projection (about 25M input tokens for 500 cases, 1.2-1.7 h at 3 workers) is a per-case mean, not a measurement.
- Codex judge (`gpt-6.2-sol`) on the 30-case set: 1 PASS, 29 FAIL, 60 failed domain checks. Triage:
  - **Evaluator defect (fixed):** cases 93 and 101 "submitted hashes disagree with the attachments". The agent's recorded hashes match the dataset files on all 23 assets; the judge's attachments are re-encoded JPEGs. Attachments now carry `asset_sha256` (the original file's hash) and the policy says to match on it. Re-judged: the complaint is gone.
  - **Agent wording defect (fixed, generalized):** in 6 of 30 cases the rationale called one lever "the only change". The sensitivity map covers only lifting one limit at a time. `prompts/synthesize.md` now requires "raising X alone would change the plan" and bans "only change" phrasing. Re-run on 8 cases (`pilot/iteration14.json`): allocations, unallocated budget and metrics are identical to before; the phrasing is gone; the constraint-fidelity findings for 386, 434, 559 and 597 are gone; 75 and 189 now pass the judge.
  - **Judge disagreement or completeness (not changed):** case 161 "randomization not established" contradicts the `ab_tests` export, which states eligibility was established before randomization. The stock-contingency findings (158, 364) ask for a caveat on data the packet does not contain. The rest are completeness points: unstated three-day windows, missing alternative comparisons, test pricing the request does not supply.
  - **Still open:** case 457 labels each of two receipt reports as controlling for pooled totals; case 409 may misread a handoff note; the remaining `comparison_validity` and `test_and_deliverables` findings on iteration 14 (273, 386, 434, 559, 642) are completeness.
- The judge found no allocation error in any of the 30 cases. That is a judge opinion, not an independent proof; the independent SQLite spot checks by Codex remain the allocation evidence.
- `evaluator/artifacts.py` now fails a checkpoint whose code hash, policy version or model differs from the manifest (F03). `scripts/usage_summary.py` warns when totals are a lower bound because killed calls report no usage (F05).

## Not yet verified
- Iteration 10 judge completed on 2026-12-26 (quota returned): 546 PASS; 575 non-pass findings are wording about the deck credit (tracked); 505 objected that Florida has no ad-limit row, which contradicts the worked answers (53 funded pairs in the 37 samples have no ad-limit row), so it is a judge limitation and the judge policy now states the convention.
- Judge now covers iterations 1-7 and 9 (iteration 4 completed after the window reset; 5: 22 non-pass findings over 8 cases; 6: 28 over 12), all in the known classes (completeness, categorical-prohibition wording, missing frames) except case_642, fixed above. Iterations 8 and 9 are deterministic only.
- Independent Codex release review (`docs/RELEASE_REVIEW_HANDOFF.md`): not started.
- A coherent release-candidate run on frozen code: done for the 30-case set and 37 samples (above); the judge covered the 30-case set only, and the prose change after that run was re-run on 8 cases, not on all 30.
