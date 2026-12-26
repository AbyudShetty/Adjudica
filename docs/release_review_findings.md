# Independent release review

Reviewed `53c3f1f` against root `0860318`, including the evaluator's pre-restructure history under `code/evaluation/` and its current history from `b10ede7`. Static inspection found no evaluator import of `campaign_agent`. The evaluator uses its own dataset reader, measurements and solver. Some of its checks nevertheless trust decision inputs supplied by the agent, as detailed below.

The offline suite passed **200 tests, with one live smoke test skipped**, using the requested `torch` interpreter with Python 3.12, bytecode generation disabled and the pytest cache plugin off. I replayed the deterministic evaluator in memory with its report writer disabled. All reproductions below used saved artifacts, synthetic in-memory changes or mocked process results. The dataset, runs and traces were left intact.

## Decision-affecting

### D01. A model can invent a pending bound that both engines accept

**Severity** — decision-affecting

**Evidence** — In `run-20261224T121043Z-d7bba575/cases/case_643.json`, keep the assessment's genuine quotes, set `known_numerator=0`, `max_additional=0` and set `reason="0 known, 0 additional, denominator 100"`. `validate_spec` returned no failures and the solve switched $140 from `ad_107` to `ad_191`. The request establishes one known misroute and two potentially additional misroutes, so the actual worst case is 3%, over the 2% ceiling. With the changed spec and allocation, evaluator `semantics.binding_cues`, `decision.feasibility` and `decision.optimality` each passed. `campaign_agent/spec.py:363` searches an unordered set of numbers in quotes plus the model's reason. `evaluator/decisions.py:118` takes the two counts from the submitted assessment. Both accept role swaps and unrelated numbers, and the evaluator helper also accepts negative counts if their sum fits.

**Why it matters** — A correct arithmetic calculation on fabricated inputs can authorize spend and appear independently verified.

**Proposed fix** — Establish a typed bound from controlling, cutoff-visible text. Bind the adjudicated numerator, unresolved maximum and fixed denominator to the same metric, delivery and cohort. Exclude model-authored reasons from proof. Independently extract or verify the three values in the evaluator. Hold if any part is unsupported. Add the case 643 mutation and role-swap, unrelated-quote and negative-count tests.

### D02. Production and evaluator disagree about which cohorts a bound can clear

**Severity** — decision-affecting

**Evidence** — `campaign_agent/metrics.py:156` accepts a null-numerator report with a denominator and counts even when its status is `unavailable`. Removing `settles_on` from the pending row in the D01 reproduction still let the agent fund it. Conversely, the agent requires all bound components to have the same `window_days` at line 193, while `evaluator/decisions.py:114` and `:118` can clear a bound spanning incompatible windows. A 7-day pending 0–5/100 and a 14-day confirmed 10/100 yielded evaluator `True` at a ≥5% floor. The matching-window formula itself is sound: with case 643's real 1–3% bound, the agent cleared a ≥1% floor and held at ≥2%.

**Why it matters** — Availability and compatible cohorts change the population admitted to the solve. The evaluator can certify a pair the production pooling policy would hold.

**Proposed fix** — Require a selected, genuinely pending report for each bounded component, a positive fixed denominator and compatible windows across all selected deliveries. Independently reject unknown or incompatible components before testing the adverse endpoint. Exercise both inclusive operators, multiple confirmed and pending deliveries, one missing component and mixed windows in both paths.

### D03. Model authority and pooling flags bypass a pending or retired record

**Severity** — decision-affecting

**Evidence** — With the iteration 7 case 189 spec, changing the `secondary-report_2517` assessment to `not_authoritative` and writing “This audit was withdrawn” as the reason passed validation and shifted $130 to `ad_140`. Alternatively, change that assessment to mark older `secondary-report_2518` as `controlling` and `final`, keeping the quote about using the *latest* report. This also passed and funded `ad_140`. The request requires deferral. The guard accepts model-written keywords, and `select_report` prefers a model-designated controlling row to a newer one. In a separate in-memory case 643 variant with a second, settled Spanish delivery, excluding the original pending delivery on the unrelated quote “Both English and Spanish arms used the same video” passed validation and shifted $140 to the Spanish ad. In a case 189 variant, changing the selected outcome definition to an explicit dashboard placeholder and dropping assessments still let that record drive funding. See `campaign_agent/spec.py:346`, `campaign_agent/metrics.py:65`, `:74`, `:122` and `evaluator/receipts.py:55`.

