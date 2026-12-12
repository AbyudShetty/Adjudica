from collections import Counter, defaultdict
from dataclasses import asdict
from decimal import Decimal
import json

from .common import canonical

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
                  "For the Claude CLI ledger, base and cache input components are additive. The report does not assume "
                  "how an external judge adapter accounts for overlapping counters.", ""])
    combined_missing = sum(any(r.get(key) is None for key in TOKENS) for r in live)
    if all(r["provider"] == "anthropic-claude-cli" for r in live):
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


def display(value, missing, count, *, money=False):
    if missing and missing == count:
        return f"unavailable ({missing} missing)"
    shown = f"{value:.6f}" if money else str(int(value))
    return f"{shown} known ({missing} missing)" if missing else shown


def write_reports(directory, manifest, run_checks, cases, production, ledger_missing, usage_issues, judge):
    directory.mkdir(parents=True, exist_ok=True)
    run_id = manifest["run_id"]
    verdicts = Counter(case["verdict"] for case in cases)
    judged = sum(any(c.check_id.startswith("judge.") and c.status in {"pass", "fail"}
                     for c in case["checks"]) for case in cases)
    bench = Counter(case["sample_allocation_agreement"] for case in cases)
    lines = [
        "# Independent evaluation", "", f"Run `{run_id}` on `{manifest['requests_file']}`.",
        "", f"Verdicts among {len(cases)} evaluated cases: " + ", ".join(
            f"{label} {verdicts[label]}" for label in ("PASS", "PASS_WITH_WARNINGS", "FAIL")
        ) + ".", f"Cases with a definitive model-judge result on at least one domain: {judged}/{len(cases)}.",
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
        "cases": [dict(case, checks=[asdict(c) for c in case["checks"]]) for case in cases],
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
        usage_table(lines, judge.usage, len({item["case_id"] for item in judge.usage}))
        _write(directory / "judge_usage.jsonl", "".join(canonical(x) + "\n" for x in judge.usage))
        _write(directory / "judge_audit.jsonl", "".join(canonical(x) + "\n" for x in judge.audits))
    _write(directory / "usage_report.md", "\n".join(lines) + "\n")


def _write(path, data):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(data)
