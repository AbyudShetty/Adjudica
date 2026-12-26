# Execution and inference plan for the 500-case benchmark

Written 2026-12-23. **Measured** values come from run ledgers (`scripts/usage_summary.py`). **Estimates** scale those means and are labelled.
Nothing here is a billing figure: Claude cost is the CLI's list-price equivalent, Codex reports tokens only.

## 1. Measured inference (30-case validation set, Claude `claude-sonnet-5-5`, 3 workers)

| Run | Cases | Calls per case | Repair calls per case | Input tokens per case* | Output tokens per case | Case wall time (mean / max) | Throughput |
|---|---:|---:|---:|---:|---:|---|---:|
| iteration 1 (run-20261223T123245Z-16f01fd3) | 30 | 4.0 | 0.77 | 51,680 | 5,724 | 45 s / 94 s | 235 cases/h |
| iteration 2, affected cases only (run-20261223T125234Z-1d806825) | 10 | 4.4 | 0.70 | 59,618 | 5,892 | 47 s / 72 s | 198 cases/h |
| iteration 3 (run-20261223T131651Z-db29546e) | 30 | 4.0 | 0.77 | 52,447 | 5,480 | — | — |
| iteration 4 (run-20261223T141758Z-bdf8a3e9) | 30 | 4.0 | 0.80 | 52,462 | 5,776 | — | — |
| sample set (run-20261223T132409Z-cf42405f) | 37 | 3.0 | — | — | — | 27 s / 102 s | 392 cases/h (35-case segment) |

\* includes cache reads; most input is cached prompt prefix. The ledgers of iterations 1, 3 and 4 hold only `ok` attempts; the sample run (`cf42405f`) holds 101 ok and 11 error attempts, so retries do occur and are not zero in every run.

Per role (iteration 3, 30 cases): interpret 42 calls (p50 11 s), media 25 (7 s), repair 23 (10 s), synthesize 30 (9 s).
Provider-reported cost: $3.41 for 30 cases (about $0.11 per case, list-price equivalent).

Earlier measurements for comparison (previous code): Codex pilot 3.0 calls and 77,603 input tokens per case; an older Claude pilot 4.5 calls and 1.65 repair calls per case.

## 2. Measured independent judge (Codex `gpt-6.2-sol`, iteration 1, 2 workers)

60 calls (2 per case); 1,111,989 input and 75,300 output tokens in total (about 37,000 input and 2,500 output per case); about 38 minutes for 30 cases. Codex reports no price.
Codex spends about 12,800 input tokens on a trivial image prompt, so its fixed overhead is large.

Observed quota limit: the Codex usage window ran out after about 81 judged cases (iterations 1, 3 and 21 cases of iteration 4, roughly 3 M input tokens) within one working day. The judge then fails with `rate_limit`; its state is resumable and unjudged cases are reported as unjudged. A 120-case judge sample is therefore about one to two Codex windows.

## 3. Estimates for 500 cases (not measured)

| Stage | Calls | Input tokens | Output tokens | Wall clock |
|---|---:|---:|---:|---|
| Production (Claude, 3 workers) | ~2,000 | ~26 M | ~2.7 M | ~2.1-2.5 h |
| Deterministic evaluation, all 500 | 0 | 0 | 0 | minutes |
| Judge on all 500 (Codex, 2 workers) | ~1,000 | ~18.5 M | ~1.25 M | ~10 h |
| Judge on a stratified 120-case sample (Codex, 3 workers) | ~240 | ~4.5 M | ~0.3 M | ~2 h |

The independent judge, not production, is the bottleneck and the larger quota risk.

## 4. Strategy

1. **Judge a sample, not everything.** Run the deterministic evaluator on all 500. Judge a stratified sample of about 120 cases (every stratum in `pilot/pilot_cases.json`) plus every case with a deterministic warning or failure. Report the sampling explicitly: a judged case is verified-correct only if its deterministic checks have no failure, every warning is reviewed and no mandatory judge domain fails (`docs/ACCEPTANCE.md`); the rest are deterministically checked only.
2. **Produce in quota windows.** `--limit N` runs at most N pending cases and stops. `--resume <run_id>` continues the same run; finished checkpoints are never redone. Suggested window: `--limit 150`, then evaluate that window with `--progress` before the next.
3. **Failure handling is built in.** Transport failures are retried within bounds and never checkpointed. A rate limit raises a global cooldown (up to 1 h total wait per call), then the run stops cleanly and can be resumed. A provider outage opens a circuit breaker so no new cases start.
4. **One identity per run.** A resume is refused if provider, model, code fingerprint, prompts or request file changed. `--allow-identity-change` records mixed provenance and should not be used for the benchmark. The manifest records Python and package versions.
5. **Order of work.** Production window -> deterministic evaluation of that window -> judge the window's sample -> next window. Fix systematic failures only by regenerating the affected cases; if the fix changes code, the run identity changes, so decide before starting.
6. **Do not assume one session covers it.** The production run alone is about 2-2.5 h of provider time and about 26 M input tokens (mostly cache reads). Whether a subscription window covers that is unknown and must be checked with a `--limit` window first.

## 5. Efficiency opportunities investigated

| Observation (iteration 1 traces) | Finding | Decision |
|---|---|---|
| Repair calls 0.77 per case: coverage gaps (8), rationale prose (7), deliverables (3), comparison finding (3) | Most repairs fix real defects the checks caught. | Keep. Prompt changes target the prose causes. Re-measure. |
| Media inspections: 25 total, 23 model-requested, 2 application-forced, 2 repeated for the same ad and delivery | Duplication is about 8%. | No change; small saving, extra complexity. |
| Interpret turns: 1.4 per case | Tool calls and repairs share the interpret budget. | Keep. |
| Text-only providers asked to inspect images (earlier route) | Wasted calls with no usable result. | Fixed: refused before the call. |
| Empty synthesis replies (case_409, earlier run) | Not diagnosable from the trace. | Fixed: the trace now records the reply shape. |

No inference was removed that could change a result. A reduction is accepted only if the acceptance criteria still pass.