**Why it matters** — The original case 189 decision error remains reachable. The evaluator's latest-series receipt check caught the historical error, but the agent can still issue the allocation. The same checker can reject a legitimate exclusion because it requires a selection for every raw delivery and cannot verify the exclusion's basis.

**Proposed fix** — Require record-specific evidence for authority overrides, maturity promotions and eligibility-relevant delivery exclusions. Apply explicit latest-only directives before general authority preferences. Recognize explicit retired or placeholder status from controlling raw evidence. Validate each exclusion against its cohort and purpose on both sides, including the difference between A/B analysis and rollout eligibility.

### D04. Missing hard constraints can survive repair as warnings

**Severity** — decision-affecting

**Evidence** — In case 333 of `run-20261223T131651Z-db29546e`, an empty spec exposed coverage gaps for the shared $135 cap. Solving that spec allocated $85 to `ad_72` and $65 to `ad_71`. The saved cap-aware allocation was $85 and $50. `campaign_agent/interpret.py:310` hardens invalid items already present, then emits remaining `coverage_gaps` as medium warnings. `campaign_agent/agent.py:102` can classify the result as `ok` because warnings alone do not affect status. This contradicts the fail-closed description in `README.md:72`.

**Why it matters** — A bounded repair that never encodes a cap can leave the original unsafe spend in the output.

**Proposed fix** — Convert unresolved material cues into scoped holds, using an all-case hold when scope cannot be established. Test omission after the last interpretation turn, including case 333 with both dated caps.

### D05. Bookings bypass two placement checks

**Severity** — decision-affecting

**Evidence** — `campaign_agent/spec.py:639` applies typed per-placement rates and zero remaining capacity to divisible candidates. The booking loop at line 677 omits both, and line 771 skips per-placement rates during aggregate lowering. In memory, a $130 historical-rate booking on case 189's otherwise eligible `ad_139` funded $130 with an effective `remaining_capacity=0` and a positive dollar cap. Divisible spend correctly held on the same data. A separate signed-count booking with 0/130 projected and an explicit ≥82% projected per-placement requirement also funded $130. Both specs validated. Evaluator `decisions.py:294`, `:373`, `:414` applies these checks to its booking choices.

**Why it matters** — Changing the commercial form can authorize the same blocked placement or a projected cohort that fails the client floor.

**Proposed fix** — Apply zero-capacity and per-placement checks to every booking component, with the evidence basis determined by the constraint. Test single bookings, bundles and mixed buys, including missing projected denominators.

### D06. An inconclusive media result can unlock spend

**Severity** — decision-affecting

**Evidence** — `campaign_agent/obligations.py:151` checks IDs, status and window coverage. It does not require an answer about the controlling feature. `grounded` at line 171 accepts a citation anywhere in several spec collections. For case 86 I used correctly keyed, full-window fixture observations whose only feature was `unclear`, and cited them solely in `not_a_constraint` obligations. `enforce_obligations` passed the eligibility obligations and the solve allocated $160 to `ad_208`.

**Why it matters** — An observed window says where the model looked. When approval depends on content, an inconclusive answer does not establish eligibility.

**Proposed fix** — Require a decision-specific disposition of each controlling feature and a citation attached to that placement's eligibility decision. Treat missing or unclear required features as unresolved. Test otherwise valid observations with unrelated questions, negative or unclear answers and unrelated citations.

### D07. A provider-declared failure can be saved as a result

**Severity** — decision-affecting

**Evidence** — A mocked Codex stream containing schema-valid final JSON followed by `turn.failed` (“connection dropped”), no `turn.completed` and exit code 1 returned `status="ok"`. `campaign_agent/llm.py:380` records the error but only rejects it when the final item is absent at line 405. The CLI saves any result returned by the case runner at `campaign_agent/cli.py:148`. Copilot has related acceptance logic at `llm.py:560` and `:579` when assistant content exists. The tested transport-exception path covers a raised `ProviderUnavailable`, which these adapters need not raise.

**Why it matters** — A partial but schema-valid response can enter the benchmark, and resume will keep its checkpoint.

**Proposed fix** — Define a successful terminal event for each adapter, give explicit failed turns precedence, and require that the final response belong to the successful turn. Reproduce the final-message-then-failure sequence through the case runner and assert that no checkpoint is written.

