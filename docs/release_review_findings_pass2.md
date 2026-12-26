# Independent release review, pass 2

Reviewed `d2a56aa` against `53c3f1f` and the first-pass reproductions. The requested `torch` interpreter ran **212 passing tests, one live smoke test skipped**. I used in-memory fixtures for interpretation, solver, subprocess and resume checks, with no production agent invocation or provider calls. I replayed the deterministic evaluator against the saved reports' run directories with report writing disabled. Static inspection still found no evaluator import of `campaign_agent`.

## First-pass reproduction results

| First-pass ID | Result on current code |
|---|---|
| D01 | **Original example fixed.** Case 643's invented `0,0` gets `fidelity.bound.secondary-report_2497`, the hardened plan keeps $140 on `ad_107`, and the evaluator rejects the altered allocation. The new `0,2` variant passes both engines. See D01 below. |
| D02 | **Original admissibility and pooling failures fixed.** Removing the settlement date blocks the pending candidate. Given a valid bounded pending report, evaluator returns `None` for 3- and 7-day windows and `True` with a compatible confirmed delivery. The first-pass ≥ comparisons now reject a bound at validation for either threshold by policy. See D01 for the consequences. |
| D03 | **Partly fixed.** Case 189's invented withdrawal reason is rejected, and its outcome placeholder is skipped in favor of `outcome-report_1931` (144 versus the skipped 84). The original projection of authority onto the older audit **still passes with the original quote** and funds `ad_140`. The original case 643 pooling exclusion on the same-video quote is rejected and the hardened plan funds `ad_107`. A genuine but unrelated cue still changes spend. See D02. |
| D04 | **Original empty spec fixed through interpretation.** The fixture interpreter returned `coverage.uncovered_cap` and the case 333 plan spent $0. A quote alone still allows $150, and a valid current-cap-only spec for case 386 holds $140. See D03. |
| D05 | **Both original cases fixed.** Case 189's booking with zero remaining capacity and its separate 0/130 projected booking against a ≥82% floor both spent $0. The booking without those constraints spent $130. An unverified replacement can still disable the request gate. See D05. |
| D06 | **Original all-unclear fixture fixed.** Case 86 spent $0 with all-unclear or empty features. Adding one definitive answer about an unrelated feature, or a negative answer on the required feature cited in an unrelated item, restored the $160 allocation. See D06. |
| D07 | **Original explicit failed turn fixed for both adapters.** A valid final message followed by `turn.failed` returned `error` on Codex and Copilot, including when a completed event was also present. Missing completion and other error sequences can still pass. See D07. |
| D08 | **Both original inactive replacements fixed.** Unapproved and future-effective copy variants both kept case 333 at $135. An active self-supersession drops the cap. See D04. |
| F01 | **Partly fixed.** The shared-cap MILP now returns `True` for the original binding and slack examples, in agreement with row removal. The ≥ rate floor still has no key. The prompt now treats absence as unknown, so that omission no longer asserts a negative. Budget-only and typed capacity examples still yield a wrong `False`. See F01. |
| F03 | **Original example fixed.** Against a 3,000 ms end, 3.049 and 3.051 seconds are both rejected when both endpoints use millisecond precision. A 3,051 ms end displayed as 3.1 seconds passes the new positive regression. A mixed-precision range still accepts the original wrong end. See F02. |
| F04 | **Partly fixed.** The resume guard refused a missing identity and changed nonempty selection, dataset hash, code hash, prompt hash, provider and declared model. A matching resume reached provider setup, where my mock stopped it. An authorized selection change wrote a transition in memory. Changed route and an empty manifest case list both reached provider setup. Evaluator still accepts inconsistent provenance. See F03. |

## Decision-affecting

### D01. Bounds still borrow unrelated numbers and can reject equivalent proof

**Severity** — decision-affecting

