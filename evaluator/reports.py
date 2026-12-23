from collections import Counter, defaultdict
from dataclasses import asdict
from decimal import Decimal
import json
import os
from statistics import median
from uuid import uuid4

from .common import canonical, deterministic_verdict

TOKENS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
COST = "cost_usd_reported"


def cell(value):
    return str(value).replace("|", r"\|").replace("\r", " ").replace("\n", " ")


def attempt_totals(records, fields):
    totals = {field: sum((Decimal(str(r[field])) for r in records if r.get(field) is not None), Decimal())
              for field in fields}
    missing = {field: sum(r.get(field) is None for r in records) for field in fields}
    return totals, missing


def usage_table(lines, records, cases, *, absent=False):
    if absent:
        lines.append("Usage ledger unavailable. Calls, tokens and estimated cost cannot be established.")
        return
    if not records:
        lines.append("The ledger records zero inference calls.")
        return
    lines.extend([
        "| Provider / model | Records | Live attempts | Cache hits | Non-OK live | Input* | Output | Cache write | Cache read | Reported estimate USD |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    groups = defaultdict(list)
    for item in records:
        groups[item["provider"], item["model"]].append(item)
    groups[("All", "models")] = records
    fields = (*TOKENS, COST)
    for group, items in groups.items():
        live = [r for r in items if not r["cache_hit"]]
        totals, missing = attempt_totals(live, fields)
        displayed = [display(totals[f], missing[f], len(live), money=f == COST) for f in fields]
        lines.append("| " + " | ".join(map(cell, [
            " / ".join(group), len(items), len(live), len(items) - len(live),
            sum(r["status"] != "ok" for r in live), *displayed,
        ])) + " |")
    live = [r for r in records if not r["cache_hit"]]
    totals, missing = attempt_totals(live, fields)
    lines.extend(["", "*Input is the ledger's base input field. Cache-write and cache-read columns are kept separate. "
                  "Claude CLI and normalized OpenAI Responses and Codex CLI counters are additive when complete. "
                  "External adapters may use overlapping counters.", ""])
    combined_missing = sum(any(r.get(key) is None for key in TOKENS) for r in live)
    if all(r["provider"] in {"anthropic-claude-cli", "openai-responses", "openai-codex-cli"} for r in live):
        token_total = sum((totals[f] for f in TOKENS), Decimal())
        lines.append(f"- Total token component sum: {display(token_total, combined_missing, len(live))}.")
        if cases and not combined_missing:
            lines.append(f"- Mean tokens over {cases} run requests: {token_total / cases:.2f}.")
        elif cases:
            lines.append(f"- Full mean tokens over {cases} run requests: unavailable (incomplete counters).")
    else:
        base_missing = sum(any(r.get(k) is None for k in TOKENS[:2]) for r in live)
        base = totals["input_tokens"] + totals["output_tokens"]
        lines.append(f"- Base input plus output: {display(base, base_missing, len(live))}. "
                     "Combined total including cache tokens requires provider-specific accounting.")
        if cases and not base_missing:
            lines.append(f"- Mean base input plus output tokens over {cases} requests: {base / cases:.2f}.")
    if cases and not missing[COST]:
        lines.append(f"- Estimated cost per request over {cases} requests: USD {totals[COST] / cases:.6f}.")
    elif cases:
        lines.append(f"- Full estimated cost per request over {cases} requests: unavailable (incomplete estimates).")
    if any(r["cache_hit"] for r in records):
        lines.append("- Cache hits preserve historical counters in the ledger. Those counters are excluded from "
                     "this run's live totals and cost estimate.")
    if any("reasoning_tokens" in r for r in live):
        known = [r["reasoning_tokens"] for r in live if r.get("reasoning_tokens") is not None]
        lines.append(f"- Reasoning tokens, included in output when reported: {sum(known)} known "
                     f"({len(live) - len(known)} attempts without that counter).")


def display(value, missing, count, *, money=False):
    if missing and missing == count:
        return f"unavailable ({missing} missing)"
    shown = f"{value:.6f}" if money else str(int(value))
    return f"{shown} known ({missing} missing)" if missing else shown


def write_reports(directory, manifest, run_checks, cases, production, ledger_missing, usage_issues, judge):
    directory.mkdir(parents=True, exist_ok=True)
    run_id = manifest["run_id"]
    verdicts = Counter(case["verdict"] for case in cases)
    deterministic = Counter(deterministic_verdict(case["checks"]) for case in cases)
    judged = sum(any(c.check_id.startswith("judge.") and c.status in {"pass", "fail"}
                     for c in case["checks"]) for case in cases)
    bench = Counter(case["sample_allocation_agreement"] for case in cases)
    lines = [
        "# Independent evaluation", "", f"Run `{run_id}` on `{manifest['requests_file']}`.",
        "", f"Verdicts among {len(cases)} evaluated cases: " + ", ".join(
            f"{label} {verdicts[label]}" for label in ("PASS", "PASS_WITH_WARNINGS", "FAIL")
        ) + ".", f"Cases with a definitive model-judge result on at least one domain: {judged}/{len(cases)}.",
        "Deterministic verdicts (model judge excluded): " + ", ".join(
            f"{label} {deterministic[label]}" for label in ("PASS", "PASS_WITH_WARNINGS", "FAIL")) + ".",
        "Allocation agreement is a sample regression only. Check-level results determine the full verdict.",
    ]
    if bench[True] or bench[False]:
        lines.append(f"Sample allocation maps and balances matching the worked examples: "
                     f"{bench[True]}/{bench[True] + bench[False]} comparable cases. "
                     f"{bench[None]} case(s) lack a comparison.")
    by_check = defaultdict(Counter)
    for case in cases:
        for outcome in case["checks"]:
            by_check[outcome.check_id][outcome.status] += 1
    lines.extend(["", "## Check counts", "", "| Check | Pass | Fail | Warn | Not assessed |",
                  "|---|---:|---:|---:|---:|"])
    for key, counts in sorted(by_check.items()):
        lines.append("| " + " | ".join([f"`{cell(key)}`", *(
            str(counts[x]) for x in ("pass", "fail", "warn", "not_assessed")
        )]) + " |")
    lines.extend(["", "## Run-level checks", ""])
    for c in run_checks:
        lines.append(f"- `{c.check_id}` **{c.status.upper()}**. {cell(c.message)}")
    for case in cases:
        lines.extend(["", f"## {case['case_id']} — {case['verdict']}", "",
                      "Trace steps: " + (", ".join(case["steps"]) or "unavailable") + ".",
                      "", "| Check | Result | Reason and evidence |", "|---|---|---|"])
        for c in case["checks"]:
            refs = " Sources: " + ", ".join(c.refs) if c.refs else ""
            lines.append(f"| `{cell(c.check_id)}` | {c.status} | {cell(c.message + refs)} |")
    _write(directory / "evaluation.md", "\n".join(lines) + "\n")
    _write(directory / "evaluation.json", json.dumps({
        "run_id": run_id, "requests_file": manifest["requests_file"],
        "run_checks": [asdict(c) for c in run_checks],
        "cases": [dict(case, deterministic_verdict=deterministic_verdict(case["checks"]), checks=[asdict(c) for c in case["checks"]])
                  for case in cases],
    }, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    lines = ["# Token usage and cost", "", f"Run `{run_id}`. Requests in manifest: {len(manifest['case_ids'])}.",
             "", "Counts are provider-reported measurements in the run ledger. Cost fields are provider estimates "
             "(Claude CLI list-price equivalents). Actual billing was not observed. Missing counters are identified below.",
             "", "## Production run", ""]
    if usage_issues:
        lines.extend(["Ledger completeness issues:", "", *[f"- {cell(issue)}" for issue in usage_issues], ""])
    usage_table(lines, production, len(manifest["case_ids"]), absent=ledger_missing)
    lines.extend(["", "## Independent judge", ""])
    if judge is None:
        lines.append("No model judge was run.")
    else:
        receipts = judge.state.attempts()
        judge_usage = [receipt["usage"] for receipt in receipts]
        requested = {item["case_id"] for item in receipts} | {a["case_id"] for a in judge.state.activities}
        usage_table(lines, judge_usage, len(requested))
        lines.extend(judge_execution(judge, receipts))
        _write(directory / "judge_usage.jsonl", "".join(canonical(x) + "\n" for x in judge_usage))
        _write(directory / "judge_diagnostics.jsonl", "".join(canonical(x) + "\n" for x in receipts))
        _write(directory / "judge_audit.jsonl", "".join(canonical(x) + "\n" for x in judge.audits))
    _write(directory / "usage_report.md", "\n".join(lines) + "\n")


def _write(path, data):
    staging = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with staging.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def judge_execution(judge, receipts):
    attempts = Counter((item["phase"], item["outcome"]) for item in receipts)
    current = len(judge.state.new_attempts)
    local_only = sum(item.get("diagnostics", {}).get("provider_invocation") is False for item in receipts)
    inventory, assess = (Counter(a["resumed"] for a in judge.state.activities if a["phase"] == phase)
                         for phase in ("inventory", "assess"))
    lines = ["", "### Judge execution", "",
             f"- Adapter attempts in this invocation: {current}. Historical receipts for the same payloads: {len(receipts) - current}.",
             f"- Structured inventory phases: {inventory[False]} new, {inventory[True]} resumed.",
             f"- Structured assessment phases: {assess[False]} new, {assess[True]} resumed.",
             "- Resumed phases did not invoke the provider or duplicate the original metering."]
    if local_only:
        lines.append(f"- {local_only} recorded adapter attempt(s) failed locally before provider invocation.")
    if judge.elapsed is not None:
        lines.append(f"- Semantic wall time: {judge.elapsed:.2f} s.")
        if judge.elapsed and assess[False]:
            lines.append(f"- Observed throughput: {60 * assess[False] / judge.elapsed:.2f} fresh structured cases/minute "
                         "for this invocation, including startup, media extraction and retries.")
    for phase in ("inventory", "assess"):
        durations = [r["usage"]["latency_ms"] / 1000 for r in judge.state.new_attempts.values()
                     if r["phase"] == phase and r["outcome"] == "ok" and r["usage"].get("latency_ms") is not None]
        if durations:
            lines.append(f"- Successful fresh {phase} attempts: median {median(durations):.2f} s "
                         f"(range {min(durations):.2f}–{max(durations):.2f} s).")
    lines.extend(f"- {phase} / {outcome}: {count} attempt(s)." for (phase, outcome), count in sorted(attempts.items()))
    lines.extend(f"- {warning}" for warning in sorted(judge.state.warnings))
    return lines
