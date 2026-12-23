# Independent architecture review

Historical design review of the architecture proposal

## 1. Executive assessment

Retain the separation between semantic interpretation, deterministic calculation, evidence-backed synthesis, and independent evaluation. The architecture is ready for a sample-only vertical slice after three design changes: isolate evidence at the cutoff before it reaches any model, validate the meaning and coverage of the decision specification, and select the optimization formulation from the constraints that actually apply. A single greedy allocator and a validator that accepts a well-formed quotation can both produce confident, feasible-looking recommendations that violate the request.

The independent sample replay matched **37 of 37 allocation maps and remaining balances**. For **270 ad-and-scope entries**, both metric values, both statuses, and the secondary verdict also matched. Scored inputs demonstrate materially broader decision semantics, including indivisible bookings, portfolio and market secondary constraints in the same request, dated shared caps, report authority, and footage-dependent approval. The review recomputed sample plans, inspected scored inputs and source records, and solved synthetic counterexamples. No scored plan or reference answer was computed or stored.

Severity reflects the effect on the outcome. **Critical** findings can invalidate an allocation or submission. **High** findings can materially change the decision or its support. **Medium** findings primarily affect reliability, cost, or diagnosability.

## 2. Independently verified findings

| Severity | Finding and practical impact | Evidence |
|---|---|---|
| High | The greedy replay used exact rational comparisons, latest visible outcome and secondary snapshots, individual eligibility, and nested caps. It matched all sample allocations by `(ad, scope)` and balance, without using the questions or briefs as decision inputs. The 270 count is the number of metric **entries**, yielding 540 value checks plus 810 status and verdict checks. This establishes the baseline for that slice. | [Reproduction](#appendix-read-only-sample-replay), [sample requests](../../dataset/sample_marketing_requests.csv), [worked plans](../../dataset/sample_output.csv) |
| High | The samples cover 34 cost-per-outcome, two net-value, and one outcome-volume requests. The scored mix is 418, 52, and 30 respectively. A case-insensitive request scan found 40 scored requests matching minimum-outcome language, 18 matching shared or combined-cap language, and 44 mentioning contribution. The corresponding sample counts were 0, 0, and 2. These are keyword counts and can miss paraphrases. Direct reading confirms additional semantics: `case_54` requires a whole block and floor rounding, `case_82` versions a shared cap, and `case_293` and `case_442` specify fixed bundles with different secondary scopes. | [Request files](../../dataset/) and scan patterns below |
| Critical | A case is the join boundary. I found 138 ad IDs appearing in deliveries for more than one non-null case. Of 57 unique request-to-delivery references across both request files, 40 target their own case and 17 target null-case scopes. An ad or campaign join alone can import other case reports or turn a peer benchmark into a funding candidate. | [Input join contract](../../problem_statement.md#input), `delivery_report`, `case_scopes`, `ads` |
| High | Notes are decision data. `ad-limit_819` and `_820` require inspection of the footage that played. `outcome-report_1664` names the signed qualifying report as controlling. `ab-test_219` describes audience expansion in the refill and post-assignment pacing in the retained treatment. These affect approval, numerator choice, and causal validity respectively. | `ad_limits.reason`, `outcome_reports.measurement_definition`, `ab_tests.assignment_method` |
| High | Actual playback inspection is necessary for some approvals. `delivery_1978` and `delivery_1979` point to the same JBL MP4 and different windows. I decoded eight frames from the original and observed the caption and mixed framing described in §6. A catalog-only or file-level judgment lacks the observations required by the signed handoff. | `video-segment_555`–`560`, `ad-limit_819`/`820`, [media guidance](../../problem_statement.md#match-the-creative-to-the-placement) |
| Medium | A compact case prefetch is practical. Across 500 scored requests the visible core contained 11/19/29/45 rows and 3,483/5,390/9,052/13,186 UTF-8 bytes at min/median/95th percentile/max. This includes the request and rows from all eight tables, with ads reached via deliveries or visible limits. It excludes brief text, separately referenced peer records, media bytes, model instructions and prompt overhead. Bytes do not establish provider-token costs. | [Profiling method](#appendix-profiling-method), proposal §2.3 |

## 3. Incorrect, incomplete, or unsupported assumptions

| Severity | Proposal assumption | Review correction and impact |
|---|---|---|
| Critical | Greedy with an LP cross-check covers allocation, and integer inputs imply integral solutions (§4.2, §6 C4). | Crossing constraints can defeat greedy and give fractional LP vertices. An LP also relaxes whole bookings and logical incompatibilities. Choose the solver from the compiled instance and verify the returned plan in the submitted unit. |
| Critical | The model can receive all snapshots tagged visible or future (§6 C1), and evidence after cutoff can be cited if labeled (§6 C7). | Keep post-cutoff records out of model prompts, tool responses, facts, cache keys for decision inputs, and evidence references. A future **event date announced by a visible record** can be cited as a schedule. A later publication cannot establish what was known then. |
| Critical | Drop a failed extraction and use a deterministic fallback (§6 C2/C7). | Dropping an unresolved cap, comparator, approval, or outcome definition can widen eligibility. Keep an unresolved obligation, block only the potentially affected decisions, evaluate the independently safe remainder where possible, and record an incomplete verdict if mandatory work remains. |
| High | A global confirmed per-placement secondary gate covers the cases, and a projection never establishes a gate (§4.1–4.3). | The fixed booking requests explicitly use combined projected counts for approval. One also adds a funded-market limit. Represent the scope and permitted evidence basis of each constraint independently. |
| High | Same event name plus latest snapshot is sufficient, and partial windows can be identified from the metric's typical duration (§1.5–1.6). | Use dated report authority, qualifying definitions and reviewed cohort. Several metrics have multiple recorded window lengths. A duration outlier is a prompt for investigation. Pending publication, missing evidence, an explicitly incomplete cohort, and a confirmed zero have different meanings. |
| High | The comparator is a universally applied threshold on every candidate with low history (§1.10 A2). | Preserve the qualifying phrase and provenance of an established baseline. Default to requiring proof per relevant option when there is no independently established exemption. See §7. |
| Medium | Every metric row corresponds exactly to all delivered pairs in eligible scopes, and the generated rationale is validated by checking whether its numbers occur in the facts sheet (§6 C7). | All worked samples follow that coverage, while the published guide asks for every pair that affects the decision. Preserve sample coverage and support decision-relevant exclusions and forecasts without implying eligibility. Check claims against subject, metric, comparator and evidence, rather than matching numbers out of context. |
| High | An LLM response cache could be included in the submitted archive (§6 C8, §10 Q5). | The submission guide explicitly excludes caches. Scored traces are required audit artifacts. Keep them out of the agent's input path. |

## 4. Mathematical correctness and counterexamples

### What the sample agreement establishes

For each divisible placement \(i=(a,s)\), let \(x_i\) be new USD spend. When all gates are separable and already decided, each item has a cap, each item belongs to one scope, and the only other cap is a common budget, the feasible cap family is laminar. Filling by descending nonnegative linear return per dollar has the usual exchange property. A lower-ranked dollar can be swapped into an available higher-ranked slot as long as the shared ancestor caps are respected. Sample `case_16` and `case_26` exercise pair and scope caps and ask for an order. No sample has multiple versions for the same pair. The sample replay did not need shared caps, binaries, aggregate rates, or semantic approval checks. Its success gives no coverage of those interactions. [Proposal §4](architecture_proposal.md#4-mathematical-formulation)

### Counterexamples and dataset exposure

These are synthetic instances and amounts. I checked the crossing, integer, aggregate, and utilization examples with SciPy HiGHS.

| Severity | Instance | Failure and exposure |
|---|---|---|
| Critical | Budget 2, item caps 1, `A+B ≤ 1`, `A+C ≤ 1`, returns `(6,5,5)`. | Greedy spends 1 on A, returning 6. The LP spends 1 on each of B and C, returning 10. These rows can be a scope cap and a cross-scope grouping. The dated shared cap in `case_82` spans Northeast and West Coast (`scope_1381`/`1382`) and must be enforced alongside each scope cap. The exact three-variable failure instance was synthetic. Fixed options and overlaps are explicit in `case_293`/`442`. |
| High | Three cap rows `A+B ≤ 1`, `A+C ≤ 1`, `B+C ≤ 1`, all weights 1. | The continuous optimum is `(0.5,0.5,0.5)` and the whole-unit optimum is 1. Integer right-hand sides are insufficient. No exact triangle was established in the release. Even one aggregate-rate row can yield a fractional vertex, and whole bookings are explicit in scored requests. |
| Critical | Two mutually exclusive, $10 whole blocks. A returns 9 outcomes, while B returns 8. With an item-specific contribution of $5 for A and $7 for B and a separate $1 incentive for both, projected net values are $26 and $38. A has the better count and CPO, B the better net. For equal $10 reservations forecasting 2.9 and 3.0 outcomes with net unit contributions of $6 and $5, unrounded nets are $7.40 and $5. Flooring changes them to $2 and $5, reversing the ranking. Treating the block as divisible can leave an unauthorized fraction booked. | Fixed quotes, floor rounding and signed terms appear in `case_54` and `case_36` and in finance notes. When the question says a displayed contribution already includes offer credits, subtract only distinct, applicable incentives. A historical proof threshold is a gate on evidence. Buying extra spend cannot supply missing confirmed outcomes. |
| Critical | Two $1 blocks expose 10 reviewed installs each. A produces three primary outcomes and two uninstalls, B produces two outcomes and zero uninstalls. | A alone violates an account-wide 10% limit. Both together meet it at `2/20`; rejecting A individually loses three projected outcomes. A separate 12% cap per funded market makes that combination infeasible if A and B are in different markets. This distinction is directly present in `case_293`/`442`. Neither a weighted average of reported percentages nor an average weighted by spend is generally valid. |
| High | $100 budget, A has room for $20 and 0.5 outcomes/$, B for $80 and 0.1 outcomes/$. | A alone yields CPO $2 and 10 expected outcomes. Filling both yields CPO about $5.56 and 18 expected outcomes. The cheapest ratio, most outcomes and most spend are different goals. In the first crossing-cap example, weights `(10,1,1)` illustrate the reverse trade-off: the best primary yields 10 with $1 spent, while the maximum spend of $2 yields only 2. The samples support filling eligible room for ordinary rollout, and the explicit primary wording governs cases with competing support and performance goals. |
| High | One report has a mature `1/20` return count; a second reports `0/5` for an explicitly partial window. A plant has capacity for two units but the projected purchase would require three. | Pooling the windows can create false confidence and funding above capacity can be impossible despite a good rate. Scored notes and requests contain incomplete or replaced evidence and operations limits. In the release, all 17 scored rows with a non-null capacity I observed have capacity and dollar cap both zero. The one sample capacity entry pairs 12 with a $55 cap. These records do not validate a generic capacity-to-spend conversion for positive counts. |

### Decision model and objective order

- **Variables and coefficients.** Use placement spend `x_i` for divisible purchases. Use a binary `y_j` for a signed booking, with a constant vector of spend, qualifying outcomes and reviewed-cohort counts by placement or market. Represent components of a bundle once and map them to all applicable cap rows. A signed complete block with the stated formula can be evaluated as `floor(price × historical outcomes / historical spend)` before creating its coefficients. Add exactly-one only when the request mandates a purchase and the evidence supports one. Otherwise allow no booking. Add overlap and at-most-one rows as applicable. Use exact published projections where supplied.
- **Constraint rows.** Global remaining budget, scope, pair and typed shared sums are separate. Enforce approval, delivery dates, compatibility and freshness with eligibility predicates first. A fixed minimum historical count is such a predicate. A **plan** minimum on projected outcomes, if requested, is a model row. For a valid positive-denominator aggregate upper rate `L`, impose `Σ(n_i − L d_i) ≤ 0` using confirmed or signed projected numerator and denominator coefficients in the authorized cohort. Reverse for a floor. Check denominator positivity explicitly for funded cohorts, handle no-spend as an empty plan, and add a separate row for each funded-market rule. Spend-based rate coefficients require evidence of both counts per unit spend and compatible cohorts. Use a capacity row on the exact affected units when the conversion is defined. A budget reserve is a separate constraint only when the request makes that reserve binding. Never book a proposed future test as rollout.
- **Primary.** `max_confirmed_outcomes` describes the event and quality of historical evidence; projected future count is `Σ r_i x_i` plus signed booking counts. Optimize this total within the permitted evidence model. For `net_value`, maximize total approved marginal contribution less applicable incremental incentives and spend, plus each fixed option's corresponding net, with the option to hold back. Honor explicitly requested positivity at the named level. For a true pooled CPO target with positive outcomes, minimize total spend divided by total qualifying outcomes. Under fixed supported spend that is equivalent to maximizing those outcomes. Under variable spend, use a linear-fractional transformation or repeated linear solves over a positive-denominator domain; enumerate small discrete choices or use a parametric MILP if needed. Honor a stated selection rule such as comparing complete fixed options on primary rather than filling spend first. Keep the historical decision metric separate from projections and from solver scoring.
- **Utilization policy.** The opening brief asks where the next dollar should go and to leave unsupported spending unallocated. It does not specify a universal utilization-first or ratio-first hierarchy. Samples `case_16` and `case_26` fill supported incremental room; `case_636` and `case_637` explicitly book rollout first even when it leaves a proposed test short. For ordinary divisible CPO rollout with no special instruction, use that sample-supported interpretation: maximize **supported rollout spend**, then maximize outcomes at that spend, and disclose the assumed ordering. When the request calls for a specific primary optimization over competing feasible plans or for a fixed offer, make that primary criterion first. For count and net, use the stated objective first. Use requested spend priorities or approved booking tiers explicitly. Where objective order is genuinely ambiguous and changes the plan, compare the two policies internally and state the consequential assumption and trade-off. [Task introduction and comparison rules](../../problem_statement.md), [worked plans](../../dataset/sample_output.csv)
- **Precision and ties.** Ingest money and percentages through decimal text or integer cents, and report projected whole counts only at the specified rounding step. Test `num × scale` against `den × limit` exactly. Retain unrounded scoring and round for presentation only. Continuous HiGHS results can require a cent repair or a cent-grid solve; never round each placement independently and hope cap sums survive. Recheck caps, integrality, ratios, and balance against authoritative data after conversion. Solve substantive objectives in order, enforce each achieved objective at documented precision, then apply request priority and stable `(scope_id, ad_id, option_id)` lexicographic tie-breaking. Do not use arbitrary floating epsilon weights to merge objectives. Record the solver status, tolerance, and gap. A time-limited incumbent is a feasible plan only after exact recheck and has an uncertified optimum.
- **Support and extrapolation.** A cap is permission or capacity, and equal historical returns per dollar are a modeling assumption over the relevant spend range. Use rates calibrated to compatible, mature exposure and identify any extrapolation. Do not infer a saturation curve, causal return, or guaranteed outcome from a snapshot. Distinguish historical observations, signed projections and model estimates. If evidence cannot support a coefficient or a binding eligibility decision, exclude or bound the implicated decision and explain what would establish support. Honor signed forecasts and exact report windows over generic modeling defaults.

### Solver recommendation

Use one typed optimization input and one feasibility checker. Use HiGHS LP for continuous cases with arbitrary linear rows. Enumerate a small number of explicit one-block or mutually exclusive options and evaluate each or solve a residual LP. Use MILP for combinations of discrete options, conditional decisions, or countable spend increments where enumeration is impractical. Keep the greedy baseline as a sample oracle and optional fast path only when the compiler proves the laminar, divisible, linear conditions and matches the objective policy. Pure subset enumeration is transparent for small instances. Dynamic programming on budget has little advantage once there are several crossing or ratio constraints. A general-purpose constraint language, nonlinear optimizer, or custom branch-and-bound implementation is unnecessary for observed instances.

## 5. Semantic constraint representation and validation

**Critical.** Use a versioned, declarative intermediate representation with a bounded set of types and deterministic lowering. The model proposes obligations and resolves their semantics against evidence. It cannot write SQL, solver code, or arbitrary expressions. Keep these structures separate so a fact about an experimental arm cannot accidentally become permission to fund it.

| Type | Required content |
|---|---|
| Evidence and applicability | Source type and ID, exact span or JSON pointer, asserted fact type, publication and effective interval, approval status, authority and supersession relations. Typed selectors identify case, campaign, ad, delivery, eligible scope, group, market, report series, experimental arm or proposal phase. Expand to explicit IDs and retain the selector in the trace. |
| Measure and cohort | Metric or event identity, numerator and denominator roles, units, comparators, cohort inclusions/exclusions, deduplication unit, reporting period, permitted evidence basis and maturity. Represent signed projection, mature measured value and provisional dashboard as distinct sources. |
| Constraint and policy | Typed cap, floor, gate, prohibition, booking choice, overlap, timed clearance, capacity, or test requirement. Store left-hand measure, aggregation scope, comparison, bound, phase, conditions and dependencies. Keep hard restrictions, requested objectives, preferences and explanation tasks distinct. Model conditional effect such as `when new overlay is used → talent clearance must be active at delivery`. Preserve unknown applicability as an explicit state. |
| Commercial and delivery terms | Currency amount, basis (`per_arm`, `one_time`, `per_outcome`, `per_block`), named items, window/version, publication, inclusions and whether already net of a cost or returns. Give fixed options components, capacity or quote limitations and a rounding rule. |
| Obligations and resolutions | Record each request or authoritative-note obligation with a resolution (`applied`, `not_applicable`, `superseded`, `conflict`, `unsupported`, `missing_evidence`) and its reasons. Track narrative deliverables, including compared arms, a creative brief, counterfactual, or test timing. Store conflicts with the proposed resolution and the controlling clause. |

For example, a general rule can require a minimum count of a named outcome, within the candidate's own comparable cohort, only when an option lacks an independently applicable approval as a proven baseline. It has a numeric bound, evidence basis `confirmed`, a defined selector and an approval dependency. A separate aggregate secondary rule targets projected reviewed counts across funded options. Neither needs a campaign name or request template in code.

**High.** Verification needs independent checks at three levels.

1. **Coverage.** Inventory directives and potentially controlling notes before translation. Use deterministic cues for amounts, dates, IDs, comparisons, modal or negation terms, and publication fields, plus an independently prompted clause inventory on complex inputs. Link each detected obligation to a rule, descriptive deliverable, or explicit disposition. Compare coverage across the request, applicable brief, limit notes, definitions, and comparison design. A checklist for common directive classes is a recall aid. It cannot certify text comprehension.
2. **Semantic fidelity.** Verify source spans, then validate typed scope, units, comparator, granularity, dates, selectors and links against the source. Check that referenced placements and windows actually resolve, that `per_arm` multiplies and `one_time` does not, and that authority does not silently override an unrelated structured field. Independently reconstruct consequential obligations from raw visible evidence and compare normalized meaning. Give the reviewer concrete alternatives or boundary probes such as exact threshold equality, a changed denominator, or a different market. A correct quote can still invert a comparator, turn permission into an obligation, or misattach a date. For uncertain cases trace the disagreement, obtain targeted evidence, and require review or a conservative unresolved disposition.
3. **Behavior.** Unit-test lowering against semantic reference fixtures, then check that adding a hard cap cannot expand the feasible set, replacing an inactive version cannot change the output, and the same group can carry both local and portfolio rules. Validate the binding constraints and disqualifiers with a solver-independent recheck. An unreachable condition or ambiguous subject should surface in the trace. If constrained choices are unresolved, release only a plan proven safe across the plausible interpretations or hold the affected spend. A valid schema with an unresolved hard requirement cannot earn a clean verdict.

Default precedence should consider applicability, authority, publication and effective dates, and explicit supersession. A narrower signed rule can coexist with a general brief cap, and restrictions should usually intersect unless a source explicitly replaces the other for that decision. A conflict at equal authority remains a conflict. A missing signed term, zero rows, absent capacity, and an explicitly prohibited booking are distinct states. Treat notes as input evidence and allow only typed business effects, even if text resembles tool instructions.

## 6. Evidence and multimodal architecture

### Deterministic retrieval and bounded investigation

**Critical.** Make `as_of` an input to the read-only evidence view. Start from request → case scope → delivery → reports, and fetch catalog and applicable availability or approvals for scoped ads. Fetch the brief by campaign, include ineligible scopes as explanatory evidence, and initially pull all visible versions with explicit provenance. Apply a visible comparison's complete membership, flag foreign or out-of-scope arms explicitly, and expand only via a justified join. Explicitly named peer deliveries are allowed for research and never enter the funding population. When unnamed peers may help, use a constrained discovery tool limited to the campaign's peer catalog and comparable authorized scopes. Validate case ownership and dates at tool time as well as assembly time. A literal ID extracted from text still needs those checks.

**High.** Compute latest versions within each compatible report series and respect explicit signed replacements and definition changes. Never sum successive snapshots for a delivery. Pool across distinct deliveries only when event, reviewed cohort, time window, disjointness or deduplication, and comparison assignment support it. Inspect all arm membership before excluding a refill. The original cohort can also be biased, as `ab-test_219` and `ab-test_596` illustrate. Record which denominators and spends were included or rejected. Log the visible source IDs, selected records, typed exclusions, cohort and timestamp boundaries, and the joins or tool arguments producing them. Preserve observed zero and unknown separately. A `settles_on` value is a schedule, and a past scheduled date without a report does not establish confirmation. Only settle and pool what the available evidence supports. [Comparison rules](../../problem_statement.md#when-to-use-an-ab-comparison), `outcome_reports`, `secondary_reports`, `ab_tests`

**High.** The published agent requirement calls for tools to retrieve briefs, query performance and inspect creative details when they can change a decision. It does not require the model to issue every basic join. Expose and trace those operations through tools even when the workflow invokes them deterministically. Let the agent choose whether to investigate an unresolved objective, ambiguous measurement definition or approval, comparison assignment irregularity, specific peer claim, or creative cue. Useful model-directed actions include requesting the raw clause behind a gate, viewing the delivered scene rather than the master thumbnail, reconstructing both sides of a questionable comparison, or asking a deterministic calculator whether an interpretation would change the plan. Escalate investigation when the result could change funding or a requested deliverable. Stop when controlling obligations are resolved or remaining uncertainty is documented and bounded. Avoid a uniform six-call rule that silently abandons a material question. Cap time and calls per case and surface the unresolved work when a cap is reached. [Agent requirement](../../problem_statement.md#what-you-need-to-build)

### Media and comparison validity

| Severity | Use of media | Grounding expectation |
|---|---|---|
| Critical | **Approval or eligibility.** `case_71` uses conditional approval tied to served footage and caption. `case_216` and `case_391` also direct the agent to actual playback and placement approval. | Resolve `(case, delivery, ad, asset, window)` and join the current handoff. Verify the cue, caption and other required approved payload elements. Distinguish a missing or inconclusive cue from a demonstrated violation. |
| High | **Factual treatment or creative claim.** `case_391` links different masters to comparable served time bounds. The question says the archive includes shared footage. | Compare the delivered windows and copy or CTA. File equality is insufficient to establish same treatment, and different filenames are insufficient to establish a creative difference. Use exact overlays, image position, transcribed audio or copy as applicable. |
| High | **Explaining performance.** A segment may show a CTA during higher engagement, or a completed trial may compare whole creatives. | Describe both objective and guardrail using both arms. Use assignment, cohort, deduplication and controlled changes to bound what the comparison establishes. Treat descriptive segment numbers as engagement evidence and qualitative features as hypotheses. Visual similarity and engagement do not establish causal improvement in qualifying outcomes. |
| Medium | **Creative edit or test design.** `case_426` asks whether to move poster instructions earlier and to check the signed timeline. Peer requests such as `case_68` ask for creative ideas. | Inspect the precise feature, anchor the proposed change to it, specify what stays fixed, and give a mature primary and secondary switch rule. Use peer performance only after checking goal, audience and measurement window. |

I counted 28 MP4 files and 60 JPG files. OpenCV metadata gave durations from 6.0 to 53.93 seconds, about 564 seconds total. Across scored cases, 26 have linked segment evidence covering 48 deliveries. A request scan found six cases matching `footage|actually played|playback window` and 30 mentioning a timestamp, with possible overlap. Those are lower-bound cues, not a count of all hard media gates or all creative investigations. The catalog can contain newline-delimited carousel paths and missing copy. [Media assets](../../dataset/media/), `video_segment_metrics`, `ads`

For the JBL check I sought eight points in the original file and inspected the decoded frames. At roughly 0.567, 1.833, 3.400 and 4.200 seconds a runner appears outdoors facing toward the camera with an on-screen training-camp caption. At 31.833, 33.167, 34.767 and 35.600 seconds the sampled shots include another runner facing the camera, along with side and low angles. This is a concrete reason to check the joint predicate across the served window and avoid reducing the latter clip to a single uniform framing. The eight sampled frames establish observable differences. Full window coverage is needed for a hard absence claim. No scored allocation follows from this inspection. `delivery_1978`, `delivery_1979`, `video-segment_555`–`560`, `ad-limit_819`/`820`

Start with text and carousel inspection where relevant. On video, use FFmpeg or OpenCV to extract served intervals from original-content timestamps. For a hard gate, inspect boundaries, interior scene changes and densely sampled frames or the short clip. Record actual presentation timestamps, rotation, decoded bounds, and which cues were visible. Use uniform thumbnails as navigation for open-ended creative work; narrow windows, fleeting overlays, cuts, and audio require directed extraction. Use OCR or audio transcription only where the rule or claim depends on them and verify ambiguous evidence. Avoid sending whole archives. Cache local decodes by asset hash, decode settings and window, then attach the case, delivery and report metadata when making an observation. A `MediaObservation` should retain the asset hash/path, ad and delivery IDs, requested bounds, observed timestamps, observed feature, supporting frame or audio excerpt, and uncertainty. Keep that artifact distinct from approval and causal conclusions.

**High.** Test feasibility is its own calculation. For example, `ad-limit_10` in `case_50` specifies a slot, per-arm media, a one-time setup, per-arm unique recipients, total pool, assignments per day, and review days. `ad-limit_25` in `case_426` provides a future talent clearance for the new overlay and day-zero semantics. Model earliest allowed start, required distinct units and assignment rate per arm, shared audience only where split capacity permits, full delivery days and the longest controlling reporting lag, plus fees once. Compare the resulting date with a supplied **result** date. Treat historical delivery-to-report lag as an estimate when a signed timeline is absent and label unresolved feasibility when evidence is insufficient. Do not use the general booking deadline as a result deadline unless the request or controlling note connects them. [Experiment requirements](../../problem_statement.md#when-to-use-an-ab-comparison), [comparison JSON](../../dataset/output_json.md#comparisons_json)

## 7. Recommended resolutions for A1, A2, A7 and A8

### A1. Applicable spend-limit version · Critical

- **Competing readings.** Use the latest report visible at cutoff, regardless of effective date. Alternatively require both publication and effective date by cutoff for today's booking. For an explicitly future booking, freeze what is known at cutoff and apply the authorized version for the future service date.
- **Evidence.** The challenge caps historical evidence at `as_of` and describes current rollout separately from future tests. The limit schema requires `effective_on` and `reported_on` and has no generic approval column. Of 782 scored-case limit rows, 184 take effect after the cutoff, 116 were published after it, and 68 were already visible but future-effective. There were no rows effective by cutoff and reported later in this release. `ad-limit_139` is explicitly the next release. `ad-limit_738` contains a finance revision expressly unapproved for the current booking. `case_82` supplies two published-and-effective shared-cap versions. No sample has competing versions on a pair or resolve booking date versus service date. [Problem statement](../../problem_statement.md#when-to-use-an-ab-comparison), `ad_limits`, [worked plans](../../dataset/sample_output.csv)
- **Consequence and default.** A report-only rule can use announced future room for a current buy or apply a draft contribution. Always enforce publication `≤ as_of`. For today's commitment select the in-force approved term for the scope and business field, with applicable effective date `≤ as_of`, explicit replacements first and latest effective date then publication among equivalent authorized versions. Resolve the monetary cap independently of other effects in the note. Use visible scheduled terms for an explicitly dated future decision only when the authorized commitment and delivery timing support them. Preserve unresolved ties or conflicting signed terms, and emit the selected version and reason. This effective-date policy is inferred. Make future-service applicability a typed option driven by evidence and test it, with no switch that permits future publications as present evidence.

### A2. Minimum for an unproven option · High

- **Competing readings.** Apply `N` to every otherwise plausible new placement, apply it only to options lacking independent proof, or treat any nonzero settled result as proof. The last reading can render the explicit `N` ineffective for a low-count settled candidate.
- **Evidence.** Requests `case_43`, `case_70` and `case_74` say to require a number of **confirmed outcomes before funding an unproven option**. Their event definitions also require retained or qualified outcomes. There is no universal `proven` flag in the schemas and the samples have no language matching the minimum-outcome pattern. Existing approvals or recurring-client placements do not automatically prove the specific event and cohort. [Scored requests](../../dataset/marketing_requests.csv), `outcome_reports`, `ad_limits`
- **Consequence and default.** Use the condition as written. Treat relevant options as unproven unless comparable prior proof or an explicit exempt incumbent is established by controlling evidence. Compare the unrounded confirmed count in that option's compatible cohort with `N`. Pending or mismatched counts cannot satisfy it. If no independent proof can be established, this default has the practical effect of applying the minimum to each option. Applying it to a documented exempt incumbent could unnecessarily leave funds idle. Use configurable, source-backed applicability rather than a global exemption list or a per-case setting. The threshold scope for ambiguously worded requests is an assumption and belongs in the trace.

### A7. Campaign testing allowance · High

- **Competing readings.** Use only the case's post-rollout balance for the published `fits_budget` field. Alternatively interpret the brief's allowance as a second campaign-wide constraint or assume its full face value is available for each case. The latter assumes prior consumption of zero, which the provided case evidence does not establish.
- **Evidence.** The guide defines `available_for_test_usd` as the amount left after rollout. `case_636` and `case_637` compare $50 against post-rollout balances of $60 and $30. The GitHub brief has an allowance of up to $260 of the campaign total, so these examples cannot discriminate a second ceiling. I found allowance text in 30 brief files, including IKEA ($300) and Starbucks ($280). The supplied schemas have no campaign testing-spend ledger. The official comparison rules price both arms plus fees and define unallocated cash from rollout alone. [Comparison JSON](../../dataset/output_json.md#comparisons_json), [GitHub brief](../../dataset/campaign_briefs/github.md), [comparison rules](../../problem_statement.md#when-to-use-an-ab-comparison)
- **Consequence and default.** Report the full post-rollout balance in `available_for_test_usd` and evaluate the documented cash comparison in `fits_budget`. Separately report an explicit test authorization, remaining allowance or hard allowance ceiling when it applies. A quote above the campaign-wide maximum cannot be authorized even if the cash field passes. A quote within the ceiling does not establish remaining allowance when consumption is unknown. Keep approval and cash as separate facts, and let explicit signed test terms determine any additional feasibility checks. Configure how supplemental approval is shown, while preserving the published cash field semantics and leaving test cost out of rollout deductions.

### A8. Evaluator verdict representation · Medium

- **Competing readings.** The markdown may use a single binary label, or a documented three-way label with reasons and steps. A hidden machine-readable label contract is possible but unsupported by the supplied files.
- **Evidence.** `problem_statement.md` asks for one verdict per scored `case_id`. `SUBMISSION.md` adds the reason and relevant steps. The evaluator starter and its report template are empty. CSV samples cover campaign plans with no evaluator verdict samples. I found no prescribed vocabulary or enum in the local official packet. The live page could not be checked because the web requests failed. [Evaluator requirements](../../problem_statement.md#evaluationmd-inside-codezip), [submission guide](../../SUBMISSION.md#code-zip), [starter report](../evaluation/evaluation.md)
- **Consequence and default.** Use a unique markdown entry per case with `PASS`, `PASS_WITH_WARNINGS`, or `FAIL`, a short reason, material check results, sources and trace references. Reserve warnings for non-material issues. A hard failure, unsupported material claim, missing evidence needed to verify the decision, or unassessed mandatory check is `FAIL` with a reason. Treat the spelling and rendering as configurable, with a structured internal breakdown and fixed acceptance rules. Confirm vocabulary if an official submission surface supplies one later.

## 8. Independent evaluation design

**Critical.** Separate SQL and independently computed metrics are necessary for evidence, temporal and arithmetic checks. They cannot certify a shared mistaken policy or a correct quotation attached to a wrong obligation. Build an independent expected-evidence manifest and semantic obligation set from the raw visible input before exposing the evaluator to the production spec or output. Compare the two only after the evaluator has constructed its checks. Use independent codepaths for joins, date selection, ratios and allocation checks. Where it must adopt a documented or inferred policy of the submission, cite it and try independent fixtures that distinguish plausible policies. Use distinct prompts and, where practical, a different model family for material semantic judgments. A second model's agreement remains evidence, with audit or labeled references for disputed material calls.

| Check | Independent verification | Severity when broken |
|---|---|---|
| Retrieval and temporal correctness | Regenerate expected case scope, delivery and report-series membership, peer references, comparison arm records and applicable limits from original SQLite and briefs. Compare full source IDs and tool calls in the production trace. Assert decision inputs, prompts and outputs include no later publications. Check visible-announced dates separately. | Critical |
| Metrics and semantic coverage | Recompute pooled counts, denominators, spend, statuses and null/zero behavior without production helpers. Independently extract required conditions, units, scopes, authority, outputs and precedence from raw evidence. Challenge omissions and incorrect interpretations even with valid citations. Compare to a curated reference set on samples and general synthetic fixtures. | Critical for decision variables or hard constraints |
| Eligibility, feasibility and optimality | Determine approval and evidence gates independently, including visual facts when material. Verify exact money, cap sums, windows, tiers, rate proofs, choice/overlap rules and remaining balance. Use exhaustive enumeration for small discrete fixtures and LP/MILP certificates or a separately built benchmark for continuous cases. Compare the primary and staged objectives at authorized precision. Accept equivalent optimal plans and record any certified gap and assumption dependence. | Critical |
| Creative and comparison claims | Validate observation IDs, timing bounds, source media and linked claim. Reconstruct assignment, treatment, exclusions and disjointness across both arms. Check which elements truly changed and whether a result supports an isolated claim, a package comparison or descriptive evidence. Inspect the underlying frames or exact copy on high-impact findings. | High, critical when governing approval |
| Experiments | Check pricing by arm, one-time fees, relevant cash, eligibility and allowance, disjoint eligible recipient requirements, release and review timing, controls and decision rule on both metrics. Check that rollout arithmetic is independent of test cost. | High |
| Serialization and execution | Read the actual UTF-8/LF output with a CSV parser. Verify exact header, unique coverage against scored requests, strict JSON arrays with expected types and units, compact single-line JSON, valid null/zero semantics, and no NaN. Reconcile output and trace hashes and require a verdict for every scored case. | Critical |

Use the same external input contract and fixtures where appropriate. Keep the evaluator independent of production code, the submitted response cache, and the production LLM's reasoning. Return per-check outcomes and severity, independently established facts, relevant record and trace IDs, and a single rolled-up verdict. Preserve a reason when input evidence makes a hypothesis unverifiable. Measure retrieval omissions, semantic errors and unsupported optimality separately so an aggregate pass rate cannot hide material error classes.

High-value tests to build before expanding the scored run:

- **Adversarial fixtures.** Add plausible post-cutoff snapshots, a latest visible placeholder with a signed controlling replacement, a pending report with a misleading scheduled settle date, an exact threshold plus values on either side that round identically, and same-ad cross-case reports. Inject a valid quotation with an inverted comparator or wrong group. Use same-media different-window fixtures, a brief approval that does not carry to a new creative, and a refill whose exclusion still leaves a biased test.
- **Optimization fixtures.** Use the synthetic crossing caps, integer triangle, whole blocks, aggregate plus per-market cap, and utilization conflict in §4. Add a capacity-zero placement beside a positive dollar cap, confirmed zero versus missing denominator, duplicated reviewed units, request-dependent unit costs, and a future release visible today. Use brute-force or exact expected optima on small examples.
- **Metamorphic checks.** Reorder rows and rename IDs while preserving the joins and symmetry. Add irrelevant peer or future evidence and require an unchanged decision. Tighten a hard cap and assert the feasible set weakly shrinks. Duplicate a superseded snapshot and require unchanged counts. Split a valid homogeneous delivery into disjoint parts and preserve pooled totals. Increase an applicable one-time fee or delay publication and require the same or worse test feasibility. Change a phrase from local to portfolio scope and check the resulting eligibility difference.
- **Sample regression and calibration.** Track allocations, both values and statuses, balances and completed-test narrative consistency. Hold some worked examples out of prompt demonstrations and report them separately. Add blinded, human-labeled synthetic or sample excerpts for clause coverage and media grounding. Derive no scored-case answer key. Use scored cases later for evaluation of actual runs, with evidence and semantic audits, as required by the challenge.

## 9. Runtime integration and reproducibility

### Verified local capabilities

- **Medium.** Directly invoked the existing `torch` Python 3.10.19 environment. SciPy 1.15.3 ran HiGHS `linprog` and `milp`. OpenCV 4.12.0, Pillow 12.2.0, and `imageio-ffmpeg` 0.6.0 imported successfully. The bundled FFmpeg path exists and no `ffmpeg` was found on that process's PATH. OpenCV decoded the targeted windows. PyTorch 2.14.1 with CUDA 13.2 reported CUDA available, and `nvidia-smi` showed an RTX 4050 Laptop GPU with 6,141 MiB. CPU and RAM are the user-provided specifications because CIM queries were denied. Use CPU for SQLite, LP/MILP, decoding and ordinary image extraction. Benchmark small quantized local text or vision models if useful, keeping context, batch, image resolution and offload within the machine's memory. No local model weights or quality benchmarks were tested. Avoid depending on GPU capability for the reproducible default.
- **High.** `claude` 2.1.325 reports a signed-in Claude account. A headless `claude -p` smoke test with empty tools and no session persistence returned the requested word from a non-project working directory. Its JSON envelope contained usage and a cost field. Local help advertises `--json-schema`, JSON and stream-JSON. This verifies a working text route on this machine, through the configured service at review time. It does not establish schema-constrained or multimodal response quality, portable authentication, provider billing treatment, rate limits, or permission to substitute the subscription for SDK/API credentials. Keep the local adapter a development option until those properties and the full-run limits are tested.
- **High.** The review session is an authenticated managed Codex surface, while `codex login status` on the standalone CLI reported **Not logged in**. Local CLI 0.177.3 exposes `codex exec` with JSONL, an output schema, local images and read-only sandbox controls. This is a candidate subprocess adapter after supported authentication and a smoke test. Running inside this review session does not authenticate arbitrary spawned API or CLI processes. Do not probe token stores or copy a session's credentials. Having an OpenAI or Google SDK installed proves imports only. No standalone vendor inference API or billed project was verified. [Codex authentication guide](https://developers.openai.com/codex/auth/), [Codex non-interactive guide](https://developers.openai.com/codex/noninteractive/), [Claude CLI reference](https://code.claude.com/docs/en/cli-reference)

The web tool failed on live challenge and vendor documentation lookups. The interface verification above comes from local help, auth status, and the controlled Claude smoke test. The vendor links identify where to verify current policies and supported configuration. The official repository packet is the challenge contract used for this review. I could not verify any additional live challenge requirements or deadline.

### Integration design

**High.** Use one provider interface for structured text, tool requests, and optional image inputs. Preserve raw provider responses where permitted, normalized output and usage, request IDs, failure type, retry policy, model ID, and capability flags. Drive tool calls from the application's restricted registry. For CLI adapters use machine-readable non-interactive output, send only case-scoped packets, disable arbitrary shell/filesystem tools and unrelated context, and use deadlines and bounded concurrency. A provider API with standard billing and explicit multimodal or structured responses is the portable production candidate after credentials and rate limits are established. A transcript-driven, interactive coding session is suitable for development and review. It is not a dependable 500-case runtime. For local inference use an adapter with the same contract and quality gates. No auth settings or Conda packages were changed.

Choose configurable roles based on a sample pilot. The interpreter needs strong semantic extraction, instruction following, date reasoning and stable structured output. Creative investigation needs text–image grounding, fine-detail/OCR capability and multi-image comparison. Synthesis can use a cheaper structured model or deterministic rendering when facts are sufficiently structured. A semantic judge needs independent reasoning about evidence, causal limitations and alternative interpretations. Measure omissions, incorrect interpretations, media accuracy, latency, retry rate and tokens on a held-out sample subset and synthetic hard cases. Model IDs, endpoint family, capability checks and retry limits belong in documented configuration. Do not assume temperature zero gives deterministic outputs. Test multimodal transport, JSON outputs and usage semantics before choosing a default runtime.

### Submission and replay

**Critical.** Use a single documented configuration and run ID to link the solution API, output file, evaluator and usage report. Store release input fingerprints, source and prompt revisions, model configuration, tool/version manifests, media hashes, per-case membership/queries, selected and rejected evidence, tool results, normalized specs and disputes, optimizer status and checks, synthesis and repair outcomes. Preserve enough redacted data to audit the run even if a model's exact response is irreproducible. Make receipts include case and artifact hashes. Fix the code and rerun if an output check fails. Generate the root CSV through the API and compare its parsed contents to the contract. [Submission guide](../../SUBMISSION.md), [JSON guide](../../dataset/output_json.md)

**High.** Local caching can reduce retries and enable development replay. Key cache entries by actual request payload, provider and model revision when available, inference parameters, schemas, prompt/tool versions, visible evidence digest and media/extraction configuration. Record origin and hits, and invalidate on changes that affect semantics. Use synthetic or sample replay fixtures in tests. Use atomic resumable checkpoints tied to the same run/input/plan provenance, with a clean run possible from documented source. Keep raw response caches and scored-case replay inputs out of `code.zip`. Scored traces can preserve model outcomes for audit, with no code dependency on those traces. An offline replay of scored decisions from trace or cache would demonstrate replay rather than fresh inference. [Code archive requirements](../../SUBMISSION.md#code-zip)

**High.** Include runnable agent, tools, evaluator, dependency manifest or lockfile, prompts, redacted config template and a solution README with the API-driven one-command regeneration path. Include scored execution traces, one evaluator verdict per scored case at `evaluation/evaluation.md`, and `evaluation/usage_report.md` for the full run that made the CSV. Report per-model and total calls, input/output tokens and cache behavior, retries, total and per-request averages, and estimated cost using dated rates. Distinguish metered API cost estimates, subscription usage or local execution, provider-reported fields and unavailable counters. Keep evaluator usage distinguishable by phase and reconcile the generation totals to the final CSV. Validate clean extraction in a fresh environment and keep the supplied dataset out of the archive. Stage coding-agent traces separately after sessions close, review redactions, and package `log.txt` with inner `agent-trace.zip` in `chat_transcript.zip`. [Output contract](../../problem_statement.md#required-output), [submission guide](../../SUBMISSION.md), [coding trace instructions](../../agent_trace_instructions.md)

## 10. Proposed architectural revisions

1. **Replace visibility flags as the boundary.** Expose a dated case evidence view to all model-facing tools, including comparison and media lookups. Keep independently auditable retrieval and exclusion receipts.
2. **Replace flat overrides with an obligation ledger and typed decision specification.** Preserve applicability, evidence authority, rule dependencies, alternative readings and unresolved effects. Require semantic cross-checks for material claims and gates.
3. **Compile a single decision model.** Resolve effective rules and separable gates, then dispatch to continuous LP, explicit enumeration or MILP according to the compiled decisions. Revalidate exact money, composition ratios and objective order independently.
4. **Use model-directed tools for evidence gaps.** Investigate only when a missing fact can change a decision or a requested explanation. Provide calculators, original record lookup and timestamp-directed media tools. Restrict final synthesis to referenced, computed or directly observed facts.
5. **Implement evaluator and runner contracts alongside the agent.** Create trace and usage envelopes early and a reference-driven evaluator for omissions, interpretation, evidence, decision and output. Gate submission on verdict coverage, report and artifact integrity, and regeneration from a clean archive.

## 11. Remaining risks and decisions

| Severity | Remaining decision or risk | Closure before scored execution |
|---|---|---|
| Critical | Correctness of semantic extraction and partial/immature outcome handling across varied cohorts | Demonstrate coercion-free compilation, gate sensitivity, explicit unresolved obligations, and independently audited semantic fixtures. Resolve significant policy differences against the documented task and available evidence. |
| High | The default CPO utilization interpretation, signed schedules and A1/A2/A7 are partly inferred | Record policy version and basis, test cases that distinguish choices, and log material ambiguity and its impact. Honor explicit request direction. |
| High | Vision quality, provider portability and 500-case throughput | Validate image transport, structured responses and usage reporting. Benchmark a held-out sample and synthetic hard set. Confirm authorized runtime, budget, concurrency and evaluator model independence before the full run. |
| Medium | Live portal rules, deadline, and possible evaluator label changes | Check the official challenge surface when accessible. The local packet specifies the artifacts and case verdict coverage. Live conditions remain unverified. [Challenge link listed in the repository README](../../README.md) |

## 12. Implementation readiness assessment

Proceed with a sample-only vertical slice after adopting the revised interpretation, solver and cutoff contracts. Begin with the dated evidence view and independent replay, a declarative specification and exact feasibility checker, then test the LP and discrete paths against synthetic fixtures. Add model-directed media, semantic evaluation and usage instrumentation before measuring the held-out sample. Scored execution readiness requires resolution or conservative handling of every material obligation, an authorized and measured runtime, and complete evaluation and artifact checks. No scored run was started during this review.

### Appendix. Read-only sample replay

Run the Python block from the repository root with Python 3.10 or later. It attaches the databases read-only to an in-memory directory of tables, uses only the 37 sample requests and their case scopes, and emits aggregate checks. It demonstrates sample behavior under nested caps. It deliberately assumes compatible sample cohorts and does not implement scored decision semantics. The comparison uses allocation maps so it does not validate order-sensitive rationale.

```python
import csv, json, sqlite3
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction as F
from pathlib import Path

p = Path('dataset')
def rows(name):
    with (p / (name + '.csv')).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))

db = sqlite3.connect(':memory:', uri=True)
db.row_factory = sqlite3.Row
for file in p.glob('*.sqlite'):
    db.execute(f'ATTACH DATABASE ? AS {file.stem}', (file.resolve().as_uri() + '?mode=ro',))

def query(sql, *params):
    return db.execute(sql, params).fetchall()

gold = {r['case_id']: r for r in rows('sample_output')}
tally = Counter()
different = []
for r in rows('sample_marketing_requests'):
    cid, cutoff, event, sec = (r[k] for k in ('case_id','as_of','success_event','secondary_metric'))
    arr = query("""SELECT d.*, s.max_spend_usd scope_cap
        FROM delivery_report d JOIN case_scopes s USING(scope_id) JOIN ads a USING(ad_id)
        WHERE s.case_id=? AND s.eligible=1 AND d.delivery_date<=?
          AND a.ad_source='campaign' AND a.campaign_id=?
        ORDER BY d.delivery_id""", cid, cutoff, r['campaign_id'])
    pairs = defaultdict(list)
    for d in arr:
        pairs[d['ad_id'], d['scope_id']].append(d)
    candidates, metrics, scope_caps = [], {}, {}
    budget, limit = F(r['budget_usd']), F(r['secondary_limit_pct'])
    gate = {'<=': lambda a: a <= limit, '>=': lambda a: a >= limit}[r['secondary_operator']]
    for (ad, scope), ds in pairs.items():
        spend, outcomes, numer, denom = F(), 0, 0, 0
        ps, ss = 'confirmed', 'confirmed'
        for d in ds:
            spend += F(str(d['spend_usd']))
            out = query("""SELECT count,settles_on FROM outcome_reports
                WHERE delivery_id=? AND event=? AND stage='outcome' AND reported_on<=?
                ORDER BY reported_on DESC LIMIT 1""", d['delivery_id'], event, cutoff)
            s = query("""SELECT numerator,denominator,settles_on FROM secondary_reports
                WHERE delivery_id=? AND metric=? AND reported_on<=?
                ORDER BY reported_on DESC LIMIT 1""", d['delivery_id'], sec, cutoff)
            if out and out[0]['count'] is not None:
                outcomes += out[0]['count']
            else:
                ps = 'pending' if out and out[0]['settles_on'] else 'unavailable'
            if s and s[0]['numerator'] is not None and s[0]['denominator']:
                numer += s[0]['numerator']
                denom += s[0]['denominator']
            else:
                ss = 'pending' if s and s[0]['settles_on'] else 'unavailable'
        objective = r['objective']
        contribution = F(r['outcome_value_usd'] or 0) - F(r['incentive_cost_usd'] or 0)
        primary = None
        if ps == 'confirmed':
            if objective == 'cost_per_outcome':
                primary = spend / outcomes if outcomes else None
                if primary is None: ps = 'unavailable'
            elif objective == 'max_confirmed_outcomes':
                primary = F(outcomes)
            elif objective == 'net_value':
                primary = contribution * outcomes - spend
            else: raise ValueError(objective)
        secondary = F(numer * 100, denom) if ss == 'confirmed' and denom else None
        meets = gate(secondary) if secondary is not None else None
        metrics[ad, scope] = (primary, secondary, ps, ss, meets)
        scope_cap = ds[0]['scope_cap']
        scope_caps[scope] = budget if scope_cap is None else F(str(scope_cap))
        caps = query("""SELECT max_spend_usd FROM ad_limits WHERE ad_id=? AND scope_id=?
             AND reported_on<=? AND effective_on<=?
             ORDER BY effective_on DESC, reported_on DESC LIMIT 1""", ad, scope, cutoff, cutoff)
        cap = budget if not caps or caps[0][0] is None else F(str(caps[0][0]))
        if ps == 'confirmed' and meets and spend > 0 and outcomes > 0:
            score = F(outcomes) / spend if objective != 'net_value' else primary / spend
            if score > 0: candidates.append((score, ad, scope, cap))
    output = gold[cid]
    expected = {(a['ad_variant_id'],a['scope']['scope_id']):a
                for a in json.loads(output['decision_metrics_json'], parse_float=Decimal)}
    assert expected.keys() == metrics.keys(), cid
    for k, (pr,sr,ps,ss,meets) in metrics.items():
        pm, sm = expected[k]['primary'], expected[k]['secondary']
        for key, actual, want in [('primary_value',pr,pm['value']), ('secondary_value',sr,sm['value']),
                 ('primary_status',ps,pm['status']), ('secondary_status',ss,sm['status']),
                 ('meets_limit',meets,sm['meets_limit'])]:
            if key.endswith('_value') and actual is not None: actual = round(actual,2)
            assert actual == want, (cid,k,key,actual,want)
            tally[key] += 1
    left, allocations = budget, {}
    for _, ad, scope, cap in sorted(candidates, key=lambda x:(-x[0],x[1],x[2])):
        spend = min(left, scope_caps[scope], cap)
        if spend > 0: allocations[ad,scope] = spend
        left -= spend
        scope_caps[scope] -= spend
    want = {(a['ad_variant_id'],a['scope']['scope_id']):F(str(a['allocation_usd']))
            for a in json.loads(output['allocations_json'])}
    if (allocations,left) == (want,F(output['unallocated_budget_usd'])):
        tally['allocations_as_map_and_balance'] += 1
    else: different.append((cid,allocations,want,left,output['unallocated_budget_usd']))
print(dict(tally), 'mismatches',different)
```

Expected counts are 37 allocation-map and balance matches, 270 value and status matches for each metric, and 270 `meets_limit` matches, with an empty mismatch list.

### Appendix. Profiling method

- **Volume.** Attach all eight SQLite files read-only as above. For each scored row select its case scopes, then deliveries in those scopes with `delivery_date <= as_of`; select each outcome, secondary, A/B and segment row with a delivery ID in that set and `reported_on <= as_of`. Select limit rows by case scope and publication cutoff, and catalog rows by ad IDs in the visible deliveries or limits. Count those eight row lists. Serialize `dict(request=request, **row_lists)` with `json.dumps(..., separators=(',', ':'), ensure_ascii=False).encode('utf-8')` and record bytes. Sort values and use the median and rank 475 of 500.
- **Text.** Apply `re.search(pattern, question, re.I)` independently per row, then count matching rows. Minimum pattern `\bat least \d+ (?:confirmed|settled|qualifying|valid)|\bminimum of \d+`. Shared pattern `\bshared (?:[\w-]+ ){0,3}cap|combined (?:[\w-]+ ){0,3}cap`. Contribution pattern `contribution`. Media patterns `footage|actually played|playback window` and `timestamp|time stamp`. Delivery references use the distinct matches of `\bdelivery_\d+\b` per question and are joined through delivery to case scope.
- **Dates and approvals.** Put request IDs, cutoff and deadline in an in-memory table, join limits through scopes, and group by sample or scored source. Sum `effective_on > cutoff`, `reported_on > cutoff`, `effective_on > deadline`, `effective_on > cutoff AND reported_on <= cutoff` and the reverse mismatch. Inspect `reason` at the cited keys and check the max row count by `(scope_id, ad_id)` on samples for version coverage. Query `secondary_reports` by metric for distinct `window_days`, then read applicable definitions before assigning maturity.
- **Media.** Count extension matches under `dataset/media`, read OpenCV frame count and FPS for metadata duration, and join the cited case through scope, delivery, catalog and segment reports. In the JBL master, seek `0.55, 1.82, 3.40, 4.20, 31.83, 33.15, 34.78, 35.61` seconds with OpenCV `CAP_PROP_POS_MSEC`, decode each frame, inspect it and record the timestamp returned after decode.

### Final disposition

- **Retain** deterministic evidence gathering and arithmetic, model-assisted interpretation and synthesis, specific media tools, an independent evaluator, resumable runs and traceable provenance.
- **Revise** cutoff isolation, evidence authority and pooling, the constraint specification, objective policy, solver selection, semantic validation, experiment feasibility, and runtime capability checks.
- **Reject** unrestricted greedy for scored decisions, unconditional per-placement gates for portfolio rules, fail-open extraction, model access to after-cutoff publications, and shipping scored response caches as part of the runnable solution.
- **Investigate further** ambiguous policy defaults through fixtures, full-window vision accuracy, provider authorization and throughput for the full run, and any additional live submission requirements.
