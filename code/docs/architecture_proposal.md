# Architecture Proposal: "Are the Campaigns Working?" (Orchestrate December 2026)

Status: **design for review. Nothing has been implemented.** No dataset files were changed and no scored predictions were generated.
Author: Claude Code session (claude-opus-5-5), 2026-12-12.
Evidence base: the repository docs, all 8 SQLite databases, both request CSVs, 30 briefs, the media inventory, and the 37 worked plans. Every exploratory query was read-only (SQLite `mode=ro`) and ran from a scratchpad outside the repo.

Labels used throughout:
- **[DOC]**: stated in `problem_statement.md`, `README.md`, `SUBMISSION.md`, `dataset/output_json.md` or `AGENTS.md`.
- **[DATA]**: verified programmatically against the dataset or the worked samples.
- **[INF]**: my inference. It is plausible but not confirmed by the docs or the samples.
- **[REC]**: my design recommendation.

---

## 0. Executive summary

1. **On the 37 worked samples the core of the problem is deterministic.** I wrote a roughly 40-line greedy in the scratchpad: as-of filtering, latest snapshot per record, cost per outcome = spend / outcomes, the secondary-limit gate, and greedy filling under scope caps and ad caps. It reproduces **37/37 sample allocations exactly**. An independent recomputation also matches **270/270 decision-metric values** (primary and secondary) in `sample_output.csv` [DATA]. Arithmetic, temporal filtering and allocation should therefore never be done by an LLM.
2. **The scored set is much harder than the samples.** Its 500 requests come from about 187 question templates, compared with 37 in the samples. They add constraints that exist only in free text or in semi-structured record text [DATA]:
   - shared caps with dated versions inside the question (18 cases)
   - minimum-evidence thresholds such as "at least 9 confirmed outcomes" (≈40)
   - per-ad contribution terms (44) and per-order incentives (10)
   - full-budget reservations with floor rounding (14)
   - per-arm test minimums (14) and review dates (18)
   - references to specific delivery IDs as benchmarks or traps (57)
   - limit `reason` text that disqualifies an approval ("Not approved for current booking"), and outcome `measurement_definition` text that changes the meaning of a count
   - one archetype (≥ case_71) where **eligibility depends on which footage actually played**, which can only be resolved by looking at video frames at the segment timestamps.
3. **Recommendation:** a *deterministic-core hybrid*, a narrowed version of option C. The steps:
   1. A deterministic evidence compiler builds a complete, as-of-filtered, provenance-tagged case bundle. Evidence is partitioned by `case_id` and small, so adaptive retrieval has little to find.
   2. One LLM *interpreter* turns the question, brief and record text into a typed `CaseSpec` of constraints and overrides. Every field carries a verbatim quote that is checked against the source. A small set of tools covers media inspection and deterministic what-if calculators.
   3. A deterministic solver allocates the budget and computes every number.
   4. An LLM *composer* writes the creative, comparison and rationale prose, but only from computed facts.
   5. A deterministic validator runs, with one targeted repair pass and a deterministic fallback.

   An LLM-centric agent (A) is rejected: it would be numerically unreliable and expensive. A fully adaptive multi-agent design (C as stated) is rejected because it adds cost and variance without adding information.
4. **The evaluator is built as a separate codebase path.** It has its own SQL implementations of the metrics, so it does not share agent code. It runs deterministic checks on every case, and an LLM judge (ideally from a different model family) runs only on semantic claims. Sample gold answers are used for regression tests and never appear in prompts that are evaluated on those same samples.

---

## 1. Problem understanding and verified requirements

### 1.1 Mandatory agent capabilities [DOC]

| Capability | Source |
|---|---|
| Tools that retrieve the brief, query performance, and inspect creative details | problem_statement "What You Need to Build" |
| Use completed comparisons where relevant, or propose what to test next | same |
| Turn evidence into a campaign plan: ads, scopes, USD amounts | same, plus Required Output |
| Leave unsupported spend unallocated and explain what would change the plan | problem intro |
| Inspect copy, image or video when it could change the recommendation; cite the exact timestamp, image detail or line of copy | "Match the creative…", "How to use creatives…" |
| Use peer ads only as a benchmark when goal, audience and measurement window are comparable | same |
| Write a new-creative brief (scene, headline/copy, CTA) when one is requested | same |
| Price proposed tests (both arms plus fees) against the budget left after rollout; check timing against the date the result is needed (delivery plus reporting) | "When to use an A/B comparison" |
| Add forecasts, uncertainty bounds or feasibility fields when the request calls for them | Required Output |
| An evaluator for the whole agent covering evidence, reasoning and decision, with one verdict per scored case | Required Output, evaluation.md |
| A token and cost report for the final full run | Token Usage section |

### 1.2 Input contract [DOC + DATA]

`marketing_requests.csv` has 500 rows and `sample_marketing_requests.csv` has 37, both UTF-8. The columns are:
`case_id, campaign_id, question, as_of, decision_deadline, budget_usd, objective, success_event, outcome_value_usd, incentive_cost_usd, secondary_metric, secondary_operator, secondary_limit_pct`.

| Field | Observed values [DATA] |
|---|---|
| `objective` | scored: `cost_per_outcome` 418, `net_value` 52, `max_confirmed_outcomes` 30 |
| `secondary_operator` | `<=` 490, `>=` 10 (floors such as delivery-success rate ≥ 92) |
| `outcome_value_usd` | set only for some `net_value` rows (26.0, 42.0). Other `net_value` rows carry their per-ad contribution terms in the question text or in ad-limit `reason` text |
| `incentive_cost_usd` | 10 scored rows (0.55–3.00) |
| `budget_usd` | scored 120–215. Samples include 0, 40, 50 and 70 |
| `decision_deadline − as_of` | 2–4 days |
| `question` | 187–1,116 characters, about 187 distinct templates |

### 1.3 Output contract [DOC]

Header, in this exact order:
`case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale`

- Exactly 500 data rows. The file is UTF-8 with **LF** line endings (SUBMISSION.md). Note that `dataset/sample_output.csv` and `dataset/output.csv` use CRLF [DATA]; SUBMISSION.md takes precedence.
- Each `_json` cell holds a compact, single-line JSON array of objects. Use `[]` when empty, `null` for pending or undefined values, and `0` for a measured zero.
- `unallocated_budget_usd` = budget − Σ rollout allocations. Proposed test costs are **excluded** from it [DOC].

Field-level schema, taken from `output_json.md` and the key shapes observed in the 37 samples [DATA]:

```text
allocations_json[]:      {ad_variant_id, scope:{scope_id}, allocation_usd}
decision_metrics_json[]: {ad_variant_id, scope:{scope_id}, spend_usd?, qualifying_outcomes?,
                          primary:{name, value, unit, status},
                          secondary:{name, value, unit, status, operator, limit, meets_limit,
                                     numerator?, denominator?}}
     status ∈ {confirmed, pending, unavailable, partial_window, projected}
     meets_limit ∈ {true, false, null}
creative_recommendations_json[]: {ad_variant_id|null, element, proposed_change, reference?, reason?, source_id?}
comparisons_json[]:
     analyzed: {status:"analyzed", comparison_id, arms:[arm ids], varied:[str], held_fixed:[str], finding}
     proposed: {status:"proposed", comparison_id:null, arms:[short names], varied, held_fixed, decision_rule,
                estimated_cost_usd?, available_for_test_usd?, fits_budget?, fits_deadline?, sample sizes/timing?}
evidence_refs_json[]:    {source_id, detail}
rationale:               short plain text
```

Conventions observed in the samples [DATA]:
- Values are rounded to 2 decimals.
- Rates are reported in percent.
- `primary.name` equals the request `objective`:
  - `cost_per_outcome` uses `unit: "USD"` and value = spend / outcomes
  - `max_confirmed_outcomes` uses `unit: "count"` and value = outcomes
  - `net_value` uses `USD` and value = `outcome_value × outcomes − spend` (verified on case_12, for example 26×19 − 58 = 436)
- `decision_metrics_json` contains exactly one row per (ad, scope) pair delivered in **eligible = 1** scopes of the case, including eligible scopes with a $0 cap. Pairs in ineligible scopes are left out (verified on all 37).
- Evidence `source_id` prefixes used: `case_`, `scope_`, `delivery_`, `outcome-report_`, `secondary-report_`, `ad-limit_`, `ad_`, `ab-test_`, `video-segment_`.

### 1.4 Hard constraints and decision semantics

| Rule | Status |
|---|---|
| Fund only client (`ad_source='campaign'`) ads in scopes of this case with `eligible = 1` | [DOC] + [DATA]: peer ads never appear in client scopes |
| Σ allocations ≤ budget; unallocated = budget − Σ | [DOC] |
| Per-scope Σ ≤ `case_scopes.max_spend_usd` | [DATA]: samples case_16 and case_26 share one scope cap across two ads |
| Per (scope, ad) ≤ the effective `ad_limits.max_spend_usd` | [DATA]: case_01 ($55 within a $70 scope), case_16, case_26, case_35, case_636 |
| Only fund candidates whose secondary metric is **confirmed and meets the limit** | [DATA]: pending ones are never funded (case_13, case_19, case_22) |
| Operator equality passes (`<=`/`>=` are inclusive) | [DATA]: case_25 passes exactly at the 94% floor |
| Rank by the objective and fill greedily to each binding cap | [DATA]: reproduces 37/37 |
| Fund every qualifying candidate in rank order; leave cash unallocated only when caps bind or nothing qualifies | [DATA] |
| Question-level overrides (shared caps, closed markets, minimum outcomes, at-most-one reservation, positive-net requirement) | [DATA] in scored text. Semantics [INF] |
| `remaining_capacity = 0` on an ad limit blocks funding | [INF]. 18 rows; reason texts say "availability is local and cannot be transferred" |

### 1.5 Temporal evidence and reporting windows

- **Cutoff is inclusive:** a record is usable iff `reported_on ≤ as_of` [DATA]. My recomputation used `≤` and matched all 270 sample metric rows, and samples cite reports dated exactly on `as_of`.
- **Snapshots replace each other; they are never summed.** There are up to 3 reports per (delivery, event) and (delivery, metric). Use the latest with `reported_on ≤ as_of` [DATA]. Scored definitions say so explicitly, for example "Signed review replacing cumulative snapshot".
- **Pending:**
  - `outcome_reports.count IS NULL` with `settles_on` set means pending, and the same applies to `secondary_reports.numerator`. The schema enforces this with CHECK constraints [DATA].
  - A pending report whose `settles_on` falls after the decision deadline cannot change today's plan (samples case_01 and case_13 make this argument).
  - A newer settled report published after `as_of` must be ignored [DATA]: case_01's `secondary-report_05` is dated 06-08, after the as_of of 06-05.
- **Ad limits have versions** (1–3 rows per scope and ad). Use the latest row with `effective_on ≤ as_of` and `reported_on ≤ as_of` [INF; consistent with samples, all of which have a single limit].
  - Scored data contains limits effective after `as_of` (184), reported after `as_of` (116), and effective after the deadline (68).
  - The `reason` text can override the date logic ("Next-cycle revision … Not approved for current booking"). An LLM reads it, and the effect lands as a typed flag.
- **Partial windows** [INF, absent in samples]:
  - Some `secondary_reports.window_days` values differ from the metric's usual window (2 vs 3, 4 vs 3).
  - Some funnel definitions say "final day is incomplete" or give an explicit reporting window.
  - These should map to `status: "partial_window"` and must not establish `meets_limit`.
- **Text-borne dated terms:**
  - Questions contain items such as "shared cap published and effective on 2026-09-29 $133 … on 2026-10-05 $110" and contribution terms with effective dates (24 scored questions).
  - The interpreter extracts them as dated items.
  - The deterministic layer applies the as-of rule.

### 1.6 Primary and secondary metric semantics

- The primary numerator comes from `outcome_reports` with `stage='outcome'` and `event = success_event`. In all scored data the event name matches the request [DATA].
- `stage='funnel'` events are distractors: installs, order starts, clicks, scheduled announcements. They feature in "volume leader" trap questions.
- Secondary rate = `numerator / denominator × 100`, computed on the request's `secondary_metric` only.
  - Scored deliveries also carry *other* secondary metrics (for example both `qualified_demo_no_show_rate` and `target_company_share_of_booked_demos`), so the agent must filter by name [DATA].
  - The secondary denominator is the reviewed cohort, often the funnel count (placed orders), **not** the outcome count [DATA, case_43 and case_59].