**Evidence** — In the case 643 iteration-7 checkpoint (`d7bba575`), keep its genuine routing-audit citations, append “The comparison creative had 0 image edits” to the in-memory request, and propose `known_numerator=0, max_additional=2`. Validation passed and $140 moved from `ad_107` to `ad_191`. The evaluator marked the Spanish bound cleared and passed feasibility and optimality for the altered allocation. The controlling audit still says one known misroute and two unresolved, so 3% breaches 2%. Both implementations collect an unordered set of integers from the whole question once any exact-case substring is cited. Neither binds the roles or the report identity, and neither checks the one-event-per-unresolved-member premise. In case 642's saved spec I replaced the bound's citations with “find the latest routing audit for the spanish delivery.” The normal quotation check accepted it but the bound guard rejected it, shifting $140 from `ad_191` to `ad_107`. Exact capitalization of that same short excerpt restored funding although it says nothing about the counts. Also, the interpreter prompt allows bounds backed by signed notes and describes inclusive operators. The code accepts request citations only and rejects all floors, including when the lower endpoint alone suffices. See `campaign_agent/spec.py:241`, `:399`, `evaluator/decisions.py:126`, `:141` and `prompts/interpret.md`.

**Why it matters** — The same rule can authorize a real threshold breach and block a documented exception because of citation formatting. The saved case 642 and 643 results remain correct under the original inputs, including the two-case current-fingerprint run.

**Proposed fix** — Bind the known count, remaining maximum, denominator and per-member maximum to a single visible clause set and the report's metric, delivery and cohort. Apply the same quote normalization throughout and verify those roles independently in the evaluator. If ceilings are the supported policy, document that restriction consistently and make unsupported floors explicitly unassessed. Otherwise use the low endpoint for floors. Add the unrelated-zero and equivalent-capitalization reproductions.

### D02. Authority and exclusion cues still select the wrong evidence

**Severity** — decision-affecting

**Evidence** — In case 189's iteration-7 spec, switch the pending audit's assessment to older `secondary-report_2518`, `controlling/final`, and retain the genuine text “Use its latest published snapshot even if reconciliation is pending.” `CONTROL_CUE` matches “reconciliation”. The hardened plan still spends $130 on `ad_140`, against the explicit deferral directive. Separately, marking latest `2517` as `not_authoritative` and citing “Signed review replacing the cumulative snapshot” from **a different ad's outcome report** (`outcome-report_1934`) also passes and funds `ad_140`. In case 355 of `5457bc92`, exclude `delivery_709` citing “mutually exclusive assignment roster” from `ab-test_355.held_fixed`. `EXCLUDE_CUE` matches “exclusive”. With the actual saved media receipts, validation was clean and $130 moved from `ad_187` to `ad_139`, even though the raw note says the two treatment batches had disjoint subjects. Conversely, the raw case 52 evidence (`ab-test_52`, `delivery_623`, a saved case in `a1920fbb`) says the supplemental batch reused shoppers from the assigned panel. Quoting that exact sentence to exclude it fails, while quoting the weaker label “Refill delivery under the treatment label” passes. That is a false rejection of a comparison exclusion, with no rollout hold because that delivery's scope is already ineligible. Finally, a case 189 variant that says “This is not a dashboard placeholder” switches the selected signed count from 84 to the old 144. See `campaign_agent/spec.py:157`, `:371–398`, and `campaign_agent/metrics.py:17`, `:68`.

**Why it matters** — The original latest-only bug survived intact. Causal-comparison exclusions and rollout pooling need different authority. The triage description of the evaluator is reversed for this path: `measurements` returned identical results with and without the case 355 exclusion, and `receipts.report_selection` failed because it expected both series for the excluded delivery. It does not trust an exclusion or have a path to certify an independently justified one. See `evaluator/decisions.py:74` and `evaluator/receipts.py:44–82`.

**Proposed fix** — Bind authority to the affected series and predecessor/successor, with explicit latest-only directives taking priority. Distinguish negations and unrelated sources. Represent comparison exclusions separately from rollout exclusions and verify that the quote relates to the specified delivery and reason. Have the evaluator independently check a typed exclusion receipt before changing its delivery set. Test the real case 355 and case 52 near-neighbors.

### D03. Cap coverage treats citation as enforcement and history as binding

**Severity** — decision-affecting

**Evidence** — In case 333, I added the exact $158 and $135 shared-cap sentences as objective sources in an otherwise empty spec. With the fixture interpreter, no coverage failure was emitted and the solve spent $150 instead of the permitted $135. `uncovered_caps` also accepts an amount from any scope, ad-limit row or typed cap regardless of scope or effective status. In case 386 (`d7bba575`), I kept its current, correct $140 cap and removed the historical $148 cap and references to the old amount. The saved allocation spends $80 on `ad_107` and $60 on `ad_108`. Replaying the restricted spec through the interpreter held the entire $140 for the unencoded $148, which the request dates before the controlling revision. See `campaign_agent/spec.py:528–542` and `campaign_agent/interpret.py:310–322`.

