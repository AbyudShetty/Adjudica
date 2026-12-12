# Independent campaign evaluator

The evaluator reads an existing run and reconstructs evidence and decisions from the release files. It does not import the production agent or run inference to make allocations. The interface is defined in the [external contracts](../docs/contracts.md) and [decision policy](../docs/adr_001_revised_architecture.md).

## Run it on Windows

The `torch` Conda environment already has the required packages on the development machine. For a fresh environment, install the solution dependencies and `code/evaluation/requirements.txt`.

```powershell
conda activate torch
python code/evaluation/main.py --run-dir code/runs/run-20261212T162827Z-f5cce327
python -m pytest -q code/evaluation/tests
```

Use `--trace-dir` when the traces are outside the adjacent `traces/<run_id>/` tree. `--dataset`, `--schemas`, and `--prompts` locate the release and contract files. `--output` overrides the run's CSV, which is useful for validating a staged copy. `--report-dir` defaults to `<run-dir>/evaluation`. Reports are `evaluation.md`, `usage_report.md`, and a structured `evaluation.json`. Model-enabled reviews also record `judge_usage.jsonl` and `judge_audit.jsonl`. Stage the two required reports under `evaluation/` inside the solution archive. The evaluator reads all expected case IDs for a scored manifest and flags an incomplete submission. Sample manifests may intentionally select a subset.

Exit code 0 means there are no failed verdicts or failed run-level checks. Code 1 means a report was written with failures. Code 2 identifies setup or manifest errors that prevent evaluation. `PASS_WITH_WARNINGS` allows non-material warnings. Failed hard requirements, unsupported material claims, and unassessed mandatory checks produce `FAIL`. In the default deterministic mode, open-ended semantics remain unassessed. Read individual checks to distinguish verified defects from gaps in evaluation capability.

## Model judge

The judge independently inventories obligations before it sees the agent's specification or answer. Both passes use original visible evidence. The second receives the submission and six rubrics for constraint fidelity, report authority, numeric attribution, creative claims, comparison validity, and test and response requirements. Worked sample answers are loaded only for the final optional allocation regression after semantic calls finish. Use `--no-sample-reference` to skip even that comparison.

For a signed-in local Claude CLI, provide the native executable path if the launcher on PATH is a PowerShell or batch script. Set the model explicitly. Use a different provider or model from the producer when possible.

```powershell
python code/evaluation/main.py --run-dir code/runs/run-20261212T162827Z-f5cce327 --judge claude --judge-model claude-opus-5-5 --claude-executable 'C:\path\to\claude.exe' --judge-case case_637
```

`--judge-case` can be repeated for a pilot. Omit it to request semantic review for every case. The Claude adapter invokes separate, tool-disabled, non-interactive requests in a temporary working directory using the locally configured Claude login. `--judge-timeout` applies per call. A failed or timed-out judge leaves that case unassessed.

An external judge can be selected with `--judge-command`, a JSON argv array. Pass absolute paths for local adapter scripts because the executable runs in a temporary working directory. The protocol is one JSON object on stdin per phase and one JSON object on stdout. The input includes `phase` (`inventory` or `assess`), `model`, `instruction`, `schema`, `body`, and `attachments`. The adapter returns `{"result": <schema-conforming object>, "usage": {...}}`. Usage accepts the fields in [UsageRecord](../contracts/schemas/UsageRecord.schema.json). Omit unmeasured values or return null. The adapter should deliver the images with their metadata to a vision-capable model when applicable. Commands run only when configured explicitly.

Independent media extraction attaches carousel stills and original video frames parented to delivered segment and window IDs where available. Frames are sparse observations, with actual decode timestamps. Audio, unrecorded placement windows, or absence across an entire video require more evidence. A judge must return `not_assessed` where it cannot establish a mandatory visual fact from its observations.

## What the checks establish