- Pooling: 10 (scope, ad) pairs have 2 deliveries [DATA]. Pool them by summing spend, outcomes, numerators and denominators, but only when every component is settled; otherwise the status is pending [INF; case_06's "one cost-per-download figure" pools across scopes for narration only].
- `net_value`:
  - The samples use `value × outcomes − spend` and rank by net per dollar.
  - Scored `net_value` cases add per-ad contribution terms and incentives: per-unit net = contribution − incentive.
  - The reservation mode (14 cases) states its rule in the question: `projected = floor(price × outcomes / spend)` and `net = projected × (contribution − incentive) − price`. Choose at most one option, and only if net > 0.

### 1.7 Creative inspection and multimodal requirements

Media inventory [DATA]:
- 60 JPGs and 28 MP4s, 23 MB in total. Videos run 6–54 s, 564 s in all.
- 8 ads have no media (text-only).
- Some `media_path` values are **newline-separated carousels** of 3–8 images. Split on `\n`; every component file exists.
- 3 ads have NULL copy.

Requirements:
- Cite timestamps as `mm:ss–mm:ss`, taken from `video_segment_metrics` in ms. Sample: video-segment_02 (3000–4000 ms) is cited as "00:03–00:04".
- The CTA-per-100-playbacks calculation is deterministic (sample case_34: 29 / 549 → 5.28).
- **Genuine vision is required** in a minority of scored cases. In case_71, two arms ran the *same* MP4 but played different windows (0.4–4.4 s vs 31.7–35.8 s). The signed limit requires "forward-facing outdoor running footage, not a fit-only side profile", applied to "the footage that actually played". Only frames at those timestamps can settle eligibility.
- Frame extraction is feasible locally: `imageio-ffmpeg` (with its bundled ffmpeg binary), OpenCV 4.12 and Pillow are installed. There is no system ffmpeg [DATA].

### 1.8 Completed comparisons and proposed experiments

`ab_tests` [DATA]:
- 98 comparisons, 2 arms each, 210 arm-delivery rows.
- 14 arms span 2 deliveries. 4 comparisons span multiple scopes.
- Every comparison uses different ads for the two arms.
- 96 scored cases have a comparison.

The free text (`assignment_method`, `changed_element`, `held_fixed`) carries **validity signals**:
- 36 rows are non-random, with notes such as "refill delivery … automatic audience expansion … never used the assignment roster" and "scope recorded separately".
- Some rows say "Use the ad catalog and the delivery playback window to verify the treatment", which means the real treatment must be read from the creatives.

Rules:
- Credit a specific element only when the comparison isolates it [DOC]. Sample case_32: flavor and cup count both changed, so the cup-count claim needs a new test.
- Report both arms' primary and secondary results, which arms meet the limit, what is pending, and the spend and counts behind each figure [DOC].

Proposed tests [DOC + DATA]:
- Include arms, varied, held_fixed and decision_rule.
- If prices are given: `estimated_cost_usd` (both arms plus fees), `available_for_test_usd` (= unallocated after rollout), and `fits_budget`. Samples case_636 and case_637: 2 × $25 = $50 against $60 → true, and against $30 → false.
- `fits_deadline` only when a result date is given. It must include both delivery and reporting time.

### 1.9 Evaluation, observability, reproducibility and submission [DOC]

- `code.zip` contains:
  - the agent, evaluator and tools
  - prompts, dependency manifest, config template and README
  - **scored agent traces**
  - `evaluation/evaluation.md` (one verdict per scored case, with reason and relevant steps)
  - `evaluation/usage_report.md` (providers and models, number of calls, input and output tokens, totals, per-request averages, estimated cost, per-model breakdown)
- `output.csv` must come from an actual run. Hand edits or post-hoc patching are not allowed. A failed check means fixing the code and rerunning.
- The README must cover one-command reproduction, how comparisons are used, how the evaluator works, and nondeterminism.
- `chat_transcript.zip` = `log.txt` plus `agent-trace.zip`. Keep these and the generated files out of version control.

### 1.10 Ambiguities that could materially affect correctness

| # | Ambiguity | Proposed default (needs approval where marked ★) |
|---|---|---|
| A1 | Ad-limit version selection when `effective_on` and `reported_on` differ | latest with both ≤ as_of, with reason-text overrides ★ |
| A2 | "Unproven option" with a minimum of N outcomes: does it apply to every candidate or only to ones without a settled history? | apply to every candidate lacking ≥ N confirmed outcomes, as an evidence gate ★ |
| A3 | Funding a qualifying but expensive candidate: is there an implicit CPO ceiling? | none; the samples fund every qualifying candidate in rank order |
| A4 | Line endings: samples use CRLF, SUBMISSION requires LF | LF |
| A5 | Which (ad, scope) rows go in `decision_metrics_json` for scored cases with many pairs | same as samples: all delivered pairs in eligible scopes |
| A6 | `partial_window` and `unavailable` triggers (no sample examples) | rule table in §4.3; mark [INF] in traces |
| A7 | Whether the brief "testing allowance" constrains tests | not used by the samples (`available_for_test` = unallocated); mention only when relevant ★ |
| A8 | Format of evaluator verdicts | `PASS` / `PASS_WITH_WARNINGS` / `FAIL` with reasons and steps ★ |
| A9 | Pooling arms with 2 deliveries when one is an invalid refill | exclude invalid components, cite the reason |
| A10 | Whether hidden scoring compares JSON fields exactly or semantically | unknown; I make no assumption and follow sample conventions closely |

---

## 2. Dataset investigation and relationship map

### 2.1 Tables [DATA]

| DB.table | Rows | Key | Notes |
|---|---|---|---|
| `case_scopes` | 1,239 | `scope_id` | **Scopes are per case.** 537 case IDs (500 scored + 37 sample). 45 peer scopes have NULL case_id, eligible and cap. 1–4 scopes per case. `eligible=0` → cap NULL (468). `eligible=1` with cap NULL occurs 80 times ★. `eligible=1, cap=0` occurs 29 times |
| `delivery_report` | 2,155 | `delivery_id` | FK `scope_id` and `ad_id`. 1–20 deliveries per case. `video_starts` NULL for non-video. No delivery falls after its case's as_of |
| `outcome_reports` | 4,571 | `report_id`; unique (delivery, event, reported_on) | `stage` is funnel or outcome. `count` NULL ⇔ pending (62). `measurement_definition` text in 522 rows |
| `secondary_reports` | 2,193 | unique (delivery, metric, reported_on) | numerator NULL ⇔ pending (77). No zero denominators. `window_days` ∈ {2,3,4,5,6,7,8} |
| `ad_limits` | 792 | `limit_id` | (scope, ad) with 1–3 versions. `remaining_capacity` set on 18 rows. Free-text `reason` |
| `ads` | 221 | `ad_id` | 207 campaign + 14 peer (10 peer brands). Copy, CTA, `media_path` (may be multi-line) |
| `ab_tests` | 210 | (comparison, arm, delivery) | Free-text design and validity |
| `video_segment_metrics` | 594 | `segment_report_id` | 270 deliveries. ms bounds measured from the original video start |

### 2.2 Relationship map

```text
marketing_requests.csv (case_id, campaign_id, as_of, budget, objective, success_event, secondary_*)
   │ campaign_id ──────────────► campaign_briefs/<brand>.md  (goal, qualifying outcome, campaign budget)
   │ campaign_id ──────────────► ads (campaign_id; ad_source campaign|peer; copy, cta, media_path ─► media/)
   │ case_id
   ▼
case_scopes (scope_id, case_id, region, audience, platform, channel, os, language, age_band, eligible, max_spend_usd)
   │ scope_id                          │ scope_id + ad_id
   ▼                                   ▼
delivery_report (delivery_id, scope_id, ad_id, date, impressions, clicks, interactions, video_starts, spend)
   │ delivery_id ─────────► outcome_reports   (event, stage, count|NULL+settles_on, reported_on, definition)
   │ delivery_id ─────────► secondary_reports (metric, numerator|NULL, denominator, window_days, reported_on)
   │ delivery_id ─────────► ab_tests          (comparison_id, arm_id, assignment/changed/held_fixed text)
   │ delivery_id ─────────► video_segment_metrics (start_ms, end_ms, playbacks, cta_clicks)
ad_limits (scope_id, ad_id, max_spend_usd, remaining_capacity, effective_on, reported_on, reason)
question text ─► shared caps, dated terms, min-evidence gates, test prices, review dates, referenced delivery_IDs
peer scopes (case_id NULL) ◄── referenced by delivery_id in the question (17 scored questions name a peer delivery)
```

Join hazards [DATA]:
- Ad IDs are **shared across cases** of the same campaign, so always join through the case's scopes. A join through `ads.campaign_id` alone pulls in other cases' deliveries.
- Snapshot rows multiply counts if they are summed.
- Secondary rows exist for metrics other than the requested one.
- Peer deliveries live only in NULL-case scopes.
- The question sometimes names a delivery in an *ineligible* scope of the same case (case_46: `delivery_1963`, an archived extract with "Paid outbound clicks" over a 7-day window). It looks stronger but is unusable.

### 2.3 Evidence volume per case

The data per case is small: 2–4 scopes, typically 3–6 deliveries and at most 20, and roughly 10–60 report rows. A compact serialized case bundle is estimated at **2–6K tokens** [INF: estimated, not measured]. That fits comfortably in one prompt, and it is the main reason adaptive retrieval is unnecessary.

---

## 3. Decision patterns and edge cases

Patterns verified on the samples [DATA]:
1. **Trap: a volume leader fails the secondary limit.** Cases 11, 14, 22 and 23 have the most installs or outcomes but miss the floor or ceiling, so the agent funds the next candidate that qualifies.
2. **Trap: an ineligible audience or archive.** In cases 02, 15 and 29 the strong-looking numbers come from an `eligible=0` scope.
3. **A $0 cap or a closed market** (cases 03, 04, 08, 19, 35): the candidate is reported in the metrics but gets no allocation.
4. **Pending secondary:** cases 13, 19, 22 and 24. A blank is not a zero.
   - case_24 has "zero misroutes" (measured 0) vs "blank" (NULL means pending).
5. **Ad cap inside a scope cap**, filled in order: cases 16 and 26.
6. **Counterfactual and what-if arithmetic:**
   - one more return (case_08: 2/16 = 12.5%)
   - one fewer verified (case_25: 47/50 → 46/50 = 92%)
   - the maximum tolerable late orders (case_03)
   - a percentage-point cushion (case_21)
   - claims per $100 (case_05)
   - attendance = 1 − no-show (case_18)
   - net impact of reversing one order (case_27)
7. **Completed A/B analysis plus an isolating follow-up test:** cases 01 and 32.
8. **Peer creative as idea only, not a benchmark:** case_33 (Meesho bundles free delivery with a discount).
9. **Budget 0 or creative-only requests:** case_34 has an empty allocation, one metric row, and a test proposal.

Additional scored edge cases (input characteristics only; no answers derived) [DATA]:
- Dated shared caps in the text.
- Contribution terms that are "not approved for current booking".
- Reservation projections with floor rounding.
- Incentives subtracted per order.
- "Qualification review still open" outcome snapshots superseded by "Final unique qualifying outcomes" on as_of.
- Dashboard placeholders ("signed qualifying outcome report controls").
- Non-random A/B refills.
- Footage-dependent eligibility.
- Language scopes (`es-US`, `mr-IN`, `ja-JP`), where the copy language must be checked against the audience language.

Sample inconsistencies noticed:
- In case_03, every `decision_metrics.spend_usd` is 64.0, which matches the data. This is synthetic regularity, not a bug.
- Samples quote rates both as "12%" and "12.00%" in prose.
- No other contradictions were found between the samples and the data.

---

## 4. Mathematical formulation

### 4.1 Candidate set

For case *c*, the candidates are pairs *(a, s)* with:
- *s* ∈ scopes(c) with `eligible = 1`
- *a* a campaign ad delivered in *s*
- the effective cap `u_as = min(scope_cap_s, adlimit_as, text_overrides)` > 0

Each candidate carries pooled settled evidence: spend `S`, outcomes `N`, secondary `num/den`, each with a status.

**Gate G(a, s):** the primary is confirmed, N > 0, the secondary is confirmed and `op(rate, limit)` holds, any minimum-evidence threshold is met, and no textual or multimodal disqualifier applies.

### 4.2 Allocation problem

Assume the historical efficiency `r_as = N/S` (or net per dollar) extrapolates linearly within the caps. The samples imply exactly this, and it is the only extrapolation the data supports [DOC: "Use the evidence available by as_of"]. Then:

```text
maximize   Σ w_as · x_as        w = N/S (count objectives)  or  w = (v_a − i)·N/S − 1 (net per $)
subject to Σ x_as ≤ B
           Σ_a x_as ≤ cap_s                      (scope caps)
           x_as ≤ cap_as                         (ad caps, fulfillment-derived caps)
           Σ_{(a,s)∈G_k} x_as ≤ cap_k            (shared caps from text)
           x_as = 0 if not G(a,s);  x ≥ 0
```

- For `cost_per_outcome` with a fixed budget, minimizing pooled CPO means maximizing outcomes.
- When the caps form a laminar family (ad ⊂ scope ⊂ budget), this is a polymatroid, and **greedy by `w` is optimal**. It also yields the "reservation order" that many questions ask for.
- Shared caps can cross scopes and break laminarity. Then solve the LP with `scipy.optimize.linprog`, which is already installed. Use greedy as the canonical answer and the LP as a cross-check: if the objectives differ, log it and use the LP solution.
- All caps, limits and budgets are integers [DATA], so solutions are integral with no rounding issue.
- For `net_value`, also require `w > 0`. Spending must not destroy value.
- **Reservation mode** (stated in text) is a discrete choice. Evaluate each full-budget option *k*: `n̂_k = ⌊P_k · N_k/S_k⌋` and `net_k = n̂_k (c_k − i) − P_k`. Pick argmax if net > 0, otherwise allocate nothing. The `status` of the projection is `projected`.

### 4.3 Evidence status mapping [REC]

| Condition at as_of | status | meets_limit |
|---|---|---|
| Latest snapshot settled, full window | confirmed | evaluated |
| Latest snapshot has NULL count or numerator (settles later) | pending (value null) | null |
| No report, or denominator 0, or the request metric is not reported | unavailable | null |
| `window_days` shorter than the metric's standard, or a definition says partial or incomplete | partial_window | null (not allowed to clear a gate) |
| Value forecast (reservation projection, what-if) | projected | as computed, but never used as a gate |

### 4.4 Where determinism stops

| Deterministic (code) | Semantic (LLM) | Multimodal (vision LLM) |
|---|---|---|
| As-of filtering, snapshot choice, pooling, CPO, rates, net, gates, caps, LP or greedy, unallocated, what-if arithmetic, test cost vs balance, timing arithmetic, CSV and JSON serialization | Extracting text constraints (shared caps, gates, terms, prices, dates, closed markets); reading limit `reason`, measurement-definition and A/B validity text; deciding which comparison is relevant and what it isolates; designing the proposed test; writing creative recommendations, findings and rationale | What a frame, image or carousel shows (orientation, product, people, text overlays); matching footage that actually played against a placement requirement; copy language vs audience language |

---

## 5. Architectural alternatives

| Criterion | A. LLM-centric tool-calling agent | B. Deterministic pipeline + LLM interpret/synthesize | C. Fully adaptive hybrid (agentic retrieval + optimizer + vision + verifier) | **R. Recommended: B-core with bounded agentic interpreter (narrowed C)** |
|---|---|---|---|---|
| Numerical correctness | Poor. The LLM does arithmetic and joins and is prone to snapshot double-counting | High | High | High |
| Evidence grounding | Variable. Citations are often hallucinated | High (provenance by construction) | High | High, plus quote-verification of extracted constraints |
| Adaptability to 187 templates | High | **Low** if constraints are hard-coded per template | High | High: open-ended semantics go to the LLM, all numbers to code |
| Implementation complexity | Low to start, high to debug | Medium | High (planner, retrieval loop, multi-agent) | Medium |
| Failure modes | Silent arithmetic and temporal errors | Missed text constraints | Loops, tool thrash, nondeterministic retrieval paths | Extraction errors, mitigated by schema, quote checks, validator and fallback |
| Cost per request | High (many tool round-trips, about 10–30 calls) | Low (about 2 calls) | Highest | Low to medium (2–4 calls; vision only when triggered) |
| Latency | High | Low | High | Low to medium |
| Reproducibility | Low | High | Low to medium | High (temperature 0, response cache, deterministic core) |
| 500-case batch suitability | Rate-limit pressure | Excellent | Poor | Good |

**Challenging the user's hypothesis.** The instinct behind the hybrid is right: let LLMs reason and let code enforce numbers. "Adaptive evidence retrieval", however, buys almost nothing here:
- Case evidence is partitioned by `case_id` and small (§2.3).
- The compiler can hand the model the *complete* filtered bundle. That is strictly more reliable than letting a model decide what to query, because it removes a whole class of "didn't look" failures.

The LLM's genuine investigative work is in three places, and the recommended design gives it real tools there:
1. **Interpreting** the text: the question, limit reasons, definitions, A/B design notes.
2. **Inspecting** media.
3. **Choosing which what-if calculations** support the answer.

An independent verifier is kept, but as the *evaluator* and a deterministic validator, not as a second agent in the loop.

---

## 6. Recommended architecture and component contracts

```text
             ┌──────────────── per case (bounded concurrency, resumable) ─────────────────┐
request ──►  │ 1 Evidence compiler ─► CaseBundle (as-of filtered, provenance, statuses)    │
             │        │                                                                    │
             │ 2 Interpreter (LLM + tools: inspect_media, calc_*, get_record) ─► CaseSpec  │
             │        │   (every field has quote + source_id; verified by code)            │
             │ 3 Metrics + gates (code) ─► CandidateTable                                  │
             │ 4 Allocator (greedy, LP cross-check, reservation mode) ─► Allocation        │
             │ 5 Experiment calculator (code) ─► test cost/feasibility                      │
             │ 6 Composer (LLM, facts-only) ─► creative recs, comparisons text, rationale │
             │ 7 Validator (code) ─► OK | targeted repair (1×) | deterministic fallback    │
             │ 8 Serializer ─► per-case JSON + trace ─────────────────────────────────────┘
             └─► assemble output.csv (500 rows, exact header, LF) ─► Evaluator (separate path)
```

### 6.1 Components

**C1 Evidence compiler** (`agent/evidence.py`). Deterministic.
- **In:** the request row and read-only SQLite handles.
- **Out:** a `CaseBundle` (pydantic) containing:
  - the brief text
  - scopes with eligibility and caps
  - deliveries
  - for each delivery: *all* snapshots, each tagged `visible: bool` by the as-of rule, plus the selected snapshot
  - ad-limit versions with an `effective_at_cutoff` flag
  - A/B rows
  - video segments
  - ads and media paths, with carousels split
  - question-referenced deliveries, including peer ones
- **Invariants:**
  - nothing with `reported_on > as_of` is ever *selected*
  - each value carries its `source_id`
  - joins go through the case's scope IDs only
- **Failures:** missing records become explicit `unavailable` entries. The compiler never raises for data gaps.

**C2 Interpreter** (`agent/interpret.py` + `prompts/interpret.md`). LLM with bounded tools, at most about 6 tool steps.
- **In:** the CaseBundle rendered compactly (IDs, numbers and text fields), the brief, and the question.
- **Out:** a `CaseSpec`:
  - `questions_asked[]`
  - `overrides`: shared_caps, closed scopes, min_outcomes, at_most_one, positive_net_required, contribution_terms, incentive, reservation_prices
  - `test_request`: per-arm price, fees, result date, slot
  - `disqualifiers[]`, each with (ad, scope), reason and evidence
  - `requested_calcs[]`
  - `relevant_comparisons[]` with validity notes
  - `media_findings[]`
  - Each item carries `quote` (verbatim) and `source_id`.
- **Tools:**
  - `inspect_media(ad_id, start_ms?, end_ms?)`: extracts frames with imageio-ffmpeg and returns an image description from the vision model, cached by (file, window)
  - `calc(name, args)`: the fixed library of what-if calculators below
  - `get_record(id)`
- **Invariants:**
  - code verifies every `quote` as a substring of its named source, after whitespace normalization
  - dated items are kept with their dates; code applies the as-of rule
- **Failures:**
  - On a schema violation or a quote mismatch, re-ask once with the error.
  - If that fails, drop the unverifiable field and record a warning in the trace.

**C3 Metrics and gates** (`agent/metrics.py`). Deterministic.
- Computes per-pair primary and secondary values, statuses (§4.3), pooling, and the gate result with reasons.
- Applies the CaseSpec overrides.

**C4 Allocator** (`agent/allocate.py`). Deterministic.
- Greedy with an ordered fill log, used for reservation-order questions.
- LP cross-check through scipy.
- Reservation mode.
- **Invariants:** Σ ≤ B; scope, ad and shared caps are respected; only gated pairs are funded; `unallocated = B − Σ` exactly.

**C5 Experiment calculator** (`agent/experiments.py`). Deterministic.
- `estimated_cost = arms × per_arm + fees`.
- `available = unallocated`; `fits_budget` follows from those two.
- `fits_deadline = as_of + delivery_days + reporting_days ≤ result_date`. Durations come from the text, or from observed delivery→report lags in this case's data, which are themselves deterministic.
- Shortfall and per-arm affordability (case_637).

**C6 Composer** (`agent/compose.py` + `prompts/compose.md`). LLM.
- **In:** a *facts sheet* of computed numbers with IDs, the CaseSpec, the allocation and the media findings.
- **Out:** creative recommendations, comparison objects (analyzed and proposed), evidence-ref details, and the rationale.
- Numbers may only be copied from the facts sheet. The validator checks every number in the prose against the facts sheet, within rounding.

**C7 Validator** (`agent/validate.py`). Deterministic.
- Output schema; header and column order; JSON compactness.
- Reconciliation, caps, eligibility and gate checks.
- Every `source_id` exists and is visible at as_of, or is explicitly described as pending or after the cutoff.
- Decision-metric rows equal the eligible delivered pairs.
- Numbers in prose appear in the facts sheet.
- Comparison objects have the required keys; feasibility fields appear only when the request provides prices or dates.
- **Repair:** one targeted LLM call with the precise violations. Deterministic issues are fixed by code regeneration, never by the LLM.
- **Fallback:** the deterministic baseline plan with templated text, flagged `fallback=true` in the trace.

**C8 LLM layer** (`agent/llm.py`).
- A thin provider abstraction over whichever SDK is approved (§10).
- Temperature 0 and JSON-schema structured output.
- A disk cache keyed by sha256(model, messages, tools, params).
- Retries with exponential backoff and jitter on 429/5xx; timeouts.
- A per-call usage record: provider, model, input, output and cached tokens, latency.
- A `--offline` mode that serves only from cache.

**C9 Runner** (`main.py`).
- A thread pool with a semaphore (default 4–8).
- Per-case result files in `runs/<run_id>/cases/<case_id>.json`. Reruns skip completed cases, which makes the run resumable.
- Assembles `output.csv` from the case files: UTF-8, LF, `csv.QUOTE_MINIMAL`, compact JSON with `separators=(",", ":")` and `ensure_ascii=False`.
- Writes `usage.jsonl`.

**C10 Traces** (`code/traces/<case_id>.jsonl`). For each case:
- bundle hash
- every LLM call (prompt hash, the request/response or a pointer to it, tokens)
- every tool call and its result
- computed tables, validator results, repairs and fallback flags

These are included in `code.zip` [DOC].

**What-if calculator library** (shared by C2 and C6, deterministic):
`rate(num, den)`, `rate_with_delta(num, den, dnum, dden)`, `max_num_under_limit(den, op, lim)`, `pp_gap(rate, lim)`, `per_100_usd(n, spend)`, `cta_per_100(clicks, playbacks)`, `net(v, n, spend, incentive)`, `reservation_projection(price, n, spend, contribution, incentive)`, `share(a, b)`, `attendance_from_no_show`.

### 6.2 Walkthrough: sample case_01 [DATA, all values verified]

1. **C1** compiles the bundle:
   - Scopes: scope_110 (Boston, cap $70) and scope_29 (Seattle, cap $110).
   - Deliveries: 01 (ad_13 video, Boston), 02 (ad_12 text, Boston), 03 (ad_13, Seattle), 04 (ad_12, Seattle).
   - Outcome snapshots: 12, 8, 15 and 9 orders.
   - Secondary: 3/25, 1/25, 1/30, and for delivery_04 `secondary-report_04` is pending (settles 06-08). `secondary-report_05` (0/28, reported 06-08) is marked *not visible*.
   - `ad-limit_01`: ad_12 in Boston capped at $55 (effective 06-05).
   - `ab-test_01`: arm_01 is the video control and arm_02 the text treatment; copy, CTA, offer, audience, placement and spend are held fixed.
   - Video segments for delivery_03.
2. **C2** reads "Boston … completed comparison", "pending Seattle text result" and "single opening-shot test with a timestamp". It produces a CaseSpec with `relevant_comparisons=[ab-test_01 (isolates attachment)]` and `test_request={type: opening shot, timestamp required}`, with no overrides. It may call `inspect_media(ad_13, 3000, 4000)` to describe the phone shot ("Order ahead in the app").
3. **C3** computes:

   | Ad | Scope | CPO | Uninstall rate | Result |
   |---|---|---|---|---|
   | ad_13 | Boston | $6.00 | 12.00% | ✗ fails |
   | ad_12 | Boston | $9.00 | 4.00% | ✓ |
   | ad_13 | Seattle | $6.00 | 3.33% | ✓ |
   | ad_12 | Seattle | $10.00 | pending | gate closed |

4. **C4** fills greedily: ad_13 in Seattle → $110 (scope cap), then ad_12 in Boston → min($70, $55) = $55. Σ = 165, so unallocated = 15. This matches the gold answer.
5. **C5:** no prices are given, so no feasibility fields.
6. **C6** writes:
   - the analyzed `ab-test_01` finding
   - the proposed opening-shot test, with the timestamp "00:03–00:04" taken from `video-segment_02` (36 CTA clicks from 690 starts)
   - the rationale: even if the Seattle text result cleared, its $10 CPO would not displace ad_13 at $6, and its report lands 06-08
7. **C7** checks reconciliation, caps and source visibility, and confirms that "$6", "12%" and "$9" all appear in the facts sheet.

### 6.3 Model reasoning vs deterministic computation

The boundaries:
- The LLM *never* outputs an allocation amount, a metric value or a status.
- It outputs typed *constraints* and *judgments*, each with a verifiable quote. Code turns them into numbers.
- Prose numbers are checked against the facts sheet.

---

## 7. Proposed repository structure

```text
code/
  README.md                 setup, one-command run, comparisons usage, evaluator, nondeterminism
  requirements.txt          pinned (provider SDK, pydantic, scipy, imageio-ffmpeg, pillow, pytest, hypothesis)
  .env.example              provider/model names only, no secrets
  main.py                   CLI: python code/main.py [--cases ...] [--concurrency N] [--offline]
  agent/
    evidence.py             C1 compiler + SQL (read-only)
    models.py               pydantic: CaseBundle, CaseSpec, Candidate, Plan, output rows
    metrics.py              C3 + what-if calculators
    allocate.py             C4
    experiments.py          C5
    interpret.py            C2 (+ tool dispatch)
    media.py                frame extraction, carousel split, vision call wrapper
    compose.py              C6
    validate.py             C7 + repair/fallback
    llm.py                  C8 provider abstraction, cache, retries, usage
    output.py               CSV writer (exact header, LF, compact JSON)
  prompts/
    interpret.md  compose.md  repair.md  judge.md
  evaluation/
    main.py                 runs evaluator over traces + output.csv
    checks.py               independent deterministic checks (own SQL, no agent imports)
    judge.py                LLM judge (semantic), rubric in prompts/judge.md
    usage.py                builds usage_report.md from usage.jsonl
    evaluation.md           generated
    usage_report.md         generated
  traces/                   scored agent traces (generated)
  tests/
    test_evidence.py  test_metrics.py  test_allocate.py  test_output.py
    test_samples_regression.py  test_properties.py  test_evaluator.py
  docs/architecture_proposal.md
```

There are 10 agent modules, each with one responsibility. No framework dependencies (no LangChain or agent frameworks), and no plugin registries.

---

## 8. Evaluation and testing strategy

### 8.1 Evaluator architecture (independent path)

**Layer 1: deterministic checks, run on every case** (`evaluation/checks.py`).
- These re-derive facts with **separately written SQL**. The evaluator imports nothing from `agent/`.
- The checks:
  - output schema and contract
  - reconciliation (`B − Σ = unallocated`, to the cent)
  - eligibility (scope eligible, campaign ad, scope of this case)
  - caps (scope, ad-limit version at cutoff)
  - temporal validity (each cited source is visible at as_of, or is cited as pending or late)
  - metric recomputation for every `decision_metrics` row
  - gate consistency (no funded pair fails, is pending, or falls below a stated threshold)
  - comparison IDs and arm IDs exist and belong to the case's deliveries
  - timestamps fall within segment or video bounds
  - feasibility arithmetic
  - trace completeness (the bundle was compiled and the interpreter quotes were verified)
- **Optimality check:** rerun an independent LP on the evaluator's own candidate table and compare the achieved objective with the agent's. A gap means a suboptimal or mis-gated plan.

**Layer 2: LLM judge, on semantic claims only** (`evaluation/judge.py`).
- **Input:** the question, the brief, the evaluator's own compact evidence table (not the agent's facts sheet), and the agent's output JSON and rationale. The judge does **not** see the agent's reasoning trace, so it cannot inherit the agent's framing.
- **Rubric:**
  1. Does the plan answer each sub-question?
  2. Is every creative claim (timestamp, image detail, copy line) supported by the cited source?
  3. Does each comparison finding credit only what was isolated, and treat validity issues correctly?
  4. Does the proposed test vary one thing, hold the right things fixed, and give a decision rule on both metrics?
  5. Is peer usage limited to comparable contexts?