### D08. An inactive replacement can remove a live cap

**Severity** — decision-affecting

**Evidence** — `campaign_agent/spec.py:565` builds the superseded ID set from all cap versions before filtering for approval and effective date. In the saved case 333 spec from D04, I added a copy of the active $135 cap with a new ID and both older IDs in `supersedes`. When the copy was marked unapproved, or separately given a 2027 effective date after the 2026-05-19 cutoff, validation returned no failures. In both variants the total rose from $135 to $150. `evaluator/decisions.py:449–459` filters versions before applying supersession.

**Why it matters** — A draft or future term can affect current allocation by removing a restriction, even when its own amount never enters the model.

**Proposed fix** — Resolve supersession only among controlling versions that are approved, published and effective for the commitment. Require record-specific evidence for the supersession link and effective date. Add fixtures proving the current cap survives an inactive replacement and changes when the replacement takes effect.

## Factual

### F01. Sensitivity can say a binding MILP cap makes no difference when lifting it changes the plan

**Severity** — factual

**Evidence** — Use budget $2,500, divisible `A` with a $100 ad bound and one outcome per dollar, and booking `B` costing $2,001 for 3,000 outcomes. Add shared row `A + 2001*B <= 100` and floor `A + B >= 0`, with `B` binary. Using the fixture model helper and HiGHS, the base result was `A=100`, and `relaxation_effects["cap:shared"]` was `False`. Removing only that row selected `A=100, B=1`. `big(100)=1100` cannot admit the block. A second solve with `-B >= 0` binding verified that the floor key is absent even though removing that row admits the block. A booking can also be excluded by a *slack* cap, such as `2001*B <= 100` when only `A` is funded. That cap is never checked. See `campaign_agent/optimize.py:224` and `prompts/synthesize.md:37`.

**Why it matters** — The prompt tells the model to treat absent and false keys as evidence that a single change would not help. The latest prefix fix correctly preserves an independent equal-valued cap in the ordinary case, but cannot resolve these omissions.

**Proposed fix** — Associate every relaxable limit with its actual rows and derived bounds. Remove its representations, or use a proven domain bound, and re-solve in either inequality direction. Include slack limits where discrete choices can change. Return an unknown result when the counterfactual is unbounded or the solve fails.

### F02. Receipt and comparison relaxations let wrong placement claims and rates pass

**Severity** — factual

**Evidence** — On the evaluator's case 01 comparison fixture, retaining the correct $110 receipt for `ad_13/scope_29` and $55 receipt for `ad_12/scope_110`, the rationale “ad_12 in scope_110 gets $110 and $55” passed `claim_checks`. The other receipt's mere presence in the clause authorizes the exemption at `evaluator/receipts.py:372`. In `audit_comparisons`, “arm_01 had an uninstall rate of 99%” failed, but adding “a lift of 900%” made it pass. “Within arm_01, delivery_03 had a rate of 99%” also passed. `evaluator/semantics.py:290` suppresses all percentages in the clause.

**Why it matters** — Passing the number and entity checks independently can certify a sentence that attributes the wrong value to an arm, delivery or placement.

**Proposed fix** — Bind claims to individual value spans, their local entities and their statistic. Recompute relative lifts and delivery-level rates where supported, and mark unverified material claims for semantic assessment. Add the same-clause wrong-attribution tests alongside the existing positive tests.

### F03. Timestamp slack is too wide for millisecond claims and its positive test is vacuous

**Severity** — factual

**Evidence** — `evaluator/semantics.py:332` applies 50 ms to every fractional timestamp. For the 3,000 ms end of `video-segment_01`, a reference ending at 3.049 seconds passed and 3.051 failed, even though the former claims millisecond precision. The positive assertion in `evaluator/tests/test_evaluator.py:408` uses that same 3,000 ms fixture and renders 3.0 seconds, which is already inside the segment. Its 500 ms negative test also passes under the former zero-slack rule.

**Why it matters** — The intended tenth-second fix is unproved by that test, and higher-precision references can extend outside the served window.

**Proposed fix** — Match the displayed precision and rounding convention. Test a real tenth-second rounding overshoot, such as 3,051 ms displayed as 3.1 seconds, and reject an out-of-window millisecond reference.

