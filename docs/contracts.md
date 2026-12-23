# External contracts (`contracts/1`, policy `policy-2026.12.1`, IR `decision-spec/1`)

This document lets the independent evaluator be built **without importing `campaign_agent`**.
- Machine-readable JSON Schemas live in `contracts/schemas/*.schema.json`. Regenerate them with `python -m campaign_agent.contracts` from `code/`.
- If prose and schema disagree, the schema wins.
- Decision policies are in `adr_001_revised_architecture.md`.

## 1. Inputs

| Item | Contract |
|---|---|
| Requests | `dataset/marketing_requests.csv` (scored) and `dataset/sample_marketing_requests.csv`, UTF-8. One row validates as `Request.schema.json`; empty cells become `null`. Money and percentages stay as **decimal text** and are parsed exactly. |
| Evidence | The 8 SQLite DBs under `dataset/`, opened read-only, plus `campaign_briefs/*.md` mapped by the `` `campaign_NN` `` token, plus `media/`. |
| Cutoff | A row is visible iff `reported_on ≤ as_of`, with ISO dates compared as strings. For deliveries the date field is `delivery_date`. Inclusive. |
| Case boundary | `case_id → case_scopes.scope_id → delivery_report → reports`. Ad IDs are reused across cases, so never join by `ad_id` or `campaign_id` alone. A `delivery_N` named in the question resolves to research evidence only if its scope has `case_id IS NULL` (peer). If it belongs to another case it is rejected. |

## 2. Output (`output.csv`)

- Header, exactly: `case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale`.
- UTF-8, LF line endings, RFC-4180 quoting.
- Each `_json` cell is a compact, single-line JSON array of objects (`[]` when empty). No NaN.
- The parsed form is `OutputRow.schema.json`: the `_json` suffix is dropped and cell JSON decoded.
- Field semantics follow `dataset/output_json.md`.

Production conventions the evaluator can rely on:
- `allocation_usd` is on the cent grid and written as an integer when whole.
- `Σ allocation_usd + unallocated_budget_usd == budget_usd` exactly.
- Proposed test costs are never part of allocations.
- `decision_metrics_json` has one entry per delivered client (ad, scope) pair in `eligible=1` scopes. Each entry also carries:
  - `spend_usd` and `qualifying_outcomes`
  - `secondary.numerator` and `secondary.denominator` (null unless the status is `confirmed` or `partial_window`)
- Rounding is half-even to 2 dp at presentation only (sample convention: 82/16 → 5.12).
- `primary.unit` is `"count"` for `max_confirmed_outcomes`, otherwise `"USD"`.
- `net_value` = (unit contribution − incentive) × outcomes − spend.
- Status vocabulary: `confirmed | pending | unavailable | partial_window | projected`. `meets_limit` is null unless the secondary is `confirmed`.

## 3. Run layout and identifiers

```text
runs/<run_id>/manifest.json           RunManifest.schema.json
runs/<run_id>/usage.jsonl             UsageRecord.schema.json, one line per model call (cache hits flagged)
runs/<run_id>/cases/<case_id>.json    case result (see §6)
runs/<run_id>/output.csv              the CSV produced by this run (scored run also writes <repo>/output.csv)
traces/<run_id>/<case_id>.jsonl       TraceEvent.schema.json, one event per line, seq strictly increasing
```

- `run_id` = `run-YYYYMMDDTHHMMSSZ-<8 hex>`. `case_id` = the request `case_id`. `call_id` = `<case_id>:<role>:<n>`.
- Fingerprints are hex sha256.
  - `manifest.input_fingerprints` maps each dataset-relative path to its file hash.
  - `prompt_fingerprints` maps each prompt file to its hash.
  - Case evidence fingerprint = sha256 of the canonical JSON of the visible evidence view (keys sorted, compact).
- Versions travel on every artifact: `contract_version`, `policy_version`, `spec_version`. Every `TraceEvent` carries `policy_version`.

## 4. Provenance (`SourceRef`)

`{source_type, source_id, field?, quote?}`:

| source_type | source_id | field | quote rule |
|---|---|---|---|
| `request` | `case_NN` | a Request column (usually `question`) | verbatim substring after whitespace and quote normalisation, case-insensitive |
| `brief` | `campaign_NN` | — | verbatim substring of the brief |
| `record` | a visible DB primary key (`ad-limit_12`, `outcome-report_3`, `ab-test_1`, `scope_4`, `ad_7`, ...) | column name (`reason`, `measurement_definition`, `assignment_method`, `ad_copy`, ...) | verbatim substring of that column |
| `media` | `media-obs:<sha256-prefix>` | — | substring of the recorded observation text |
| `calc` | `calc:<n>` | — | none (references a calculator receipt in the trace) |

Every `evidence_refs_json[].source_id` is a visible record ID, a `case_NN`/`campaign_NN`, or a `media-obs:` ID.

## 5. Trace events (`TraceEvent`)

Envelope: `{schema:"trace-event/1", run_id, case_id, seq, ts, type, policy_version, payload}`.

| type | payload |
|---|---|
| `case_start` | `request`, `evidence_fingerprint` |
| `evidence_compiled` | `counts`; `visible_ids` per table (`scopes, deliveries, outcome_reports, secondary_reports, ad_limits, ab_tests, video_segments, ads, peer_deliveries`); `brief_path` |
| `evidence_excluded` | `receipts`: `[{kind: excluded/rejected_reference, table?, id, reason}]` (IDs only; never shown to a model) |
| `tool_request` / `tool_result` | `turn, tool, args` / `turn, tool, ok, record_ids, observation_id?, summary` |
| `llm_call` | `role, provider, model, call_id, prompt_sha256, schema_sha256, cache_hit, status, usage` |
| `spec_proposed` | `turn, spec` (DecisionSpec JSON) |
| `spec_validated` | `results` (ValidationResult[]), `coverage_gaps` (`[{kind,text,start}]`) |
| `metrics_computed` | `rows` (decision-metric rows for delivered client pairs in eligible scopes) |
| `optimization` | `objective, ordering, solver, status, stages[], candidates[{var_id, ad_id, scope_id, kind, ub_usd}], rows[{row_id, origin, op, rhs}], gate_log[{pair or option, fundable, why[]}], blocked[], applied_caps[]` |
| `plan_verified` | `checks[{check, ok, lhs, op, rhs, binding}]`, `binding[]`, `allocations`, `unallocated` |
| `synthesis` / `repair` | `fields`, `numeric_claims_checked`, `issues` / `attempt, reasons` |
| `validation` | `results` (ValidationResult[]) |
| `case_end` | `status: ok \| held \| degraded \| error`, `output_row_sha256`, `fallback` (bool), `unresolved` (obligation IDs) |
| `error` | `where, message` |

All decimal and money values in payloads are strings (exact fractions as `"a/b"` or decimals) unless they are presentation values.

## 6. Case result (`runs/<run_id>/cases/<case_id>.json`)

`{case_id, status, output_row: <row with *_json values as JSON arrays>, spec: DecisionSpec, plan: {status, solver, allocations[{ad_id, scope_id, amount (exact decimal string), kind}], unallocated, binding}, validation: ValidationResult[], unresolved: [obligation ids], evidence_fingerprint}`. `status` ∈ `ok | held | degraded | error`.

## 7. Usage (`UsageRecord`)

One record per inference attempt, including cache hits (`cache_hit: true`, tokens as originally recorded) and failures.
- Token fields are provider-reported and may be `null` when unavailable.
- `cost_usd_reported` is the provider's own estimate (the Claude CLI reports list-price `total_cost_usd`).
- The roles `interpret | media | synthesize | repair | smoke` belong to production. `judge` is reserved for the evaluator, which must write its own usage file.

## 8. Validation results (`ValidationResult`)

`{check_id, severity: critical|high|medium|info, status: pass|fail|warn|not_assessed, message, refs[]}`. Check-ID prefixes used by production:
- `spec.*`
- `ref.<kind>.<id>`
- `selector.*`
- `type.*`
- `fidelity.*`
- `temporal.*`
- `coverage.*`
- `output.*`
- `plan.*`
- `claims.*`

Evaluator verdict policy (A8): `PASS`, `PASS_WITH_WARNINGS` or `FAIL`. Any `critical` or `high` failure, any unsupported material claim, or any `not_assessed` mandatory check means `FAIL`.

## 9. DecisionSpec (IR v1), summary

