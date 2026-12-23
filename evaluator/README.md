# Independent campaign evaluator

The evaluator reads an existing run and reconstructs evidence and decisions from the release files. It does not import the production agent or run inference to make allocations. The interface is defined in the [external contracts](../docs/contracts.md) and [decision policy](../docs/adr_001_revised_architecture.md).

## Run it on Windows

The `torch` Conda environment already has the required packages on the development machine. For a fresh environment, install the solution dependencies and `evaluator/requirements.txt`.

```powershell
conda activate torch
python -m evaluator.main --run-dir runs/run-20261212T162827Z-f5cce327
python -m pytest -q evaluator/tests
```

Without a model judge every case is FAIL by design (the semantic check is mandatory). The report and console also print the deterministic verdict, which excludes the judge, and each case in `evaluation.json` carries `deterministic_verdict`.

Use `--trace-dir` when the traces are outside the adjacent `traces/<run_id>/` tree. `--dataset`, `--schemas`, and `--prompts` locate the release and contract files. `--output` overrides the run's CSV, which is useful for validating a staged copy. `--report-dir` defaults to `<run-dir>/evaluation`. Reports are `evaluation.md`, `usage_report.md`, and a structured `evaluation.json`. Model-enabled reviews also write `judge_usage.jsonl`, `judge_diagnostics.jsonl`, and `judge_audit.jsonl`. Stage the two required reports under `evaluation/` inside the solution archive. Keep `judge-state/` outside the archive. It is local resumable execution state. The evaluator reads all expected case IDs for a scored manifest and flags an incomplete submission. Sample manifests may intentionally select a subset.

Exit code 0 means there are no failed verdicts or failed run-level checks. Code 1 means a report was written with failures. Code 2 identifies setup or manifest errors that prevent evaluation. `PASS_WITH_WARNINGS` allows non-material warnings. Failed hard requirements, unsupported material claims, and unassessed mandatory checks produce `FAIL`. In the default deterministic mode, open-ended semantics remain unassessed. Read individual checks to distinguish verified defects from gaps in evaluation capability.

## Model judge

The judge independently inventories obligations before it sees the agent's specification or answer. Both passes use original visible evidence. The second receives the submission and six rubrics for constraint fidelity, report authority, numeric attribution, creative claims, comparison validity, and test and response requirements. Worked sample answers are loaded only for the final optional allocation regression after semantic calls finish. Use `--no-sample-reference` to skip even that comparison.

Set the model explicitly. The Claude Code transport discovers the native Windows binary in common CLI installations. Supply `--claude-executable` if that lookup fails. It uses a temporary project, disables hooks, tools and MCP, and retains the user's configured `ANTHROPIC_BASE_URL` if the endpoint is absent from the process environment. Only that endpoint setting is read. It is neither sent as prompt content nor emitted in diagnostics. If your route needs additional normal CLI settings, select `--claude-settings-source user` explicitly. Existing authentication is used as configured.

```powershell
python -m evaluator.main --run-dir runs/run-20261212T162827Z-f5cce327 --judge claude --judge-model claude-opus-5-5 --judge-case case_637
```

`--judge openai --judge-model MODEL` uses the first-party OpenAI Responses API with `OPENAI_API_KEY` and a model supporting strict JSON output and image input. The transport is exercised through HTTP fixtures. No credentials for a live OpenAI test were available on this machine. Prefer a verified different provider or model family where available. The tested local fallback is Opus reviewing Sonnet.

An external judge can be selected with `--judge-command`, a JSON argv array. Pass absolute paths for local adapter scripts because the executable runs in a temporary working directory. The protocol is one JSON object on stdin per phase and one JSON object on stdout. The input includes `phase` (`inventory` or `assess`), `model`, `instruction`, `schema`, `body`, and `attachments`. A successful adapter returns `{"result": <schema-conforming object>, "usage": {...}}`. For a provider error it can return `{"error":{"category":"rate_limit","status":429,"retry_after":5},"usage":{}}`. Categories distinguish connection, timeout, service, rate limit, authentication, quota and configuration. Usage accepts the fields in [UsageRecord](../contracts/schemas/UsageRecord.schema.json). Leave unmeasured values null or absent. The adapter should deliver images with their metadata to a vision-capable model when applicable. Commands run only when configured explicitly.

## Resume and full-run execution