**Why it matters** — Adding a citation can unlock overspend without any constraint reaching the solver. Conversely a valid implementation of the controlling terms can lose all allocation.

**Proposed fix** — Check coverage of each independently identified current cap by its amount, footprint, aggregation and controlling dates, against the rows the solver will enforce. Retain historical evidence for audit only. Hold the affected placements if an applicable cap still cannot be encoded.

### D04. Active cap supersession can erase every binding version

**Severity** — decision-affecting

**Evidence** — In case 333's saved spec, set the active $135 cap's `supersedes` to list its own ID and the old $158 cap ID. The spec validated cleanly and funded $150. `_select_cap_versions` removes both IDs and emits no row or blocking obligation. Inactive replacements now correctly remove neither. See `campaign_agent/spec.py:618–632`.

**Why it matters** — An invalid active version graph silently grants more spend. This is independent of the already fixed inactive-predecessor ordering issue.

**Proposed fix** — Validate supersession targets, evidence, chronology and acyclicity. A malformed group must preserve a verified controlling cap or hold the affected scope. Test an active authorized replacement, the inactive controls and a self-loop or cycle.

### D05. A rate override still admits bookings outside the override's scope

**Severity** — decision-affecting

**Evidence** — In case 189, I added a signed-count $130 booking for the pending `ad_140` and a confirmed per-placement ≥82% rule for **only** `ad_139`, citing the actual floor and setting `replaces_request_default=true`. Validation passed and booked the full $130 on `ad_140`. The flag disables the request gate globally, while the per-placement rule tests only its selector. The independent evaluator computes replacement per active selector. A separate case 440 variant, with one booked option and signed 0/0 projected secondary counts, a projected portfolio rule and the replacement flag, validated and spent $138. The aggregate lowering treats 0/0 as a zero row and blocks only null coefficients. As a positive control, adding an explicit, sourced confirmed ≤10% placement rule to unmodified case 440 still selected the $138 booking. See `campaign_agent/spec.py:689`, `:754–766`, `:836–856` and `evaluator/decisions.py` under `build_problem`.

**Why it matters** — The hardened booking branch still permits a pending placement with no governing secondary gate and an unmeasurable projected-rate cohort.

**Proposed fix** — Validate that an override preserves the controlling request scope and comparator and apply it only where it governs. Require a positive denominator and a numerator between zero and that denominator for all rate-constrained booking components, or explicitly verify the authorized aggregate cohort. Exercise signed and historical candidates, split selectors and unsupported projected counts.

### D06. Media coverage still confuses an answered question with approval

**Severity** — decision-affecting

**Evidence** — In the case 86 fixture, a definite “yes” on “camera present” beside an unclear required cue, or a definite “no” on the required cue, satisfies `covers`. Citing that observation only in `not_a_constraint` items satisfies `grounded` and spends $160. A receipt with no `features` key also passes `covers` in memory. The media response schema normally requires that field, so the missing-key test proves a guard gap, with no claim that a conforming provider can omit it. In the saved iteration-3 case 86, `media-obs:7e37eb66bd17` reports the rider holding the bar with frame times. Retaining observation text, timestamps and all citations but giving its funding ad schema-valid empty feature arrays turns the saved $160 into a full hold. See `campaign_agent/obligations.py:151–180` and `campaign_agent/interpret.py` under `enforce_obligations`.

**Why it matters** — A definitive answer unrelated to the signed requirement clears funding. A clear frame-backed answer encoded only in prose is discarded.

**Proposed fix** — Give every eligibility requirement a stable ID and a typed disposition keyed to its trigger, exact expanded placement, and delivery or image asset. Count a spec item as deciding the placement only if it links that requirement ID, applies to that pair, and either records verified satisfaction or lowers to a prohibition or hold on the same pair. An assessment, a price cap or a general narrative obligation cannot clear it. For approval, require frame-linked evidence for all required predicates including order where relevant. For a definite failure, record exclusion. For unclear or conflicting findings, retain the scoped hold. Accept the existing paths for satisfying evidence: a supported feature with frames, or an explicit frame-backed observation excerpt mapped to the same predicate, recovered by a bounded repair when needed. Reuse the same image observation across placements only where every controlling predicate and asset match. A pair already excluded by an independent hard condition needs no positive media approval to remain excluded, though an evaluator may still need the media to assess another viable alternative.