Full schema: `DecisionSpec.schema.json`. Top-level fields:
- `mode`
- `objective{ordering}`
- `obligations[]`, each with resolution `applied|not_applicable|superseded|conflict|unsupported|missing_evidence|unresolved` and an `affects` selector
- `spend_caps[]`, versioned by `group`, with `published_on`, `effective_on`, `approval` and `supersedes`
- `prohibitions[]`
- `min_evidence[]`
- `rate_constraints[]` (`per_placement|portfolio|per_market`, basis `confirmed|projected`)
- `terms[]` (contribution, incentive, value, test price, test fee; dated; `approved_for_current`; `net_of`)
- `bookings[]` (whole blocks; `floor_hist_rate|signed_counts`)
- `exclusive_groups[]`
- `assessments[]` (record maturity, authority, pooling exclusion)
- `experiment`
- `deliverables[]`
- `assumptions[]`

Selectors are `{ad_ids?, scope_ids?}`, expanded by code to explicit delivered (ad, scope) pairs.

---

# Revision `contracts/1.1` (additive), policy `policy-2026.12.2`, IR `decision-spec/1` with 1.1 fields

All 1.0 fields are unchanged. Readers that ignore unknown fields keep working. The schemas in `contracts/schemas/` are regenerated.

## A. Inference attempts (closes the evaluator's "immutable attempt ID" gap)
- `usage.jsonl` holds **one record per attempt**, including rate-limited and failed retries and dev-cache hits. New optional `UsageRecord` fields:
  - `attempt_id` (`att-<16 hex>`, unique and immutable). `call_id` now equals `attempt_id`, so it is never reused across retries or resumes.
  - `retries` is the zero-based retry index of that attempt.
  - `prompt_sha256` = sha256 of canonical JSON `{"system": <system prompt>, "messages": [{"text": <text>, "images": [<sha256 of each image file>]}]}` (keys sorted, compact separators).
  - `schema_sha256` = sha256 of the canonical JSON schema.
  - `resolved_model` is the provider-reported model(s). `cache_origin` is `"dev_cache"` or null.
- The `llm_call` trace payload carries `role, provider, model, resolved_model, status, cache_hit, attempt_ids[], attempts[{attempt_id, status, error, latency_ms, gate_wait_s}], prompt_sha256, schema_sha256, usage`. Every `attempt_id` there also appears in `usage.jsonl`.
- The `media` role (vision calls) is linked through `media_observation.model_attempt_ids`.

## B. Media observation receipts (closes the "structured observation receipts" gap)
Trace event `media_observation`, payload `{observation: <receipt>}`. The case result also carries `media_observations[]`. Receipt (`schema: "media-observation/1"`):
- `observation_id` (`media-obs:<12 hex>`), `ad_id`, `delivery_id`
- `segment_ids[]`: the segments overlapping the window
- `purpose`: `eligibility | treatment | creative_claim`
- `origin`: `model` or `application:<obligation id>`
- `basis`: `delivered_window_from_segments | requested_window | master_unknown_window | image`
- `assets[{path, sha256}]`: carousel order is kept
- `requested_window_ms [start, end]`: clamped to the asset duration, with `video_duration_ms` and `window_label`
- `frames[{frame_id: "<observation_id>#f<i>", index, requested_ms, decoded_ms}]`: for images, `#img<i>` plus `asset`
- `contact_sheet_sha256`
- `extraction_status`: `ok | failed | no_media`
- `observation_status`: `ok | failed`
- `question`, `observation_text`, `features[{feature, present: yes|no|unclear, frames[]}]`, `visible_text[]`, `uncertainty`
- `model_attempt_ids[]`, `provider`, `model`

Frames always include the window bounds (inset 80 ms) and the edges of overlapping segments. Sparse frames are observations; they do not prove absence.

## C. Evidence obligations
Trace event `evidence_obligations`, payload `{phase: detected | final, obligations[{id, purpose, ad_id, scope_id, delivery_id, window_ms, question, trigger{source_type, source_id, field, quote}, satisfied_by[], status: open | satisfied | failed}]}`.
- **Eligibility obligations** come from a limit in force at the cutoff whose reason states a content requirement. They must be satisfied by an observation covering the delivered window, AND some spec item must cite that observation (`source_type: "media"`). Otherwise the pair is held by an `unresolved:<obligation id>` obligation (`missing_evidence`), and validation reports `evidence.obligation.<id>` as fail.
- **Treatment and creative_claim obligations** report pass or warn and are not blocking. Synthesis requires a media observation for visual creative claims.