- Run with a dedicated report directory and omit `--judge-case` to review every case. Repeating that command resumes matching inventory and assessment phases. Each successful phase is written atomically against a fingerprint of the input, instructions, schema, provider/model, scope and actual attached image hashes. A changed phase is reevaluated. `--judge-refresh` runs a fresh review for the selected cases. Use one process per report directory and `--judge-workers` for parallel case execution.
- Each adapter attempt has its own ID. Failures retain structured diagnostics and any counters that were received. An incomplete receipt after interruption carries unknown usage. The reports distinguish current activity from historical receipts for the same payloads. Recovery uses existing results without re-billing that work. Keep a separate report directory for each runtime benchmark.
- `--judge-timeout` caps a transport attempt and `--judge-attempts` caps transient retries per phase. Retries use backoff and honor provider retry intervals when available. A rate limit pauses admission across workers. Authentication and quota failures stop further dispatch for that invocation. After the route recovers, repeat the command to resume. An unavailable judge, invalid semantic response or unassessed mandatory domain still fails its case.
- Start a full run with two workers on the verified Claude route. Increase concurrency only after checking sustained limits and observed retries. The six-case pilot and focused budget recheck ran at 2.33 and 2.12 fresh cases/minute, suggesting roughly 3 hours 35 minutes to 4 hours for 500 cases and two calls per case before retries. The four- and six-case batches imply roughly 15.5–15.8M reported token components and USD 124–134 in CLI list-price estimates at similar mix. Media complexity and account limits can change elapsed time and usage. The evaluator keeps the same six semantic domains for every case and leaves evidence gaps visible.
- For an offline diagnostic use `--judge-case` only on pilot runs. Unselected cases are still present in the report as unassessed failures. Run all cases and resolve any material `not_assessed` before declaring the scored evaluation complete.

Independent media extraction attaches carousel stills and original video frames parented to delivered segment and window IDs where available. Frames are sparse observations, with actual decode timestamps. Audio, unrecorded placement windows, or absence across an entire video require more evidence. A judge must return `not_assessed` where it cannot establish a mandatory visual fact from its observations.

### Windows timeout diagnosis

On Claude Code 2.1.325, both native executables reported an authenticated Claude account. Tiny structured requests succeeded on Sonnet and Opus with user routing active. Isolating settings made the same schema and prompt hang with no output, including with an explicit temporary project. The required routing endpoint was supplied by the Claude user settings and absent from the parent environment. Silently omitting it during isolation was the reproducible difference. Supplying just that endpoint to the child made both project-only and empty-settings probes succeed in about 8.5 seconds. No authentication settings were changed. This isolates the routing dependency. The unsuccessful probes did not expose whether the alternate route was failing to connect or retrying internally.

File-backed subprocess I/O preserves partial JSONL on timeout. The adapter retains a schema-valid terminal result that arrived before termination and logs the timeout separately. Usage and diagnostics do not include raw provider output, endpoint values, or credentials. The first working sample pilot uncovered a separate post-response issue. The model used aliases such as `request`, `brief` and unambiguous arm IDs instead of canonical source IDs. Those aliases now resolve against the same visible packet, while unknown or ambiguous sources still fail validation.

Semantic conclusions can vary between fresh evaluations. A subsequent pilot incorrectly debited historical spend from a request's already-remaining budget. Both phases now receive the published budget semantics explicitly, including the requirement for an express cumulative-cap rule before historical costs can affect new rollout clearance. Keep deterministic budget and pricing checks alongside the model's verdict.

## What the checks establish

| Area | Independent check and boundary |
|---|---|
| Retrieval and time | Rebuild case scopes, named peer records, catalog and applicable delivery/report sets from read-only SQLite. Compare visible IDs and the campaign brief with the trace manifest. Check the output and specification's references and literal quotes. Check cross-case and post-cutoff references in tool results and proposed specs. Exclusion receipts are allowed to name unavailable records. |
| Metrics and applicability | Recompute exact amounts, primary and secondary values, unrounded gates and display rounding for each required pair. Choose visible report versions by series, flag incompatible review windows, and handle pending, zero, unavailable and partial results separately. Fixed authority phrases and status cues are deterministic. Ambiguous measurement definitions, deduplication and pooling require independent semantic review. |
| Decisions and optimality | Check client eligibility, current limits, capacities, cent amounts and budget. Recognize selected binding clauses directly from raw evidence, including minimum counts, dated shared caps, fixed bookings and local versus portfolio rate scopes. Rebuild integer-cent purchase and whole-option constraints and solve independent objective stages with HiGHS. Compare exact objectives and reject only a suboptimal plan for which the verifier found an exact feasible improving witness. Complex results depend on admitted coefficients and policies. A solver match does not validate unverified specification semantics. |
| Claims, tests and deliverables | Verify explicit numeric anchors against the associated placement, arm or cited report. Check timestamps and source ownership, arm membership and common assignment defects, quoted costs and fees, cash and recognizable scheduled delivery/review cases. The model judge assesses remaining prose, attribution, creative facts, controls, causal limits and response completeness. |
| Artifacts and measurement | Check external schemas, trace ordering, case/result binding, input fingerprints and CSV integrity. Keep sample allocation agreement separate from the overall verdict. Usage reports show recorded live attempts, cache hits, provider token fields, missing counters and known estimated cost separately from actual billing. |