### F04. Resume identity is incomplete and mixed provenance can escape the evaluator

**Severity** — factual

**Evidence** — `campaign_agent/cli.py:67` hashes agent source and prompts and compares the configured provider and model, but line 99 allows a legacy manifest with no identity. The code only fingerprints dataset contents on manifest creation and does not compare the requested case list on resume. Lines 115–175 trust intact checkpoint hashes for reuse and CSV assembly. A silent subset change can reuse the run directory and rewrite its CSV with a different case set. `--allow-identity-change` keeps the first manifest and adds no run-level transition record. Checkpoint provenance at `campaign_agent/agent.py:116` carries source and model information but no full prompt, route or input identity. Claude routing at `campaign_agent/llm.py:245` and cache keys at `:137` do not participate in resume identity. The evaluator checks artifact hashes and reconciles attempts to trace events, with no comparison of checkpoint code or provider provenance to the manifest.

**Why it matters** — A nominally single-version release can combine code, prompts, inputs or providers across quota windows. The default named-provider switch is tested and correctly refused for an identity-bearing manifest. The test does not establish the other guarantees in `docs/EXECUTION_PLAN.md:46`.

**Proposed fix** — Require a complete identity and stable case selection for ordinary resume. Fingerprint dataset bytes, prompts, decision code, provider configuration without secrets, and dependency versions. Verify checkpoint identity and record explicit override transitions in the manifest. Have the evaluator reject an unexplained mixture.

### F05. Attempt telemetry is lost or disagrees with the trace on failure

**Severity** — factual

**Evidence** — A mocked Claude `TimeoutExpired` containing a terminal result with seven input tokens returned empty usage. The timeout branches at `campaign_agent/llm.py:288`, `:371`, `:466` and `:545` discard process output before reading it or Copilot's usage file. An exception from `_invoke` also escapes before the ledger write at line 209. Lines 207–211 store detected throttling as `rate_limited` in the trace and `error` in the ledger. `evaluator/receipts.py:124` checks agreement. In the saved sample run, `att-41f2886e94b84f14` and other attempts carry conflicting statuses. Sample traces for cases 636 and 637 contain duplicate sequence numbers and duplicate `claims` and `case_end` events.

**Why it matters** — Paid failed attempts may disappear from cost evidence or invalidate a completed run's lineage. The saved files establish the trace defects but do not establish what caused their duplicate events.

**Proposed fix** — Record attempts at invocation with a common terminal status, preserve usage recoverable from partial output, and finalize tracing on every attempt exit. Serialize or isolate trace writes for case retries and verify the checkpoint against its unique trace on resume.

### F06. Saved artifacts do not support the release claims as written

**Severity** — factual

**Evidence** — The sample run `run-20261223T132409Z-cf42405f` still matches allocation and balance on **37/37**, as README says. The current deterministic replay returned **37 FAIL** because of the shared usage reconciliation error, with the additional trace and claim issues in F05. Its ledger has 101 ok and 11 error attempts, contrary to the “No call failed or was retried” sentence that also covers the sample row in `docs/EXECUTION_PLAN.md:16`. Iteration 3 replay reproduced 17 PASS, 11 PASS_WITH_WARNINGS and two mandatory `decision.optimality` failures due to `not_assessed` (cases 86 and 126). The stored iteration 10 judge report covers **all six** cases with at least one definitive finding per case and totals 21 pass, 13 fail and two not assessed. `docs/VALIDATION_LOG.md:21` describes a three-case interim state. `docs/EXECUTION_PLAN.md:43` calls judged cases verified-correct even though `docs/ACCEPTANCE.md:12` requires reviewed warnings and no mandatory semantic failures. Only the six-case iteration 10 among the documented runs had the current agent code fingerprint, beginning `5cbe17740563`.

**Why it matters** — Gold agreement, check coverage and verified correctness are different measurements. The historical 30-case run and the current six-case run do not together satisfy the coherent release-candidate gate at `docs/ACCEPTANCE.md:58`.

**Proposed fix** — Publish result counts tied to a specific code, prompt, evaluator and trace snapshot. Label mandatory unassessed cases and unadjudicated judge failures explicitly. Rebuild the release evidence on one final revision after fixes.

## Completeness

### C01. Experiment cue and fee narrowing can waive requested work

**Severity** — completeness

