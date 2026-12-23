# ADR-001: Revised architecture and decision policies

Status: **accepted** (2026-12-12). Decision-policy version: **`policy-2026.12.1`**.
Supersedes the conflicting parts of `architecture_proposal.md`. The accepted corrections come from `architecture_review.md`.
Contracts are specified in `contracts.md`.

## Decisions

| # | Decision | Replaces (proposal) |
|---|---|---|
| D1 | **The cutoff boundary sits in the evidence layer.** Any record published after `as_of` is *excluded* before it can reach a prompt, a tool response, the facts sheet, a cache key for decision inputs, or `evidence_refs`. Exclusions leave only an ID-level receipt in the trace, which the model never sees. | Visibility flags on full snapshots (§6 C1) |
| D2 | **A typed decision specification (`DecisionSpec`, IR v1) is the central contract.** The model proposes obligations, constraints, terms, assessments and deliverables. Each one carries source references and a resolution state. Code validates references, selectors, units, dates and lowering. The model never writes SQL, code or free-form expressions. | Flat override list (§6 C2) |
| D3 | **Fail closed.** An unresolved or conflicting material obligation stays in the ledger. Only the decisions it could affect are blocked (allocation 0 for the affected selector, or the whole plan when the selector is unknown). Interpretation failure never falls back to a *less* constrained plan. | "Drop failed field, deterministic fallback" (§6 C2/C7) |
| D4 | **One compiled optimization model, with the solver chosen by structure.** HiGHS LP for divisible plans with arbitrary linear rows, and HiGHS MILP when there are binaries (whole blocks, exclusive choices) or when an LP vertex is off the cent grid. Objectives are solved lexicographically by stage, never merged with epsilon weights. Every plan is re-verified exactly (`Fraction`, cents) before release. Greedy is kept only as a test oracle. | Greedy + LP cross-check (§4.2) |
| D5 | **Gates are typed by scope.** A secondary-rate constraint is `per_placement`, `portfolio` or `per_market`, and declares its evidence basis (`confirmed` or `projected`). Aggregate rates are lowered as `Σ(num − L·den) ≤ 0` on compatible counts and are never averages of percentages. | Global per-placement gate (§4.1) |
| D6 | **Snapshots follow authority.** Within a (delivery, event) or (delivery, metric) series, the latest *visible* report is used unless a typed model assessment cites an explicit authority or maturity note. Distinct deliveries are pooled only when cohorts are compatible (same event or metric, same `window_days`, not excluded by an assessment). An unusual window length alone does **not** mean `partial_window`. | Latest snapshot + duration heuristic (§1.5) |
| D7 | **Media observations are bound to the delivered window.** They are keyed by (case, delivery, ad, asset sha256, start_ms, end_ms). A whole-master observation never stands in for a served window. | Ad-level inspection |
| D8 | **Provider-independent inference interface.** It supports structured output, tool requests driven by the application (the model returns `tool_requests` and the application dispatches them from a restricted registry), optional images, normalized usage and capability flags. The live adapter is the **Claude CLI** (`claude -p`, schema-constrained JSON, stream-json for images, all tools disabled, settings/MCP/slash commands isolated). A fixture adapter serves offline tests. | SDK assumption |
| D9 | **Reproducibility.** A local response cache and atomic per-case checkpoints are for development only. Raw caches and scored-case replay inputs are **never** shipped in `code.zip`. Scored traces are audit artifacts and no code path reads them back as inference input. | Shipping a cache (§10 Q5) |
| D10 | **The evaluator is independent.** It implements its own checks from `contracts.md` and the raw dataset, and does not import `campaign_agent`. This workstream provides only the contracts and production-side validation. | — |

## Decision policies (`policy-2026.12.1`)

Labels: **[PUB]** published requirement; **[INF]** inferred policy, to be disclosed in the README and the trace.

