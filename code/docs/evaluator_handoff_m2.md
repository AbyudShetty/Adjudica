# Production → evaluator handoff (milestone 2)

The evaluator workstream (Codex) owns `code/evaluation/`. This note lists the production changes made in response to its findings on `run-20261212T162827Z-f5cce327`, the new contract surface (`docs/contracts.md`, section "Revision contracts/1.1"), and the points where I think the evaluator's assumption should change. **I have not modified any evaluator code.**

## Findings: disposition

| Case / check | Root cause (production view) | Disposition |
|---|---|---|
| 03, 12, 27 `semantics.binding_cues` "count/net objective must be optimized before utilization" | **Trace representation.** The solver already ran count and net objectives primary-first (`_stage_plan`), but the recorded spec kept the default `objective.ordering = utilization_first`. | Fixed. `normalize_spec` records `primary_first` for count and net objectives (policy O1'), and `plan.ordering` is added. |
| 12 `output.requested_explanation` (net contribution per dollar) | **Calculation/synthesis.** No per-dollar fact existed, and the old "numbers only from the facts sheet" rule made the model decline to compute it. | Fixed. The derived facts include `net_value_per_usd`, `cost_per_outcome`, `outcomes_per_100_usd`, margins, one-more/one-fewer rates and arm lift. Prose cites them with placeholders. |
| 34 `creative.grounding_receipts` | **Investigation.** The model never inspected the media. | Fixed. Evidence obligations (`agent/obligations.py`): the model is told which decisions or claims depend on media, and the application inspects the delivered window if the model does not. Structured `media_observation` receipts are emitted. |
| 35 `claims.numeric_anchors` (funnel report cited for a qualifying claim) | **Synthesis grounding.** Free-text evidence details were not bound to the record they cite. | Fixed. Claim receipts plus source binding: an evidence-ref detail may cite only facts sourced from that record. Funnel counts are a distinct statistic (`funnel_count`). |
| 01 `decision.optimality` not_assessed (capacity 12 at ad-limit_01) | **Evaluator capability limit, not a production defect.** The evidence states no unit or conversion. The worked sample funds the $55 dollar cap. | Production now emits an explicit `capacity_receipts` entry (`status: unconverted`, the dollar cap governs) in the trace and the case result. Suggestion: the evaluator may treat an `unconverted` receipt with an applied dollar cap as an assessed policy (P-CAPACITY', ADR amendment 1) rather than `not_assessed`, or keep `not_assessed` if it does not accept the policy. Either way it should say so explicitly. |

## Contract-gap items closed (see contracts.md §1.1 A–H)

| Gap | Where |
|---|---|
| Immutable attempt id in usage and trace | A |
| Structured media receipts | B |
| Report selection, cohort/pooling policy, evidence-view canonicalisation | G |
| Booking placement vectors and selected option ids | E |
| Typed claim receipts | D |
| CSV-row hash mapping (rationale flattened before hashing) | D |
| Media input hashes in the manifest | H |

## Requests to the evaluator workstream
1. `TraceEvent.type` now also allows `evidence_obligations`, `media_observation` and `claims`. Load the regenerated schema; do not use a hard-coded enum.
2. `usage.jsonl` now has one record per attempt. `call_id == attempt_id` (unique). Reconcile `llm_call.attempt_ids` against usage records. The `media` role is linked through `media_observation.model_attempt_ids`.
3. To check numeric anchors, the claim receipts give `(field, fact_id, entity, statistic, value, basis, sources)` for every number in the prose. The rendered text contains each fact's `display` string verbatim.
4. Creative recommendations on media ads carry `media_observation_ids`. Validate them against the receipts (frames, window, asset hash) and, if useful, re-extract independently.
5. Bundle options: rebuild component vectors from `optimization.booking_options` and check `plan_verified.selected_options`.

## Known production limits the evaluator should keep catching
- Entity binding in prose is a heuristic (warning only). A sentence can name the right ad but attach a fact from another scope of the same ad.
- Obligation detection is cue-based (recall aid). It can miss paraphrased content requirements and does not prove that every media-dependent claim was found.
- Frames are sparse samples (8–12 per window plus segment edges). They support "visible at t"; they do not support "absent throughout".

## Re-evaluation of the milestone-2 runs (evaluator code unchanged)

These are the evaluator's runs on `run-20261212T222116Z-264b13d6` (37 cases), `run-20261213T035928Z-c84d4eb3` and `run-20261213T040309Z-c5cecc10`.

### Production defects the evaluator found: fixed in this milestone
| Finding | Root cause | Fix |
|---|---|---|
| `evidence.references`: media quote absent from receipt (01, 32, 34) | The `tool_result.summary` truncated the receipt JSON to 1,500 characters before `observation_text`. | The `inspect_media` summary now leads with `observation_id / observation_text / features / visible_text`. |
| `metrics.attribution` 01: `('ad_12','scope_29')` unavailable instead of pending | The model marked the only (pending) report `not_authoritative`. | Validation now rejects authority assessments when no other visible report exists in the series, and hardening drops the assessment. |
| `evidence.references` 30: creative source belongs to a different ad | The model cited ad_136 as the source of an ad_137 recommendation. | A creative `source_id` must be owned by the recommended ad; any other source moves to `evidence_refs`. |
| `trace.execution` warn: missing `call_id` | contracts/1 §5 listed `call_id` in `llm_call`; it was missing. | `call_id` = the final `attempt_id`. |
| `experiments.feasibility` 01: requested experiment missing | Synthesis omitted the test proposal the spec listed. | Deliverable coverage check, then repair, then a visible `claims.deliverables` failure if still missing. Nothing is fabricated. |
| `run.usage_lineage`: successful attempts without a trace (resumed case_04) | A resume overwrote the aborted trace. | Aborted traces are kept as `<case>.aborted-<n>.jsonl`. |

### Evaluator-side items (requested changes; not changed by me)
1. **`run.manifest` version pin.** It fails every case with "contract_version must be contracts/1, policy_version must be policy-2026.12.1". The run declares `contracts/1.1` and `policy-2026.12.2`, both additive and documented. Please accept 1.1 and 2026.12.2, or pin by compatibility.
2. **`run.usage_lineage` warn for `media` attempts.** Vision attempts are linked through `media_observation.payload.observation.model_attempt_ids` (contracts 1.1 B), not through an `llm_call` event. Please reconcile that link. After a resume, also scan `*.aborted-*.jsonl`.
3. **`claims.numeric_anchors` false positives (run-20261212T222116Z-264b13d6, case_26).**
   - "one more return would lift it to 16.67%" is cited to `secondary-report_474`. The claim receipt says `statistic = secondary_rate_if_numerator_plus_1_pct, value 16.67, sources [secondary-report_474]`, which is a counterfactual, not the report's rate.
   - "12% return limit" is `secondary_limit_pct` from the request, not a rate attributed to ad_117/scope_70.
   - Please resolve anchors through the claim receipts (contracts 1.1 D) instead of regex proximity. These claims are correct, so I have not reworded production prose to suit the regex.
4. **`decision.capacity_conversion` not_assessed (case_01).** This is now an explicit `capacity_receipts` entry (`unconverted`, $55 dollar cap applied, policy P-CAPACITY'). Keeping `not_assessed` is defensible, but because the check is mandatory it alone forces FAIL on a sample whose worked plan matches. Please decide whether the documented policy makes it assessable.