**Evidence** — `evaluator/semantics.py:24` and `:33` narrow fee and test recognition. With no proposed output, “Design an assignment plan for the next creative test” passed `audit_experiments`. “Price the test at $20 per arm and $5 for the readout once” parsed the per-arm price and missed the fee. On the 500 rows in the current scored CSV, the old and new question-only experiment patterns matched 162 and 112 respectively. This count excludes note-derived prices. The existing cue tests cover legitimate positive and historical negative examples. The existing fee test uses a direct “one-time $5 setup fee” rather than the changed branch.

**Why it matters** — An omitted proposal or underestimated test cost can pass deterministic evaluation, especially outside the judge sample.

**Proposed fix** — Keep explicit future-action cues even inside “for the next” constructions, and parse separately stated one-time fees with attribution to the proposed test. Add positive and negative cases that would distinguish the changed code from its predecessor.

### C02. Remaining evaluator relaxations need tests at their actual decision boundaries

**Severity** — completeness

**Evidence** — The following checks were reviewed in the history and current tests.

| Rule | What is covered and what is missing |
|---|---|
| `receipts.py:403`, sentence splitting | Positive regression for a numeric sentence ending and a decimal point. F02 is a distinct attribution failure after splitting. |
| `receipts.py:451`, retired funnel count | Tests accept the exact raw display value and reject a wrong value. They do not distinguish an explicitly labeled placeholder from prose presenting the same receipt as a confirmed result. |
| `semantics.py:38`, restrictive wording | Tests exercise the regex both ways. The check at line 154 can accept generic “needs” or “requires” without checking whether the quote authorizes prohibiting the selected placement. The negative test uses copy with none of the newly added words. |
| `semantics.py:185`, result date prefix | A positive date-before-label test exists. There is no paired case proving a rollout decision deadline in the same form does not set a test result date. |
| `decisions.py:271`, booking vectors and capacity clearance | Vector and overlap fixtures cover cap enforcement. An arbitrary nonempty vector can satisfy the independent complex-booking representation cue at `semantics.py:143`. There is no completeness check for omitted signed options. The dollar-clearance test checks the signed $55 example, and conditional notes are filtered. The clearance regex at `decisions.py:302` also matches “not authorized up to $55 of additional spend” when the amount equals the DB cap. |
| `judge.py:57–105`, policy | Remaining-budget, current clearance, pending values, half-even rounding, objective ordering and future-test triggers generally follow the documented policies. The monetary packet is tested, but the tests do not establish that the judge distinguishes those cases from genuinely cumulative caps, false bounds, a separate explicit test deadline or a no-row placement subject to a signed shared cap. The latest no-ad-row wording says the scope cap alone bounds spend. |
| `providers.py:363–380`, hooks and plugins | The mock asserts hooks are disabled and checks that the word `plugins` occurs. It does not require `--disable plugins` as a pair. Adapter revision stayed `codex/1` and identity excludes these flags, so unchanged judge requests can reuse pre-isolation receipts through `judge.py:267–276`. |

**Why it matters** — A passing fixture or saved semantic receipt may provide no assurance about the newly allowed case. The fixtures exercise packet construction, selected parsing, solver behavior and synthetic provider protocols. Actual model compliance with judge policy, CLI isolation, visual reasoning quality and synthesis prompt behavior are established only where the live artifacts show them. That includes correctly distinguishing test and rollout deadlines and placing the right ad beside each number in a multi-ad sentence.

**Proposed fix** — Test the effective audit decision with a supported example and a near-neighbor defect for each row. Bump or hash the judge adapter configuration into its cache key when invocation flags change. Treat ambiguous authority, coverage and material claims as requiring adjudication.

## Independent allocation spot checks

I joined the scored request CSV directly to SQLite case scopes, ads, deliveries, current ad limits, qualifying outcome reports and secondary reports using read-only connections. I applied the inclusive cutoff and checked each client's delivered pairs. For ordinary cases I pooled compatible reports, ranked exact outcomes per dollar, and applied the budget and remaining scope and ad caps. For the special cases I read the controlling request text, including the latest-only rule and the two Spanish audit bounds. I compared both amounts and balance to the checkpoint. This check covered allocation arithmetic and eligibility for these cases, with no inference from prose quality.