| Area | Independent check and boundary |
|---|---|
| Retrieval and time | Rebuild case scopes, named peer records, catalog and applicable delivery/report sets from read-only SQLite. Compare visible IDs and the campaign brief with the trace manifest. Check the output and specification's references and literal quotes. Check cross-case and post-cutoff references in tool results and proposed specs. Exclusion receipts are allowed to name unavailable records. |
| Metrics and applicability | Recompute exact amounts, primary and secondary values, unrounded gates and display rounding for each required pair. Choose visible report versions by series, flag incompatible review windows, and handle pending, zero, unavailable and partial results separately. Fixed authority phrases and status cues are deterministic. Ambiguous measurement definitions, deduplication and pooling require independent semantic review. |
| Decisions and optimality | Check client eligibility, current limits, capacities, cent amounts and budget. Recognize selected binding clauses directly from raw evidence, including minimum counts, dated shared caps, fixed bookings and local versus portfolio rate scopes. Rebuild integer-cent purchase and whole-option constraints and solve independent objective stages with HiGHS. Compare exact objectives and reject only a suboptimal plan for which the verifier found an exact feasible improving witness. Complex results depend on admitted coefficients and policies. A solver match does not validate unverified specification semantics. |
| Claims, tests and deliverables | Verify explicit numeric anchors against the associated placement, arm or cited report. Check timestamps and source ownership, arm membership and common assignment defects, quoted costs and fees, cash and recognizable scheduled delivery/review cases. The model judge assesses remaining prose, attribution, creative facts, controls, causal limits and response completeness. |
| Artifacts and measurement | Check external schemas, trace ordering, case/result binding, input fingerprints and CSV integrity. Keep sample allocation agreement separate from the overall verdict. Usage reports show recorded live attempts, cache hits, provider token fields, missing counters and known estimated cost separately from actual billing. |

The evaluator enforces current policy for ordinary divisible CPO rollout and primary-first count or net objectives. Its language recognizers are deliberately narrow. They can catch omissions and wrong bindings in these forms but cannot establish full coverage. A judge disagreement or absent judge stays visible in the verdict. The numeric checks apply to the observed historical plan and the signed forecasts that can be represented. A positive inventory count with no signed conversion or an approval requiring verified continuous footage can prevent an independent optimality certificate. Exact checks on both plans also do not establish future performance.

## Contract gaps for the production workstream

- **High.** Add one immutable attempt ID to both usage and model-call trace events, including failed, repaired and resumed attempts. Include provider, resolved model, input/schema hashes and cache origin. Existing traces lack many of these fields, and resumed attempts reuse call IDs. The evaluator reconciles successful calls by case where those stable IDs are unavailable.
- **High.** Emit structured observation receipts containing asset hash, ad and delivery IDs, window start/end, actual observation timestamps, extraction status and cited frame or transcript identifiers. The tool-result summary does not establish which content was evaluated. The evaluator extracts its own media where possible.
- **High.** Add selected and rejected report IDs, cohort/deduplication policy, selection reasons, and evidence-view canonicalization details. Current evidence fingerprints can be cross-checked between artifacts, and visible IDs can be independently recovered. The contract does not specify the complete hashed view or authentication of the material actually sent to the model.
- **High.** Give an indivisible option a vector of placements, with per-component spend and reviewed-cohort coefficients and an explicit overlap key. Record selected option IDs in plan and trace receipts. Version 1 models an option as one pair. A bundle linked to multiple scopes cannot be certified from its aggregated allocation rows.
- **Medium.** Provide typed claim receipts for material narrative numbers, comparator thresholds, settled-arm metrics and tests. Include source IDs and entity, scope, statistic, observed or projected basis and units. Keep the free-text explanation for the client. Codify the mapping from the hashed checkpoint row to the serialized CSV, including rationale newline flattening. Record media input hashes in the run manifest.

These are proposed external contract changes. The evaluator accepts the current contract and reports limitations instead of changing the production modules.