The evaluator enforces current policy for ordinary divisible CPO rollout and primary-first count or net objectives. Its language recognizers are deliberately narrow. They can catch omissions and wrong bindings in these forms but cannot establish full coverage. A judge disagreement or absent judge stays visible in the verdict. A capacity count with no defined conversion cannot certify a unit projection. Where a signed note independently gives unconditional dollar clearance for the exact placement and variant, the evaluator can verify feasibility and optimality in dollars. A conditional or unexplained capacity that could bind the decision remains a material limitation. In sample case 01, `ad-limit_01` expressly clears $55 of additional Boston spend. The separate count of 12 supplies no conversion. The dollar allocation passes and the unit conversion is marked unassessed as a non-mandatory check.

## Contract gaps for the production workstream

### Milestone 2 integration

The evaluator reads both the legacy contract/policy pair and contracts/1.1 with policy-2026.12.2. For 1.1 it verifies the checkpoint and canonical evidence hashes, independently rebuilds the visible report series, reconciles immutable inference attempts including aborted traces, checks structured receipt claims against raw evidence, and verifies selected booking vectors and their spend, outcome and rate coefficients. Unknown numeric statistics and genuinely semantic provenance remain judge work. A recorded contact-sheet hash establishes a declared digest. Verifying its bytes or binding it to the actual model input additionally requires a retained attachment or a per-attempt attachment-hash list. Independent inspection samples the original media and can challenge the recorded interpretation.

For an existing scored pilot use `--pilot` with its run directory. This explicitly evaluates the manifest subset and labels it as pilot output. Full scored coverage remains required by default. Judge the pilot with the opposite family from its producer when that transport is available.

`--judge codex --judge-model gpt-6.2-sol --judge-workers 2` uses the standalone Codex CLI in a temporary directory with a read-only sandbox, no approval prompts, an output schema, and a JSONL stream. Reviews that invoke tools are rejected. For this workstation, ChatGPT authentication was accessible outside the workspace sandbox only. Check `codex login status` in the environment where evaluation will actually run. The verified Codex CLI returned token counters, and a billing or list-price amount was unavailable. Repeating a run with the same input, model and report directory reuses matching phases. Use Claude on a Codex-produced pilot when it offers independent model-family review.

The following revisions are still useful for stronger verification:

- Bind vision attempts to input attachment hashes and provider request identifiers. Document nullable delivery IDs for catalog-only observations and the distinction between frame indexes and globally scoped frame IDs. Retain decoded frame times and any measured bounds used for first/last appearance claims.
- Specify canonical display strings and coverage for claim receipts in all text-bearing fields, including comparison `arms`, `varied` and `held_fixed`. Preserve explicitly whether a capacity receipt belongs to the compiled decision or was relied on in the final plan. Add artifact fixtures for mixed bookings, exact cohort coefficients, and differing per-component caps.
- Stabilize abandoned-attempt receipts and tie them to the original run before submission. The older 37-case 1.1 run has two successful case 04 ledger attempts whose traces were overwritten. Newer sample runs reconcile by ID.

### Earlier contract requests

- **High.** Add one immutable attempt ID to both usage and model-call trace events, including failed, repaired and resumed attempts. Include provider, resolved model, input/schema hashes and cache origin. Existing traces lack many of these fields, and resumed attempts reuse call IDs. The evaluator reconciles successful calls by case where those stable IDs are unavailable.
- **High.** Emit structured observation receipts containing asset hash, ad and delivery IDs, window start/end, actual observation timestamps, extraction status and cited frame or transcript identifiers. The tool-result summary does not establish which content was evaluated. The evaluator extracts its own media where possible.
- **High.** Add selected and rejected report IDs, cohort/deduplication policy, selection reasons, and evidence-view canonicalization details. Current evidence fingerprints can be cross-checked between artifacts, and visible IDs can be independently recovered. The contract does not specify the complete hashed view or authentication of the material actually sent to the model.
- **High.** Give an indivisible option a vector of placements, with per-component spend and reviewed-cohort coefficients and an explicit overlap key. Record selected option IDs in plan and trace receipts. Version 1 models an option as one pair. A bundle linked to multiple scopes cannot be certified from its aggregated allocation rows.
- **Medium.** Provide typed claim receipts for material narrative numbers, comparator thresholds, settled-arm metrics and tests. Include source IDs and entity, scope, statistic, observed or projected basis and units. Keep the free-text explanation for the client. Codify the mapping from the hashed checkpoint row to the serialized CSV, including rationale newline flattening. Record media input hashes in the run manifest.
- **Medium.** Specify whether a positive capacity amount is descriptive, already accounted for by explicit dollar clearance, or a separate binding constraint. For a separate constraint include unit, scope, effective period, and signed conversion or coefficient when available. Preserve canonical source IDs for each test arm, media observation and scoped report so model citations can be checked without ambiguous aliases.

These are proposed external contract changes. The evaluator accepts the current contract and reports limitations instead of changing the production modules.