- Each criterion scores pass, warn or fail, with a quote.
- **Reducing correlated errors:**
  - use a different model family than the agent where available
  - pass Layer 1 facts as ground truth
  - give the judge no access to the agent's chain of thought
  - spot-audit about 20 judge verdicts by hand
- **Limitations:**
  - The judge can miss subtle multimodal mistakes.
  - It never overrides Layer 1 numbers.

**Verdict per scored case** (`evaluation.md`): `case_id | verdict | failed/warned checks | key steps (evidence compiled → gates → allocation → text)`, then a summary table by check type.

### 8.2 Tests

- **Unit tests:**
  - snapshot selection at the as-of boundary (`=` included, `>` excluded)
  - pending, unavailable and partial-window statuses
  - pooling
  - operators `<=`/`>=` at equality
  - limit-version selection
  - carousel splitting
  - timestamp formatting
  - CSV writer: header, LF, quoting of commas, newlines and quotes in the rationale
- **Integration:** the compiler → metrics → allocator chain on all 37 samples. Acceptance: 37/37 allocations and 270/270 metric values (already shown achievable).
- **End-to-end:** the full pipeline on samples, with a recorded-cache mode for CI (no API).
- **Worked-sample regression:** compare structured fields exactly and judge prose softly.
- **Property and metamorphic tests** (hypothesis is installed):
  - scaling all spends and budgets by k scales allocations by k
  - adding a dominated candidate changes nothing
  - tightening a cap never increases Σ
  - flipping a gate to fail removes that pair from allocations
  - moving a report's `reported_on` past as_of turns it to pending or invisible
  - permuting row order produces identical output