### D07. Provider adapters still accept incomplete turns and disagree on generic events

**Severity** — decision-affecting

**Evidence** — Mocked JSONL with a schema-valid agent message and no `turn.completed` returned `ok` for Codex at exit 0, including when followed by a generic `error` saying the connection dropped. Copilot returned `ok` for a valid assistant message and exit 1 with neither a completion nor an explicit failure event. That directly contradicts the triage's claimed nonzero-exit rule for Copilot. Both reject the original explicit `turn.failed` fixture. Both accept completed turns followed by a nonzero exit in the mock. Copilot also rejects a completion that follows a generic `error` event, even when the final message is valid and exit is 0. I did not establish that a live Copilot binary emits generic nonterminal errors followed by success. See `campaign_agent/llm.py:373–415`, `:552–588` and the CLI checkpoint boundary at `campaign_agent/cli.py:148–162`.

**Why it matters** — An incomplete final-looking message can become a durable checkpoint. If Copilot can recover from a generic event, treating every such event as terminal can discard a valid result.

**Proposed fix** — Use a provider-specific terminal-state parser. Require authenticated completion of the same turn as the message, reject its explicit failure, and allow a later process exit only once successful completion is established. Add positive and negative mocked streams for each adapter, including a recovered nonterminal diagnostic if supported by real protocol evidence.

## Factual

### F01. Sensitivity still emits false negatives for budget and unit capacity

**Severity** — factual

**Evidence** — With one uncapped divisible candidate and only a $100 budget row, `relaxation_effects` returned `{"budget": false}`. Raising the actual model budget and its row to $200 funds $200. The probe leaves `model.budget` unchanged, so `_solve_stages` retains the implicit $100 variable bound. A $50 model with a $20 block that produces 10,000 outcomes and `capacity:cap` limited to 100 also returned `False`. Removing that row selects the block. The dollar-derived lift raises the outcome cap only to 1,100. The original $2,001 block now enters when either binding or slack shared dollar cap is relaxed. Rate floors remain outside the tested row set. See `campaign_agent/optimize.py:84–87`, `:224–247`.

**Why it matters** — A false result is presented as evidence that more budget or capacity would have no effect.

**Proposed fix** — Define which limits are supported and remove their explicit and derived restrictions together, or choose a bounded change in the correct units. Preserve equal-valued independent limits. Emit unknown if a limit is unsupported or the counterfactual solve is uncertified. Check budget-only and outcome-cap models in addition to the booking tests.

### F02. A coarse timestamp weakens another endpoint's precision

**Severity** — factual

**Evidence** — Against `video-segment_01` ending at 3,000 ms, `00:00.000-00:03.049` correctly fails, but `00:00.0-00:03.049` passes. The evaluator computes one slack value from the least precise fractional timestamp in the entire reference. The new 3,051 ms fixture rendered to 3.1 s passes as intended. See `evaluator/semantics.py:310–335`.

**Why it matters** — A millisecond claim can lie outside the cited window because a different value is displayed in tenths.

**Proposed fix** — Parse each timestamp with its own precision and format convention. Apply rounding tolerance only to that value and check range order and coverage separately.

### F03. Resume still admits undetected identity differences

**Severity** — factual

**Evidence** — In the intercepted CLI guard, a changed `ANTHROPIC_BASE_URL` reached the provider-setup boundary with the same manifest identity. So did a manifest with `case_ids: []` and a nonempty current selection. A case-selection override wrote an in-memory transition containing “case selection”, with neither the old nor new case IDs. Evaluator `manifest_checks` still returned `run.manifest=pass` when I changed the iteration-7 manifest's nested provider and code identity while leaving its actual artifacts intact. Neither checkpoint compatibility nor transition validation is part of that check. See `campaign_agent/cli.py:57–114`, `campaign_agent/agent.py:116–149`, `campaign_agent/llm.py:137`, `:245` and `evaluator/artifacts.py:27–70`.

**Why it matters** — A quota-window resume can reuse checkpoints across different routes or assemble a differently scoped submission while retaining the original manifest. The normal check now protects declared model, source, prompts and input bytes.