| ID | Policy | Basis |
|---|---|---|
| P-CUTOFF | Evidence is usable iff `reported_on ≤ as_of`, inclusive. A future *event date* announced in a visible record (`settles_on`, a future `effective_on`) may be cited as a schedule. It never establishes a value. | [PUB] cutoff; inclusivity [INF] (sample-consistent) |
| A1 | Spend limits. Publication `≤ as_of` is always required. For current commitments, use the term effective at the cutoff (`effective_on ≤ as_of`), with explicit supersession first, then the latest effective date, then the latest publication. An announced future revision or an unapproved draft never grants current permission. A future service date uses only terms published by the cutoff that apply to that date, and only when the commitment is explicitly authorized. | [INF] |
| A2 | Minimum evidence. A requested minimum of N confirmed outcomes applies to every relevant option unless controlling evidence establishes comparable prior proof or an explicit exemption. A nonzero settled count alone is not proof. The test compares the unrounded confirmed count in the option's compatible cohort; pending or mismatched counts never satisfy it. | [PUB] wording + [INF] applicability |
| A7 | Testing. `available_for_test_usd` = the post-rollout balance, and `fits_budget` = `estimated_cost ≤ available` [PUB]. Any campaign testing allowance, authorization or remaining capacity is assessed separately and reported as its own fact. An unknown remaining allowance is never assumed to equal its face value. Test cost is never deducted from rollout or from `unallocated_budget_usd` [PUB]. | mixed |
| A8 | Evaluator verdicts are `PASS`, `PASS_WITH_WARNINGS` or `FAIL`, with per-check structured results. Warnings are for non-material issues only. Hard-constraint violations, unsupported material claims and unassessed mandatory checks are `FAIL`. | [INF] format |
| O1 | Objective order. Ordinary divisible `cost_per_outcome` rollout without contrary instruction is `utilization_first`: maximize supported spend, then outcomes at that spend. Explicit primary-first requests, fixed offers, `max_confirmed_outcomes` and `net_value` optimize the stated criterion first: pooled CPO via a Charnes–Cooper stage, count, or net. A material alternative reading is recorded with its consequence. | samples [PUB-example] + [INF] |
| P-GATE | An ad and scope pair is fundable only if its primary is `confirmed` with outcomes > 0, and every applicable per-placement rate gate is `confirmed` and passes (inclusive comparators). Portfolio and market rates are model rows (D5). | samples |
| P-SCOPECAP | A NULL `max_spend_usd` on an `eligible=1` scope means no scope-level cap is published; spend is still bounded by ad limits, typed caps and the budget. `eligible=0` is never fundable. A cap of 0 is fundable at $0 only. | [INF] (80 scored scopes) |
| P-CAPACITY | `remaining_capacity = 0` blocks the pair. A positive capacity count has no generic spend conversion; it is recorded as an unresolved capacity obligation unless a typed conversion is provided. | [INF] |
| P-MONEY | Money, rates and comparisons use exact `Fraction` arithmetic. Rounding happens only at presentation: metrics to 2 dp; allocations on the cent grid, written as an integer when whole. | [PUB] JSON conventions + [INF] |
| P-METRIC-ROWS | `decision_metrics_json` has one row per delivered (ad, scope) pair in `eligible=1` case scopes. This is the sample convention. Decision-relevant extras may be added. | samples |

## Consequences

- Greedy reproduction is no longer the production path. Sample parity is now a regression test of the LP and MILP engine.
- More states reach the output: `unresolved` obligations, and solver status values other than `optimal`. Downstream text must explain held-back spend.
- The live provider depends on a signed-in local Claude CLI. Portability and rate limits must be measured before the full run.


## Amendment 1 (2026-12-13): `policy-2026.12.2`, `contracts/1.1`

These revisions follow the independent evaluator's findings on run `run-20261212T162827Z-f5cce327`.

| ID | Change | Basis |
|---|---|---|
| O1' | The spec records the effective ordering. `max_confirmed_outcomes` and `net_value` are always `primary_first` (this was already the solver's behaviour; the recorded field was misleading). | [INF] policy, representation fix |
| P-CAPACITY' | A positive `remaining_capacity` without a unit or conversion is reported as an `unconverted` receipt, and the signed dollar cap governs. Sample case_01 funds the $55 cap with capacity 12, so blocking would contradict the worked plan. No conversion is invented. Typed `capacity_limits` with `qualifying_outcomes` units are enforced. | sample + [INF] |
| E1 | Evidence obligations: when a limit in force states a content requirement, the funding decision must be grounded on an observation of the delivered window, or the pair is held. Creative-claim and treatment obligations trigger investigation; the application inspects if the model did not. | review §6 |
| C1 | Claims cite typed facts. Numbers in prose are rendered from facts with receipts. Evidence-ref details must be source-bound. Funnel counts cannot stand in for qualifying outcomes. | review §8, evaluator finding case_35 |
| R1 | Provider pacing: a shared rate gate (minimum spacing plus a global cooldown on 429). Each attempt is ledgered. Transient failures are never checkpointed. Checkpoints are self-checksummed. | runtime evidence |