| Run suffix | Case | Independently expected allocation in USD | Balance | Comparison |
|---|---|---|---:|---|
| 5457bc92 | 141 | ad_101/scope_387 135 | 0 | Match |
| 5457bc92 | 175 | ad_140/scope_742 130 | 0 | Match |
| 5457bc92 | 191 | ad_118/scope_757 75 | 75 | Match |
| 5457bc92 | 205 | ad_63/scope_1392 85, ad_64/scope_1393 55 | 0 | Match |
| 5457bc92 | 231 | ad_25/scope_438 140 | 0 | Match |
| 5457bc92 | 289 | ad_136/scope_822 125 | 0 | Match |
| 5457bc92 | 328 | ad_117/scope_1409 90, ad_118/scope_1410 60 | 0 | Match |
| 5457bc92 | 342 | ad_101/scope_860 135 | 0 | Match |
| 5457bc92 | 372 | ad_118/scope_886 150 | 0 | Match |
| 5457bc92 | 385 | ad_98/scope_891 65 | 65 | Match |
| 5457bc92 | 398 | ad_135/scope_900 125 | 0 | Match |
| 5457bc92 | 453 | ad_98/scope_558 130 | 0 | Match |
| 5457bc92 | 465 | ad_37/scope_1431 57, ad_38/scope_1432 88 | 10 | Match |
| 5457bc92 | 491 | ad_132/scope_964 120 | 0 | Match |
| 5457bc92 | 600 | ad_63/scope_1445 50, ad_64/scope_1446 80 | 10 | Match |
| 5457bc92 | 90 | ad_09/scope_683 125 | 0 | Match |
| d7bba575 | 189 | ad_139/scope_415 130 | 0 | Match |
| d7bba575 | 642 | ad_191/scope_1462 140 | 0 | Match |
| d7bba575 | 643 | ad_107/scope_1464 140 | 0 | Match |
| bdf8a3e9 | 189 | ad_139/scope_415 130 | 0 | Checkpoint funded ad_140 |
| bdf8a3e9 | 642 | ad_191/scope_1462 140 | 0 | Checkpoint funded ad_107 |

## Overall verdict

**No.** Before freezing, require source-verified eligibility and report authority, fail closed on missing hard constraints and inconclusive media, enforce capacity and placement rules for bookings, and make the independent evaluator verify the inputs that unlock spend. Fix sensitivity reporting, terminal provider handling and resume lineage before relying on benchmark results. Then demonstrate the acceptance gates on one coherent final-revision validation run with intact artifacts, reviewed warnings and judge findings, and a repeat of the sample regression.

## Not checked

- No live provider calls, judge calls or 500-case run. I did not measure current quota, latency, provider behavior or model repeatability on the final revision. Python 3.10 was not rerun.
- The 21 raw-data spot checks are targeted and include two historical errors. I did not independently re-solve every saved case, reconstruct every booking contract, or adjudicate every brief, creative frame or semantic judge finding.
- I did not run a concurrent same-run resume, change on-disk dataset files or provider settings, or reconstruct the events that produced the duplicate sample traces. The resume findings are based on the identity and checkpoint code paths.

## Findings I considered and rejected, with reasons

- **Direct evaluator dependence on the agent package.** No import or dynamic loading of `campaign_agent` was found. D01 concerns trust in submitted spec data.
- **Reversed ≥ interval arithmetic.** The adverse endpoint is the low numerator for a floor and the high numerator for a ceiling. The case 643 boundary reproduction confirmed the inclusive floor. D01 and D02 affect admissibility and pooling.
- **Equal-valued rows always lift together.** The existing named ad-bound versus equal scope-cap regression genuinely checks both directions. The shared-cap counterexample in F01 persists because the lift is finite and checks only selected rows.
- **Ordinary visibility of records published after the cutoff.** The structured report and delivery paths filter dates before building the case packet, including peer deliveries. The fixture suite exercises inclusive cutoff and future-effective limits. The reproduced authority and status defects use visible rows.
- **All judge prompt and cue changes inherently weaken assurance.** Excluding completed tests and test drives from the future-test cue, explicitly recognizing a result date, and documenting half-even rounding and the distinction between historical and new spend have valid uses. The observed failures concern broader matching, weak boundary coverage and unsupported inferences.
- **Automatic provider-family fallback on the ordinary configured path.** The CLI constructs one adapter per invocation and modern identity-bearing manifests reject a configured provider change by default. The gaps in F04 concern routes, incomplete identities and overrides.
