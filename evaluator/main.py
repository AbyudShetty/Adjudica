"""Evaluate an existing run using only the documented artifacts and original inputs."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from pathlib import Path
import sys
import time

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evaluator.artifacts import case_artifacts, load_jsonl, load_output, load_requests, manifest_checks
from evaluator.common import Check, Schemas, allocations, check, deterministic_verdict, equal, number, read_json, strict_json, verdict
from evaluator.decisions import audit_capacity, audit_metrics, audit_plan, build_problem, measurements
from evaluator.evidence import Dataset, verify_retrieval, verify_sources, source_refs
from evaluator.judge import Judge, media_attachments
from evaluator.judge_state import JudgeState
from evaluator.providers import ClaudeProvider, CodexProvider, ExternalProvider, OpenAIProvider, claude_command, codex_command
from evaluator.reports import write_reports
from evaluator.receipts import (
    attempt_links, booking_receipts, claim_checks, evidence_digest, media_receipts, reconcile_attempts, report_selection,
    unresolved_output,
)
from evaluator.semantics import (
    audit_anchored_claims, audit_comparisons, audit_creative, audit_experiments,
    audit_required_explanation, audit_spec, discover, stated_shared_cap,
)

CODE = Path(__file__).resolve().parents[1]


def verdict_record(request, steps, checks):
    return {"case_id": request["case_id"], "verdict": verdict(checks), "steps": steps,
            "checks": checks, "sample_allocation_agreement": None}


def plan_receipt(events, row):
    errors = []
    if events and row is not None:
        event = events[-1]
        try:
            expected = allocations(row)
            actual = Counter()
            for entry in event["allocations"]:
                actual[entry["ad_id"], entry["scope_id"]] += number(entry["amount"])
            if dict(actual) != expected or not equal(event.get("unallocated"), number(row["unallocated_budget_usd"])):
                errors.append("trace plan does not reconcile to the CSV row")
            if any(not x.get("ok") for x in event.get("checks", [])):
                errors.append("trace contains a failed plan verification")
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            errors.append("malformed plan verification receipt")
    return check("trace.plan_consistency", errors, "Trace plan and output amounts agree.")


def assess_case(evidence, row, spec, result, events, *, revision=False, root=None):
    checks = [verify_retrieval(evidence, events)]
    if row is None or spec is None:
        checks.append(Check("case.assessment", "not_assessed",
                            "No usable output or decision specification was available."))
        return checks
    checks.append(verify_sources(evidence, row, spec, events))
    leaks = [
        ref["source_id"] for event in events["spec_proposed"] for ref in source_refs(event.get("spec", {}))
        if ref["source_type"] == "record" and ref["source_id"] not in evidence.records
    ]
    checks.append(check("trace.proposed_spec_sources", [f"invisible record in model-proposed spec: {x}" for x in set(leaks)],
                        "No invisible record citations in recorded proposals.", severity="critical"))
    checks.append(plan_receipt(events["plan_verified"], row))
    requirements = discover(evidence)
    spec_check = audit_spec(evidence, spec, requirements)
    legacy_label = (not revision and spec_check.message == "count/net objective must be optimized before utilization"
                    and evidence.request["objective"] in {"max_confirmed_outcomes", "net_value"})
    if legacy_label:
        opt = next(iter(events["optimization"]), {})
        stages = opt.get("stages", [])
        primary = "outcomes" if evidence.request["objective"] == "max_confirmed_outcomes" else "net"
        if stages and stages[0].get("stage") == primary:
            spec_check = Check("semantics.binding_cues", "warn",
                               "Legacy spec labels utilization-first, but the trace begins with the required primary objective. "
                               "The independent allocation check still evaluates primary-first.",
                               severity="medium", mandatory=False)
    checks.append(spec_check)
    histories = measurements(evidence, evidence.placements, spec)
    checks.append(audit_metrics(evidence, row, histories))
    if revision:
        checks.extend(claim_checks(evidence, row, spec, result, events, histories))
        checks.append(unresolved_output(row))
        checks.append(media_receipts(root, evidence, row, spec, result, events))
        checks.append(report_selection(evidence, events["metrics_computed"][0] if events["metrics_computed"] else {}))
        opt = events["optimization"][0] if events["optimization"] else {}
        plan = result.get("plan") or {}
        ordering = spec.get("objective", {}).get("ordering")
        expected = "primary_first" if evidence.request["objective"] != "cost_per_outcome" else ordering
        errors = []
        if expected not in {"primary_first", "utilization_first"} or any(
            o != expected for o in (ordering, plan.get("ordering"), opt.get("ordering"))
        ) or opt.get("objective") != evidence.request["objective"]:
            errors.append("effective objective or ordering disagrees across request, specification, solver and plan")
        if opt.get("status") == "optimal" and opt.get("stages") and expected == "primary_first":
            if opt["stages"][0].get("stage") == "spend":
                errors.append("primary-first optimization began with spend")
        checks.append(check("receipts.objective", errors, "Effective objective and ordering agree."))
    else:
        checks.append(audit_anchored_claims(evidence, row, histories))
    try:
        problem = build_problem(evidence, histories, spec, requirements, stated_shared_cap(evidence))
        checks.extend(audit_plan(evidence, row, problem, result.get("plan") or {}))
        checks.extend(audit_capacity(problem))
        if revision:
            checks.append(booking_receipts(evidence, spec, result, events, problem))
    except (KeyError, ValueError, TypeError, ZeroDivisionError) as exc:
        checks.append(Check("decision.model", "fail", f"Invalid allocation or decision constraint: {exc}", severity="critical"))
    checks.extend((audit_comparisons(evidence, row, spec), audit_creative(evidence, row, requirements),
                   audit_experiments(evidence, row, spec, requirements), audit_required_explanation(evidence, row)))
    if not row["rationale"].strip():
        checks.append(Check("output.rationale", "fail", "Required decision rationale is blank."))
    return checks


def assess_semantics(dataset_root, evidence, spec, row, judge, receipts=None):
    images, media_gaps = [], []
    checks = []
    requirements = discover(evidence)
    media_requested = requirements.media or any(
        evidence.catalog.get(rec.get("ad_variant_id"), {}).get("media_path")
        for rec in row["creative_recommendations_json"]
    )
    if media_requested:
        try:
            images, media_gaps = media_attachments(dataset_root, evidence)
        except (OSError, ImportError, ValueError) as exc:
            media_gaps = [f"independent media extraction failed: {exc}"]
        if requirements.media and not images:
            checks.append(Check("creative.actual_media", "not_assessed", "Required inspection has no decoded evidence. "
                                + " | ".join(media_gaps)))
    checks.extend(judge.assess(evidence, spec, row, images, media_gaps, receipts=receipts))
    return checks


UNASSESSED_JUDGE = Check("judge.semantic", "not_assessed",
                         "No independent semantic result for this case. Open-ended mandatory checks remain unassessed.")


def sample_agreement(dataset_dir, cases, rows):
    path = dataset_dir / "sample_output.csv"
    if not path.is_file():
        return
    # This optional regression is intentionally last, after every semantic judge call.
    references = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for entry in csv.DictReader(stream):
            entry["allocations_json"] = strict_json(entry["allocations_json"])
            references[entry["case_id"]] = (allocations(entry), number(entry["unallocated_budget_usd"]))
    for result in cases:
        cid = result["case_id"]
        row = rows.get(cid)
        if row and cid in references:
            try:
                result["sample_allocation_agreement"] = references[cid] == (
                    allocations(row), number(row["unallocated_budget_usd"])
                )
            except ValueError:
                result["sample_allocation_agreement"] = False


def production_usage(path, schemas, manifest, traces, links=None):
    missing = not path.is_file()
    records, errors = load_jsonl(path, "UsageRecord", schemas)
    for shard in sorted(path.parent.glob("usage.*.jsonl")):
        extra, issues = load_jsonl(shard, "UsageRecord", schemas)
        records.extend(extra)
        errors.extend(f"{shard.name}: {issue}" for issue in issues)
    if missing and manifest.get("model_config", {}).get("provider") == "none" and not traces:
        return [], False, [], []
    expected_ids = set(manifest["case_ids"])
    calls = Counter()
    successes = Counter()
    covered = Counter()
    valid = []
    for record in records:
        if (record["run_id"] != manifest["run_id"] or record.get("schema") != "usage/1"
                or record["case_id"] not in expected_ids or record["role"] == "judge"):
            errors.append(f"usage entry belongs to a different run, case or phase: {record['call_id']}")
            continue
        if any(value is not None and value < 0 for k, value in record.items()
               if k.endswith(("_tokens", "_ms")) or k in {"cost_usd_reported", "retries"}):
            errors.append(f"negative measurement in {record['call_id']}")
            continue
        if record.get("reasoning_tokens") is not None and record.get("output_tokens") is not None and (
            record["reasoning_tokens"] > record["output_tokens"]
        ):
            errors.append(f"reasoning tokens exceed output tokens in {record['call_id']}")
            continue
        calls[record["call_id"]] += 1
        if record["status"] == "ok":
            successes[record["call_id"]] += 1
            covered[record["case_id"]] += 1
        valid.append(record)
    warnings = []
    reused = [call_id for call_id, count in calls.items() if count > 1]
    if reused:
        warnings.append(f"call IDs reused across attempts: {', '.join(sorted(reused))}")
    if any(count > 1 for count in successes.values()):
        errors.append("multiple successful ledger records reuse a call ID")
    if links is None:
        for key, count in (traces - covered).items():
            errors.append(f"usage missing for {count} successful trace call(s) at {key}")
        for key, count in (covered - traces).items():
            warnings.append(f"{count} successful ledger attempt(s) without a surviving successful trace event at {key}")
    if not valid and not missing and manifest.get("model_config", {}).get("provider") != "none":
        errors.append("empty usage ledger for a configured inference provider")
    if links is not None:
        lineage_errors, lineage_warnings = reconcile_attempts(valid, links)
        errors.extend(lineage_errors)
        warnings.extend(lineage_warnings)
    return valid, missing, errors, warnings


def evaluate(args):
    run_dir = args.run_dir.resolve()
    manifest = read_json(run_dir / "manifest.json")
    schemas = Schemas(args.schemas)
    manifest_errors = schemas.errors("RunManifest", manifest)
    if manifest_errors:
        raise ValueError("Unreadable run manifest: " + "; ".join(manifest_errors))
    requests = load_requests(args.dataset, manifest["requests_file"], schemas)
    revision = manifest.get("contract_version") == "contracts/1.1"
    scope_coverage = (list(requests) if manifest["requests_file"] == "marketing_requests.csv" and not (args.pilot or args.progress) else
                      list(dict.fromkeys(k for k in manifest["case_ids"] if k in requests)))
    manifest_check, prompt_issues = manifest_checks(run_dir, manifest, args.dataset, requests, args.prompts, schemas,
                                                   pilot=args.pilot or args.progress)
    trace_dir = args.trace_dir or run_dir.parent.parent / "traces" / run_dir.name
    report_dir = (args.report_dir or run_dir / "evaluation").resolve()
    if report_dir == run_dir or report_dir == trace_dir.resolve() or report_dir.is_relative_to(args.dataset.resolve()):
        raise ValueError("report directory would overwrite source artifacts")
    row_error = []
    if args.progress:
        rows, seen, row_errors = {}, set(), {}
        for cid in scope_coverage:
            path = run_dir / "cases" / f"{cid}.json"
            if path.is_file():
                seen.add(cid)
                try:
                    row = read_json(path)["output_row"]
                    problems = schemas.errors("OutputRow", {k.removesuffix("_json"): v for k, v in row.items()})
                    if problems:
                        row_errors[cid] = problems
                    else:
                        rows[cid] = row
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    row_errors[cid] = [f"checkpoint output unreadable: {exc}"]
        scope_coverage = [cid for cid in scope_coverage if cid in seen]
    else:
        try:
            rows, seen, row_errors, row_error = load_output(args.output or run_dir / "output.csv", schemas)
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            rows, seen, row_errors = {}, set(), {}
            row_error.append(f"CSV could not be decoded: {exc}")
    extra, absent = seen - set(scope_coverage), set(scope_coverage) - seen
    if extra or absent:
        row_error.append(f"CSV case coverage mismatch: missing {sorted(absent)}, unexpected {sorted(extra)}")
    coverage = (Check("run.csv", "not_assessed", "Progress mode reads checkpoints. CSV delivery is pending.",
                      severity="medium", mandatory=False) if args.progress else
                check("run.csv", row_error, "CSV header, encoding and case coverage checked.", severity="critical"))
    run_checks = [manifest_check, coverage]
    if args.progress:
        run_checks.append(Check("run.progress", "warn",
                                f"Checkpoint snapshot: {len(scope_coverage)}/{len(manifest['case_ids'])} cases. CSV delivery and full usage are not assessed.",
                                severity="medium", mandatory=False))
    if args.pilot:
        run_checks.append(Check("run.pilot", "warn", "Pilot scope only; this report does not establish full scored coverage.",
                                severity="medium", mandatory=False))
    run_checks.extend(Check("run.prompt_history", "warn", issue, severity="medium", mandatory=False)
                      for issue in prompt_issues)
    judge = None
    if args.judge_command or args.judge:
        if not args.judge_model:
            raise ValueError("--judge-model is required when enabling a judge")
        if args.judge_command:
            provider = ExternalProvider(strict_command(args.judge_command))
        elif args.judge == "claude":
            provider = ClaudeProvider(claude_command(args.claude_executable), effort=args.judge_effort,
                                      settings_source=args.claude_settings_source)
        elif args.judge == "codex":
            provider = CodexProvider(codex_command(args.codex_executable), effort=args.judge_effort)
        else:
            provider = OpenAIProvider()
        state = JudgeState(report_dir / "judge-state", resume=not args.judge_refresh)
        judge = Judge(None, args.judge_model, manifest["run_id"], provider=provider,
                      timeout=args.judge_timeout, attempts=args.judge_attempts, state=state)
        if manifest.get("model_config", {}).get("model") == args.judge_model:
            run_checks.append(Check("run.judge_independence", "warn",
                                    "Judge and producer use the same configured model identifier.",
                                    severity="medium", mandatory=False))
    judge_cases = set(args.judge_case or scope_coverage)
    if judge_cases - set(scope_coverage):
        raise ValueError("--judge-case must select cases in the run")
    summaries, trace_calls, links, lineage_errors = [], Counter(), {}, []
    work = []
    with closing(Dataset(args.dataset)) as dataset:
        for cid in scope_coverage:
            request = requests[cid]
            row = rows.get(cid)
            result, spec, by_type, events, trace_errors, trace_warnings = case_artifacts(
                run_dir, trace_dir, request, row, manifest, schemas
            )
            if revision:
                batches = [by_type]
                for path in sorted(trace_dir.glob(f"{cid}.aborted-*.jsonl")):
                    batch = defaultdict(list)
                    aborted, issues = load_jsonl(path, "TraceEvent", schemas)
                    lineage_errors.extend(issues)
                    for e in aborted:
                        if (e["case_id"], e["run_id"], e.get("policy_version")) != (cid, manifest["run_id"], manifest["policy_version"]):
                            lineage_errors.append(f"{path.name}: aborted trace has foreign identity")
                        else:
                            batch[e["type"]].append(e.get("payload", {}))
                    batches.append(batch)
                for batch in batches:
                    found, errors = attempt_links(cid, batch)
                    lineage_errors.extend(errors)
                    lineage_errors.extend(f"attempt appears in multiple traces: {key}" for key in links.keys() & found.keys())
                    links.update(found)
            else:
                trace_calls.update(cid for x in by_type["llm_call"] if x.get("status") == "ok")
            steps = list(dict.fromkeys(e["type"] for e in events))
            checks = [manifest_check, coverage, check("output.schema", row_errors.get(cid, []) or
                      ([] if row is not None else ["CSV output row missing or invalid"]), "Output row matches the schema."),
                      check("trace.integrity", trace_errors, "Trace envelope, sequence and output hash checked.",
                            severity="critical")]
            checks.extend(Check("trace.execution", "warn", warning, severity="medium", mandatory=False)
                          for warning in trace_warnings)
            try:
                evidence = dataset.case(request)
                if revision:
                    problems = [] if evidence_digest(dataset, evidence) == result.get("evidence_fingerprint") else [
                        "visible evidence hash differs from the independently reconstructed packet"
                    ]
                    checks.append(check("receipts.evidence_hash", problems, "Canonical visible evidence fingerprint verified."))
                checks.extend(assess_case(evidence, row, spec, result, by_type, revision=revision, root=args.dataset))
            except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError) as exc:
                checks.append(Check("case.assessment", "not_assessed", f"Malformed artifact or unsupported data: {exc}"))
            else:
                if row is not None and spec is not None:
                    if judge and cid in judge_cases:
                        receipts = {key: result[key] for key in ("claims", "media_observations") if key in result} if revision else None
                        work.append((len(summaries), evidence, spec, row, receipts))
                    else:
                        checks.append(UNASSESSED_JUDGE)
            summaries.append(verdict_record(request, steps, checks))
    if judge:
        evaluate_semantics(args.dataset, judge, args.judge_workers, work, summaries)
    if args.progress:
        production, missing, usage_errors, usage_warnings = [], True, [], ["Active-run snapshot does not certify usage."]
    else:
        production, missing, usage_errors, usage_warnings = production_usage(
            run_dir / "usage.jsonl", schemas, manifest, trace_calls, links if revision else None
        )
    usage_errors.extend(lineage_errors)
    usage = (Check("run.usage", "not_assessed", "Progress mode does not certify the unfinished ledger.",
                   severity="medium", mandatory=False) if args.progress else
             check("run.usage", usage_errors, "Usage ledger accessible and associated with the run.", severity="high"))
    run_checks.append(usage)
    run_checks.extend(Check("run.usage_lineage", "warn", message, severity="medium", mandatory=False)
                      for message in usage_warnings)
    if usage.status == "fail":
        for summary in summaries:
            summary["checks"].append(usage)
            summary["verdict"] = verdict(summary["checks"])
    if manifest["requests_file"] == "sample_marketing_requests.csv" and not args.no_sample_reference:
        sample_agreement(args.dataset, summaries, rows)
    write_reports(report_dir, manifest, run_checks, summaries, production, missing, usage_errors + usage_warnings, judge)
    return report_dir, summaries, run_checks


def evaluate_semantics(dataset_root, judge, workers, work, summaries):
    if workers < 1:
        raise ValueError("--judge-workers must be positive")
    started = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="semantic-judge")
    futures = {}
    try:
        for index, evidence, spec, row, receipts in work:
            futures[index] = executor.submit(assess_semantics, dataset_root, evidence, spec, row, judge, receipts)
        for index, future in futures.items():
            try:
                outcomes = future.result()
            except Exception as exc:
                outcomes = [Check("judge.semantic", "not_assessed",
                                  f"Judge task failed before verdict ({type(exc).__name__}); inspect attempt receipts.")]
            reviews = summaries[index]["checks"]
            reviews.extend(outcomes)
            summaries[index]["verdict"] = verdict(reviews)
    except KeyboardInterrupt:
        judge.stop.set()
        raise
    finally:
        executor.shutdown(wait=True, cancel_futures=True)
        judge.elapsed = time.monotonic() - started


def strict_command(value):
    # JSON argv avoids shell expansion and Windows quoting ambiguity.
    argv = strict_json(value)
    if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) and arg for arg in argv):
        raise ValueError("--judge-command must be a JSON array of non-empty argv strings")
    return argv


def parser():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--run-dir", type=Path, required=True)
    options.add_argument("--trace-dir", type=Path)
    options.add_argument("--output", type=Path, help="CSV path override (defaults to the run's own output.csv)")
    options.add_argument("--dataset", type=Path, default=CODE / "dataset")
    options.add_argument("--schemas", type=Path, default=CODE / "contracts" / "schemas")
    options.add_argument("--prompts", type=Path, default=CODE / "prompts")
    options.add_argument("--report-dir", type=Path)
    judge = options.add_mutually_exclusive_group()
    judge.add_argument("--judge", choices=("claude", "openai", "codex"))
    judge.add_argument("--judge-command", help="JSON array of argv strings for the external judge")
    options.add_argument("--judge-model")
    options.add_argument("--claude-executable")
    options.add_argument("--codex-executable")
    options.add_argument("--claude-settings-source", choices=("project", "user"), default="project",
                         help="Use an isolated temporary project or explicitly load user CLI settings")
    options.add_argument("--judge-timeout", type=float, default=120, help="Timeout in seconds per provider attempt")
    options.add_argument("--judge-workers", type=int, default=1, help="Maximum concurrent semantic case reviews")
    options.add_argument("--judge-attempts", type=int, default=3, help="Maximum attempts for a transiently failing phase")
    options.add_argument("--judge-effort", default="low", help="Reasoning effort for Claude Code")
    options.add_argument("--judge-refresh", action="store_true", help="Ignore successful judge checkpoints for this invocation")
    options.add_argument("--judge-case", action="append", help="Evaluate semantic domains for selected case IDs only")
    options.add_argument("--no-sample-reference", action="store_true")
    options.add_argument("--pilot", action="store_true", help="Evaluate only the case IDs declared in an existing pilot manifest")
    options.add_argument("--progress", action="store_true", help="Evaluate atomic checkpoints from an active run without claiming CSV or usage coverage")
    return options


def main():
    args = parser().parse_args()
    try:
        path, summaries, run_checks = evaluate(args)
    except KeyboardInterrupt:
        print("Evaluation interrupted. Completed phases and attempt receipts are available for resume.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"Evaluation could not start: {exc}", file=sys.stderr)
        return 2
    totals = Counter(case["verdict"] for case in summaries)
    benchmark = [case["sample_allocation_agreement"] for case in summaries
                 if case["sample_allocation_agreement"] is not None]
    if benchmark:
        print(f"Allocation agreement: {sum(benchmark)}/{len(benchmark)} samples")
    print(f"Verdicts: {dict(totals)}. Without the judge: {dict(Counter(deterministic_verdict(case['checks']) for case in summaries))}. Reports: {path}")
    return int(totals["FAIL"] > 0 or any(result.status == "fail" for result in run_checks))


if __name__ == "__main__":
    sys.exit(main())
