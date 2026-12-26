# Campaign Budget Agent

Given a client's brief and campaign data, the agent decides which ads to fund, in which eligible scopes, and with how much of each request's budget. Its evidence is the campaign data visible at the request's `as_of` cutoff.

The split of responsibilities:
- The model interprets the request and investigates.
- Deterministic code computes every number, solves the allocation and verifies it.

Design records:
- `docs/problem_statement.md`: the task and data
- `docs/adr_001_revised_architecture.md`: decisions and policies (`policy-2026.12.1`)
- `docs/contracts.md`: external contracts for the independent evaluator
- `docs/history/`: the original proposal, its review and the evaluator hand-off notes

## Layout

```
campaign_agent/   the agent: evidence, interpretation, metrics, optimizer, synthesis, validation, providers, cli.py
evaluator/        independent evaluator (own checks from docs/contracts.md; optional LLM judge)
prompts/          model prompts (fingerprinted into every run manifest)
contracts/        generated JSON Schemas for the external contracts
dataset/          campaign data, briefs and media (read-only input)
scripts/          run analysis, run comparison, stratified pilot selection
tests/            agent tests; evaluator tests live in evaluator/tests/
docs/             problem statement, ADR, contracts, design history
```

## Status

Verified (run ledgers, evaluator reports and the test suite; details in `docs/VALIDATION_LOG.md`):
- The test suite passes (210 tests) on Python 3.10 and 3.12.
- On the 37 sample requests the agent's allocation and unallocated balance equal the worked answers in 37 of 37 cases (Claude `claude-sonnet-5-5`).
- On a 30-case validation set the agent finished every case, and allocations were identical across independent runs on 28 of 30. Deterministic evaluation with the judge excluded: 17 PASS, 11 PASS_WITH_WARNINGS and 2 not assessed in the best full run, with a decision-affecting error found and fixed afterwards.
- Measured cost per case: about 4 model calls and 5,500 output tokens.

Not yet verified: the full 500-request benchmark has not been run, the independent release review (Codex, 2026-12-26) found eight decision-affecting defects that have since been fixed but not yet re-validated live on one coherent revision, and the semantic judge has covered only part of the validation runs. The historical results above predate those fixes. See `docs/ROADMAP.md`.

## Setup

```bash
conda activate torch                 # or any Python 3.10+ env
pip install -r requirements.txt
claude --version                     # optional provider
copilot --version                    # optional provider
python -m campaign_agent smoke --provider copilot-cli    # checks structured output + image input + usage reporting
```

## Run

```bash
python -m campaign_agent run --requests sample                          # 37 sample requests, live model
python -m campaign_agent run --requests sample --provider copilot-cli   # GitHub Copilot CLI provider
python -m campaign_agent run --requests sample --provider none          # deterministic default-policy baseline (no model)
python -m campaign_agent run --requests sample --cases case_01,case_34  # subset
python -m campaign_agent run --requests scored --allow-scored           # full 500-request run -> output.csv at the repo root
python -m campaign_agent run --resume <run_id> ...                      # resume from per-case checkpoints
python -m pytest -q                                     # tests (RUN_LIVE=1 adds a live smoke test)
```

Each run writes `runs/<run_id>/` (`manifest.json`, `usage.jsonl`, `cases/*.json`, `output.csv`) and `traces/<run_id>/<case_id>.jsonl`. The formats are specified in `docs/contracts.md`.

## How a case is decided

1. **Evidence** (`agent/evidence.py`):
   - Records are joined only through the case's own scopes.
   - Anything published after `as_of` is removed before any model or tool sees it; only ID-level receipts are kept.
   - Peer deliveries named in the question are loaded as research only.
2. **Interpretation** (`agent/interpret.py`, `prompts/interpret.md`):
   - The model turns the request, the brief and the record text into a typed `DecisionSpec` (`agent/spec.py`). It covers caps, prohibitions, proof thresholds, portfolio/market rate limits, commercial terms, whole-block bookings, report authority, experiments, deliverables and obligations.
   - It can request tools along the way: `get_record`, `inspect_media` (frames from the delivered window of the original asset), deterministic calculators, and `what_if` (compile and solve a candidate spec).
   - Code then validates every citation as verbatim and checks selectors, units, dates, comparators and number-in-quote fidelity, plus request-phrase coverage.
   - Repair is bounded. Anything that is still invalid becomes an **unresolved obligation that blocks the decisions it affects** (fail-closed).
3. **Metrics** (`agent/metrics.py`):
   - Arithmetic is exact (`Fraction`). The latest visible snapshot is used unless an assessment cites authority.
   - Compatible deliveries are pooled; mismatched review windows are never pooled.
   - Pending, unavailable and confirmed-zero are kept distinct.
4. **Optimization** (`agent/spec.py` lowering, `agent/optimize.py`):
   - Every model is solved with HiGHS LP, or MILP when there are bookings or an LP vertex falls off the cent grid.
   - Objectives are lexicographic. The CPO default is utilization-first (spend, then outcomes); primary-first uses a Dinkelbach ratio stage. Count and net-value objectives use the stated criterion first.
   - The plan is then re-verified exactly in cents.
5. **Synthesis** (`agent/compose.py`, `prompts/synthesize.md`):
   - The model writes the creative recommendations, comparison findings, test designs and rationale from a facts sheet of computed and observed values.
   - Code fills all computed fields: allocations, metrics, and test `estimated_cost_usd`, `available_for_test_usd`, `fits_budget` and `fits_deadline`.
   - Code also rejects numbers in the prose that are not in the facts sheet (one repair, then deterministic text) and evidence IDs that are not visible.
6. **Validation** (`agent/validate.py`): schema, reconciliation, eligibility, caps, metric coverage, status consistency, evidence visibility and serialization (UTF-8, LF, compact JSON).

**Comparisons.**
- Completed A/B tests are reported per arm, with deterministic spend, outcomes, CPO and secondary counts.
- A specific element gets credit only when the recorded design isolates it.
- Proposed tests vary one thing, hold the rest fixed, and switch only if the primary improves while the secondary stays within the limit.
- Test cost is never deducted from rollout or from `unallocated_budget_usd`.

## Policies (see the ADR)

[PUB] = published requirement, [INF] = inferred policy.

- Inclusive cutoff [PUB cutoff / INF inclusivity].
- A1 effective spend limits [INF].
- A2 minimum evidence applies unless proof or an exemption is established [INF].
- A7 test cash vs allowance kept separate [mixed].
- O1 utilization-first for ordinary CPO rollout [sample-supported INF].
- NULL scope cap on an eligible scope means no scope-level cap [INF].
- Half-even rounding at 2 dp [sample convention].

## Nondeterminism and reproducibility

- Model outputs can vary between runs, even with identical inputs.
- Everything numeric is deterministic given the `DecisionSpec`. The spec and every model call are recorded in the trace.
- `--dev-cache` enables a local response cache under `<repo>/.cache/`. It is for development only and is never packaged. Traces are audit artifacts and are never read back as inference inputs.