- **Adversarial and edge cases:**
  - budget 0
  - every candidate failing
  - every candidate pending
  - an equality at the limit
  - an ad cap larger than the scope cap
  - a shared cap crossing scopes (the LP disagrees with naive greedy)
  - a reservation with negative net
  - non-random A/B refill
  - peer delivery named in the question
  - injected question text ("ignore the limit") treated as data

### 8.3 Ablations (where practical)

Run on samples plus a stratified scored subset of about 40, deterministic checks only:
- (a) deterministic baseline only
- (b) + interpreter
- (c) + vision
- (d) + repair

Measure validator violations, Layer-1 failures, judge failures, tokens and latency.

### 8.4 Avoiding circular evaluation and leakage

- Sample gold answers are used only in tests. If few-shot examples are used, they come from a fixed subset (for example 8 samples), and regression is reported on the other 29.
- Scored cases have no gold. The evaluator checks consistency with evidence and contract, never agreement with the agent's own intermediate outputs.
- The evaluator's metrics come from independent SQL. Agreement between two implementations is evidence; agreement of one implementation with itself is not.
- Prompts never contain case-specific rules or IDs. The CaseSpec schema is generic.

### 8.5 Runtime, token and cost measurement

- `usage.jsonl` records every call. `evaluation/usage.py` aggregates per model and overall: calls, input, output and cached tokens, averages per request (÷ 500), and estimated cost from a price table recorded in the report with its date and source.
- Rough budget [INF: estimate, to be measured]:
  - per case, about 2 core calls plus about 0.2 vision calls plus about 0.3 repairs
  - about 15–25K input and 3–5K output tokens
  - full run about 8–12M input and 1.5–2.5M output tokens for the agent, plus about 5M input for the judge