**Proposed fix** — Compare case lists including empty or missing values, provider route/configuration fingerprints without credentials, and the dependency environment. Record complete old and new identities and case selections when an override is actually used. Reconcile each checkpoint and its attempt ledger against the manifest or an explicit transition. Use the same identity for development cache validity.

### F04. Two attribution exemptions still pass wrong prose

**Severity** — factual

**Evidence** — I reran the first-pass F02 fixtures. With the correct $110 and $55 receipts, “ad_12 in scope_110 gets $110 and $55” still passes `claim_checks`. “Arm_01 had an uninstall rate of 99%” fails on its own, but appending “a lift of 900%” passes. “Within arm_01, delivery_03 had a rate of 99%” also passes. See `evaluator/receipts.py:372` and `evaluator/semantics.py:290`.

**Why it matters** — The deterministic pass can hide a material factual error, especially for cases outside the judge sample.

**Proposed fix** — Bind each numeric span to its own statistic and entity. Verify a delivery value against that delivery and a lift against both arms. Mark a material claim unassessed when its basis cannot be established locally.

### F05. Recoverable usage is still discarded

**Severity** — factual

**Evidence** — A mocked Claude timeout carrying a final result with seven input tokens, two output tokens and $0.01 again returned empty usage. The timeout branches return before parsing partial output. Exceptions escaping `_invoke` can bypass the usage write at `campaign_agent/llm.py:204–212`. Throttled attempts now use the same status in the trace and ledger code. The saved sample artifacts still replay as 37 deterministic FAIL, with all 37 worked allocations and balances matching. The shared usage check fails, and historical cases 636 and 637 still have duplicate trace events. See `campaign_agent/llm.py:288`, `:371`, `:471`, `:550` and `run-20261223T132409Z-cf42405f`.

**Why it matters** — Recorded totals undercount attempts with recoverable usage, and the old trace artifacts cannot establish clean sample provenance.

**Proposed fix** — Persist an attempt record at launch, parse usable terminal data and usage on timeout, and finalize status atomically for every exit. Keep usage and case eligibility decisions separate. Recollect the sample trace evidence after the fix.

## Completeness

### C01. The experiment cue still misses an explicit request

**Severity** — completeness

**Evidence** — The first-pass “Design an assignment plan for the next creative test” still gave a deterministic experiment pass with no proposal. A direct follow-up A/B test request correctly failed under the same fixture, and “Review the A/B report” correctly passed without a proposal. The first-pass fee example now extracts $20 per arm and $5 once. See `evaluator/semantics.py:26–36`, `:179–208`.

**Why it matters** — A requested future design can disappear from output without a deterministic finding.

**Proposed fix** — Detect explicit design, recommendation and assignment-plan requests even when written with “for the next”. Keep the historical-test negative fixture and test the full audit with and without a proposal.

### C02. Some regression tests still miss the changed boundaries

**Severity** — completeness

**Evidence** — The new bound tests deny count swaps in a single fixture whose numbers happen to be distinct, but miss the verified unrelated-zero mutation. The earlier refill-pooling test (`tests/test_milestone2.py:343`) compiles directly without `validate_spec`, and its source has no explicit quote. It therefore cannot cover the new exclusion guard. The media test at line 705 deliberately accepts any definitive feature alongside an unclear one. The first-pass restrictive-wording gap also remains: “The test requires randomized assignment” matches `REFUSAL` even though it cannot authorize a rollout prohibition. Tests still lack a paired result-deadline versus booking-deadline negative fixture and independently verified completeness of signed booking alternatives. The new precise timestamp test exercises a real rounding overshoot, the readout-fee test checks both prices, and the judge adapter revision now separates the `codex/1` cache identity from `codex/2`. Those parts of the triage check out.

**Why it matters** — A green suite can certify behavior below the guard or on a narrower fixture than the rule being released. The provider test does not run a live CLI, and model compliance with judge instructions is unmeasured here.

**Proposed fix** — Use the normal validation, hardening and lowering path in regression fixtures. Test supported and unsupported near-neighbors with the same cue words or numbers. Assert which record, placement and constraint reaches the solve, and cross-check the result with the deterministic evaluator where the rule has an independent implementation.

## Independent allocation spot checks

