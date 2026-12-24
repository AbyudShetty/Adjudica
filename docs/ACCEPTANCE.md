# Acceptance criteria

These criteria are fixed before live validation so a result cannot be reinterpreted afterwards.
Defined 2026-12-23. Changes need a dated entry at the bottom.

## Execution success is not correctness

| Term | Meaning | Evidence |
|---|---|---|
| **ok checkpoint** | The pipeline finished and no validation check failed. | `status: ok` in a case checkpoint. |
| **held / degraded** | The agent withheld funding or text because a check failed or an obligation stayed unresolved. | `status: degraded`. A hold is correct only if the evidence really is missing; that needs a written reason. |
| **verified-correct case** | Deterministic evaluator has no failed check, every warning is reviewed, and the semantic judge finds no failure on any mandatory domain. | Evaluator report + judge receipts. |
| **gold-correct case** | Sample cases only: allocations and unallocated balance equal `dataset/sample_output.csv`. Scored cases have no gold, so they can only be verified-correct. | `scripts/analyze_run.py --samples`. |

An `ok` checkpoint must never be reported as a correct prediction.

## Criteria

Each row names the evidence that decides it. "Det." = independent deterministic evaluator check; "Judge" = Codex semantic judge.

| # | Area | Criterion | Decided by |
|---|---|---|---|
| A1 | Mathematical correctness | The submitted allocation is feasible: budget, scope caps, ad limits, bookings, overlaps, capacity. | Det. `decision.feasibility` |
| A2 | Optimization | The allocation is optimal under the stated lexicographic objective (independent solver). Unassessable cases are listed, not counted as passes. | Det. `decision.optimality` |
| B1 | Objective and constraint fidelity | The compiled objective, ordering, caps and thresholds match the request and cited sources. | Det. `receipts.objective`, `semantics.binding_cues`; Judge |
| B2 | Constraint completeness | No unresolved material obligation remains unless the evidence is genuinely absent (reason recorded). | Det. `semantics.binding_cues`; case-by-case review of every hold |
| C1 | Deliverable completeness | Every deliverable the request asks for is present (recommendation, comparison, test design, explanation). | Det. `output.requested_explanation`, `experiments.feasibility`, `comparisons.structure`; Judge |
| D1 | Evidence grounding | Every cited ID is visible at `as_of`, owned by the case, and every quoted span is literal. | Det. `evidence.references`, `evidence.completeness` |
| D2 | Claim binding | Every number in prose has a receipt bound to the right record, entity and value, at the emitted position. | Det. `receipts.claims`, `output.rendered_claims` |
| E1 | Multimodal inspection | Visual claims cite a media observation of the right ad and delivered window made by an image-capable provider. | Det. `receipts.media`, `creative.grounding_receipts` |
| F1 | Temporal isolation | Nothing published after `as_of` reaches a model or an output. Authoritative reports are selected as the evidence rules say. | Det. `trace.proposed_spec_sources`, `receipts.report_selection`, `evidence.completeness` |
| G1 | Trace integrity | Every case has a complete, ordered trace whose hashes match the checkpoint. | Det. `trace.integrity`, `receipts.evidence_hash` |
| G2 | Reproducibility | A run records one code fingerprint, prompts, inputs and provider identity. A resume is refused on identity change unless explicitly allowed and recorded. | Det. `run.manifest`; test suite |
| H1 | Provider reliability | Transport failures are retried within bounds and never checkpointed as results. Usage is recorded per attempt. | Det. `run.usage`, `run.usage_lineage` |
| H2 | Inference efficiency | Measured and reported per case and per stage (see below). No fixed ceiling; any reduction must keep A to G passing. | `scripts/usage_summary.py` |

## Adjudicating semantic-judge findings

The Codex judge is strict and is itself a model, so every non-pass finding is classified before it counts.

| Class | Meaning | Gate |
|---|---|---|
| decision-affecting | The allocation, a constraint or an eligibility call is wrong. | Must be zero. |
| factual | A stated number, date, source, visual or counterfactual claim is false or unsupported. | Agent defects must be fixed. |
| completeness | A relevant detail is omitted, or wording is imprecise, without making a claim false. | Tracked and reported; fixed when the cause is general. |
| judge limitation | The judge lacked an image or frame, mis-read a hash, or is stricter than the request. | Documented with the reason; not counted against the agent. |

Every finding is resolved as: agent defect (fixed with a test), evaluator defect (fixed with a test), judge limitation, or genuine ambiguity.

## Gates

**Iteration gate (pilot).** For the cases run in an iteration:
1. Zero failed mandatory deterministic checks, after classifying each failure as agent defect, evaluator defect, provider limitation or genuine ambiguity. Agent defects must be fixed; evaluator defects fixed with a test; limitations and ambiguities documented.
2. Every held case has a written reason that the evidence is genuinely missing, or is counted as a defect.
3. No decision-affecting or unresolved factual judge finding (see adjudication below).
4. No regression on the sample set: allocation and balance agree with gold on every sample that agreed before (baseline 37/37).

**Release-candidate gate.** The same four conditions on a coherent run of the final code version over the validation set, plus: unit tests green in the torch environment, an independent Codex review of the handoff document with material findings addressed, and the efficiency plan below.

**Benchmark gate.** The 500-case run starts only after the release-candidate gate and explicit owner approval.

## Efficiency measurements (required in every report)

Model calls per case and per role (interpret, tool turns, media, synthesize, repair); input, output, cache and reasoning tokens where the provider reports them; latency per call and per case; throughput at the chosen concurrency; retry and repair rate; and a projected total for 500 cases and for their independent evaluation. Measured values and estimates are labelled separately.

## Change log

- 2026-12-23: initial version.