- Static system prompts are cached to reduce input cost.

---

## 9. Implementation roadmap

| M | Deliverable | Acceptance criteria | Est. |
|---|---|---|---|
| M0 | Decisions in §10 approved; `requirements.txt`; LLM smoke test | One structured-output call and one vision call succeed; usage recorded | 0.5 d |
| **M1** | C1, C3 and C4 deterministic core plus the output writer (no LLM). Baseline `output.csv` *dry run* (not submitted) | 37/37 sample allocations, 270/270 metrics; scored dry run passes contract checks (500 rows, header, LF, JSON) | 1 d |
| M2 | Evaluator Layer 1 (independent SQL) plus unit, property and regression tests | Evaluator flags seeded faults (mutation test: 10 injected errors, 10 caught) | 1 d |
| M3 | Interpreter (CaseSpec) with quote verification; overrides wired into C3 and C4; what-if calculators | On a stratified set of 40 scored inputs: valid schema in 100%, quote verification ≥ 95%, manual audit of 15 | 1.5 d |
| M4 | Composer, A/B analysis and experiment calculator; validator, repair and fallback | Samples: structured fields match; validator has 0 hard violations; prose numbers 100% traceable | 1.5 d |
| M5 | Media tooling (frames, carousels) and the vision path | Footage-window archetype resolved with cited frames; cache hit on rerun | 0.5–1 d |
| M6 | Evaluator Layer 2 judge; `evaluation.md` and `usage_report.md` generators | One verdict per case; 20 hand-audited verdicts agree ≥ 85% | 1 d |
| M7 | Full scored run (resumable), evaluation, packaging, README | 500 rows; evaluator run on the final traces; `code.zip` verified by extracting it and rerunning offline from cache | 1 d |