## D. Claim receipts (closes the "typed claim receipts" gap)
Synthesis prose cites typed facts with placeholders, and code renders the values. Trace event `claims`, payload `{receipts[], fact_count}`. The case result also carries `claims[]`. Receipt:
- `field`: `rationale | creative[i].proposed_change | creative[i].reason | creative[i].reference | comparison[i].finding | comparison[i].decision_rule | evidence[i].detail | evidence.core`
- `fact_id`
- `entity`: any of `ad_id, scope_id, region, delivery_id, comparison_id, arm_id, segment_id, option_id, case, metric, event, stage`
- `statistic`, `value`, `unit`
- `basis`: `observed | derived | projected | plan | request | schedule`
- `sources[]`

Production enforcement:
- No literal digits in prose, except record ids, unit phrases ("per 100"), and verbatim quotes of visible text.
- An evidence-ref detail may cite only facts whose `sources` (or entity ids) include that ref's `source_id`.
- Entity binding is checked per sentence and reported as a warning.
- Creative recommendations on media ads carry `media_observation_ids[]`. Their timestamps must fall inside recorded segment or observed windows. Each rendered rationale has its whitespace flattened exactly as it is written to the CSV, so `output_row_sha256` hashes the serialized content.

## E. Bookings as placement vectors (closes the "multi-placement booking vector" gap)
- `BookingOption` gains `components[{ad_id, scope_id, spend_usd, signed_outcomes?, signed_numerator?, signed_denominator?}]` and `overlaps_with[]` (symmetric pairwise exclusion). The single-pair form is still accepted.
- The `optimization` trace payload adds `booking_options[{var_id, option_id, price, components[]}]` and `capacity_receipts[]`.
- `plan_verified` and the case-result `plan` add `selected_options[{option_id, var_id, price, projected_outcomes, projected_net, components[]}]`.
- Output allocation rows are component spends merged by (ad, scope).
- Components contribute their spend to the budget, scope caps, ad limits and typed caps. Their reviewed-cohort counts contribute to portfolio rows (`Σ(num − L·den)`) and to per-market rows (grouped by component scope).

## F. Capacity
- A DB `remaining_capacity > 0` with no unit conversion produces a receipt `{limit_id, pair, remaining_capacity, dollar_cap_applied, status: "unconverted", why}`. The signed dollar cap governs, and no conversion is invented.
- `remaining_capacity = 0` blocks the pair.
- The IR adds `capacity_limits[{id, selector, units, capacity, sources}]`. Only `qualifying_outcomes` units are lowered (historical outcomes per USD for divisible spend, projected outcomes for bookings). Other units produce an `unconverted` receipt.

## G. Report selection and pooling
- `metrics_computed` adds `report_selection{"<ad>|<scope>": [{delivery_id, series, selected, rejected[{report_id, reported_on, reason}], reason}]}`, with reasons `superseded_by_later_visible_snapshot | assessment:<authority> | controlling_report_selected`. It also adds a `pooling_policy` string.
- The evidence fingerprint is sha256 of canonical JSON of the visible view: `{scopes, deliveries, outcome_reports, secondary_reports, ad_limits, ab_tests, video_segments, ads, peer, request, brief}` (dicts keyed by primary id, lists in primary-key order, `default=str`).

## H. Other
- The `objective.ordering` recorded in the final spec is the ordering the solver used. Policy O1: `max_confirmed_outcomes` and `net_value` are always `primary_first`. Normalization is recorded in `spec.assumptions`, and `plan.ordering` is added.
- `ExperimentRequest` adds `earliest_start_date, min_units_per_arm, available_units_per_arm, assignments_per_arm_per_day`.
  - `delivery_days` defaults to `ceil(min_units_per_arm / assignments_per_arm_per_day)`.
  - The start date is day zero: `earliest_result_date = max(as_of, earliest_start_date) + delivery_days + reporting_days`.
  - `fits_deadline` = `earliest_result_date ≤ result_date` AND units are feasible. It is null when durations are not established.
  - Proposed comparisons may also carry `start_date, delivery_days, reporting_days, earliest_result_date, units_feasible`.
- `manifest.input_fingerprints` now includes every file under `dataset/`, including the media assets.
- Checkpoints (`runs/<run_id>/cases/<case_id>.json`) carry `output_row_sha256` and `checkpoint_sha256`, which is sha256 of the canonical body without that key. Corrupt checkpoints are renamed `.corrupt` and re-run.