I joined `marketing_requests.csv` directly to the read-only scope, delivery, ads, limits and report SQLite tables. I used the inclusive publication and effective cutoffs and independently calculated the controlling outcome series, pooled rates and caps. For bookings I used signed quotes and floored the projected counts from historical spend. These 15 cases were absent from the first report's spot checks. Each allocation and balance matched `run-20261224T121707Z-5457bc92`.

| Case | Independently expected allocation in USD | Balance |
|---|---|---:|
| 59 | ad_101/scope_340 135 | 0 |
| 112 | ad_172/scope_204 120 | 0 |
| 124 | ad_114/scope_381 72 | 73 |
| 217 | ad_131/scope_1172 120 | 0 |
| 272 | ad_11/scope_463 125 | 0 |
| 355 | ad_187/scope_248 130 | 0 |
| 440 | ad_29/scope_556 138 | 7 |
| 479 | ad_181/scope_227 150 | 0 |
| 505 | ad_117/scope_975 75, ad_118/scope_976 35 | 40 |
| 520 | ad_13/scope_596 123 | 7 |
| 534 | ad_131/scope_1331 120 | 0 |
| 546 | ad_29/scope_1008 72, ad_29/scope_1009 35 | 38 |
| 561 | ad_67/scope_187 145 | 0 |
| 575 | ad_34/scope_1029 75, ad_34/scope_1030 35 | 40 |
| 587 | ad_58/scope_1351 135 | 0 |

In case 59 both bookings meet the cancellation ceiling. The 21-outcome `ad_101` reservation yields $46.65 net versus $26.00 on the 28-outcome alternative. In cases 440 and 520 the winning blocks project 19 versus 12 and 13 versus 8 outcomes respectively. Case 520 uses the signed 91-outcome snapshot.

I also screened 213 saved specs in the December 23–26 validation directories for uncovered caps, authority/count validation failures and changed allocations after deterministic hardening and media enforcement. The only changed allocation in that unchanged-spec replay was the previously invalid iteration-4 case 189. The false holds above come from targeted, evidence-grounded spec or receipt variations. The current-agent-fingerprint run `run-20261226T055717Z-97939fd7` has two correct bounded-cohort allocations and two deterministic PASS_WITH_WARNINGS. It covers the original case 642 and 643 inputs only.

## Overall verdict

**No.** Before freezing for the coherent validation run, close the observed allocation paths for unsupported bounds, authority and exclusions, absent or erased caps, scoped booking overrides and inconclusive media. Eliminate the reproduced false holds, and require trustworthy terminal responses and resume provenance. Keep affected evaluator claims unassessed until their independent checks are sound. The passing fixtures, 15 matching spot checks and two-case current run support those specific cases and cannot establish the release candidate's behavior across the validation set.

## Not checked

- No live provider, judge, production agent or benchmark run. I did not verify real CLI recovery-event ordering, subscription capacity, final-version repeatability or current frame recognition.
- I did not adjudicate every historical judge finding or every allocation. The spot-check sample was targeted, including ordinary cases, caps, pooling, a signed replacement and three bookings. The 213-spec screen reuses saved model interpretations.
- CLI tests use an in-memory filesystem boundary and stop at provider setup. I did not alter a real run, simulate concurrent workers, or determine the cause of the old duplicate traces.

## Considered and rejected

- **The revision still discards the live cap for any inactive replacement.** Both original inactive replacements kept the $135 cap. The remaining failure needs an invalid active supersession link.
- **The evaluator simply accepts exclusions supplied by the agent.** The case 355 test showed that it ignores the flag for measurements and rejects the omitted report-selection receipts. Supporting an independently justified exclusion is still open.
- **The original all-unclear media fixture still approves a placement.** It now holds. The reproduced bypasses use a different definitive feature or an unrelated citation. The positive approval path should preserve frame-backed evidence.
- **The original large-booking shared-cap example still returns false.** Both original shared dollar-cap cases return true. The current false results use a hidden budget bound or a non-dollar unit capacity.
- **The new timestamp round-up test passes vacuously.** Its 3.1-second endpoint is 49 ms past the fixture's 3,051 ms boundary. The remaining defect needs mixed displayed precision.
- **The old sample run failed allocation regression.** All 37 allocations and balances still agree with the worked answers. Its current failures concern trace, usage and other audit checks.