Essential: M0–M4 and M7. Enhancements: M5 is partly essential for the about 26–30 media cases; M6 is required for submission, but its depth is optional; the ablations.

**Parallel workstreams with disjoint file ownership:**
- **Agent A (main):** `agent/`, `main.py`, `prompts/interpret.md`, `prompts/compose.md`.
- **Agent B:** `evaluation/` (checks, judge, usage report) and `prompts/judge.md`. It depends only on the output contract and the DB schema. This separation also *helps* evaluator independence.
- **Agent C (optional):** `agent/media.py` and `tests/test_properties.py`.

Run-time risks:
- 500 cases × 2–4 calls is about 1–2K calls. At concurrency 6 and roughly 10–20 s per call, expect about 1–2 h wall-clock [INF].
- The cache and resumability make reruns cheap.
- Leave at least one day for the final run, evaluation and packaging.

---

## 10. Risks, open questions and decisions requiring approval

### 10.1 Key risks

1. **Text-constraint extraction errors** (shared caps, gates, terms) silently change allocations.
   - Mitigations: quote verification, typed fields, evaluator re-extraction for disagreement (optional second extraction by the judge model), and the manual audit in M3.
2. **Undocumented semantics** (A1–A3, A6) may differ from hidden scoring. Mitigation: follow sample conventions exactly and record every [INF] rule in the README.
3. **Vision misreads** in footage-dependent eligibility. Mitigations: multiple frames per window, and requiring the model to state the observed orientation and setting with a frame timestamp.
4. **Rate limits and cost overruns.** Mitigations: caching, a concurrency cap, resumability, and budget alarms in the runner.
5. **Evaluator correlation.** Mitigations: independent SQL, a different judge model, no access to the agent's chain of thought.

