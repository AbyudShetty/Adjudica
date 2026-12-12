# External contracts (`contracts/1`, policy `policy-2026.12.1`, IR `decision-spec/1`)

This document lets the independent evaluator be built **without importing `code/agent`**.
- Machine-readable JSON Schemas live in `code/contracts/schemas/*.schema.json`. Regenerate them with `python -m agent.contracts` from `code/`.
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