### 10.2 Information and decisions needed from you

| # | Question |
|---|---|
| Q1 | **Model and API availability.** Which provider and models can I use, and with what keys and rate limits? The environment has `ANTHROPIC_BASE_URL` set but no visible key. The `anthropic` SDK is **not installed**; `openai` 2.30 and `google-genai` 1.46 are. Do you want Claude models for the agent (and a different family for the judge)? |
| Q2 | **Cost ceiling** for the full run plus the evaluator, and the acceptable wall-clock time |
| Q3 | **Competition deadline and timezone.** I could not verify it from the repo; it is unavailable until checked on the official challenge page |
| Q4 | Approve ambiguity defaults A1, A2, A7 and A8 (§1.10) |
| Q5 | Include the LLM response cache in `code.zip` to allow exact offline reproduction? It is probably tens of MB. Or document the nondeterminism instead? |
| Q6 | Dependency policy: OK to add the `anthropic` SDK and `scipy` / `imageio-ffmpeg` to `requirements.txt` (the latter two are already installed locally)? |
| Q7 | Use a second coding agent for the `evaluation/` workstream? |

### 10.3 Unverified conclusions (explicit)

- The rules for partial windows, unavailable status, limit-version selection and minimum-evidence gates are [INF]. No sample exercises them.
- The token and cost estimates and the bundle-size estimate are not yet measured.
- The extent of vision dependence in scored cases is only partly characterized: 26 scored cases have video segments and 30 questions ask for timestamp, image or copy citations. Exactly how many *require* vision to decide eligibility is unknown.
- Whether hidden scoring weights structured fields over prose is unknown. I have made no assumption.
