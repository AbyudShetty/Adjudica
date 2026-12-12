"""Per-case orchestration: evidence -> interpretation -> compile/solve/verify -> synthesis -> validation."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from agent.contracts import Request, sha256_json
from agent.evidence import Dataset
from agent.interpret import interpret
from agent.llm import Provider
from agent.optimize import solve
from agent.output import metric_row, to_csv_record
from agent.spec import DecisionSpec, compile_spec, validate_spec
from agent.compose import synthesize
from agent.trace import Tracer
from agent.validate import validate_row


@dataclass
class CaseResult:
    case_id: str
    status: str
    row: dict
    spec: DecisionSpec
    validation: list
    plan: dict
    unresolved: list
    evidence_fingerprint: str


def run_case(ds: Dataset, req: Request, provider: Optional[Provider], run_id: str, trace_dir: Optional[Path],
             work_dir: Path) -> CaseResult:
    tr = Tracer(run_id, req.case_id, trace_dir / f"{req.case_id}.jsonl" if trace_dir else None)
    ev = ds.case_view(req)
    tr.emit("case_start", {"request": req, "evidence_fingerprint": ev.fingerprint()})
    tr.emit("evidence_compiled", {
        "counts": ev.receipts[-1], "brief_path": ev.brief["path"] if ev.brief else None,
        "visible_ids": {"scopes": list(ev.scopes), "deliveries": list(ev.deliveries),
                        "outcome_reports": [r["report_id"] for r in ev.outcome_reports],
                        "secondary_reports": [r["report_id"] for r in ev.secondary_reports],
                        "ad_limits": [r["limit_id"] for r in ev.ad_limits], "ab_tests": sorted({r["comparison_id"] for r in ev.ab_tests}),
                        "video_segments": [r["segment_report_id"] for r in ev.video_segments], "ads": list(ev.ads),
                        "peer_deliveries": list(ev.peer["deliveries"])}})
    excluded = [r for r in ev.receipts if r["kind"] in ("excluded", "rejected_reference")]
    if excluded:
        tr.emit("evidence_excluded", {"receipts": excluded})

    if provider is None:   # deterministic-only path (tests / baseline): default policy spec
        spec, media_obs = DecisionSpec(case_id=req.case_id, assumptions=["no model: default policy only"]), {}
        spec_results = validate_spec(spec, ev)
    else:
        spec, media_obs, spec_results = interpret(ev, provider, tr, work_dir / "media")
    tr.emit("spec_validated", {"final": True, "spec": spec, "results": spec_results})

    model = compile_spec(spec, ev)
    tr.emit("metrics_computed", {"rows": [metric_row(req, m) for m in model.metrics.values()]})
    plan = solve(model)
    tr.emit("optimization", {
        "objective": model.objective, "ordering": model.ordering, "solver": plan.solver, "status": plan.status, "stages": plan.stages,
        "candidates": [{"var_id": c.var_id, "ad_id": c.ad_id, "scope_id": c.scope_id, "kind": c.kind, "ub_usd": c.ub_usd} for c in model.candidates],
        "rows": [{"row_id": r.row_id, "origin": r.origin, "op": r.op, "rhs": r.rhs} for r in model.rows],
        "gate_log": model.gate_log, "blocked": model.blocked, "applied_caps": model.applied_caps})
    tr.emit("plan_verified", {"checks": plan.verification, "binding": plan.binding,
                              "allocations": plan.allocations, "unallocated": plan.unallocated})

    calc_receipts = [e["payload"] for e in tr.events if e["type"] == "tool_result" and e["payload"].get("tool") == "calc"]
    row, synth_results = synthesize(ev, spec, model, plan, media_obs, calc_receipts, provider, tr)
    out_results = validate_row(row, ev, plan, set(media_obs))
    to_csv_record(row)   # serialization invariants (raises on violation)
    results = spec_results + synth_results + out_results
    tr.emit("validation", {"results": results})
    hard_fail = any(r.status == "fail" and r.severity == "critical" and r.check_id.startswith(("output.", "plan.")) for r in out_results)
    unresolved = [o.id for o in spec.obligations if o.resolution in ("unresolved", "conflict", "missing_evidence", "unsupported")]
    status = "error" if hard_fail else ("held" if plan.status == "held" else
                                        "degraded" if any(r.status == "fail" for r in results) or unresolved else "ok")
    tr.emit("case_end", {"status": status, "output_row_sha256": sha256_json(row), "fallback": provider is None, "unresolved": unresolved})
    plan_summary = {"status": plan.status, "solver": plan.solver, "allocations": [
        {"ad_id": a["ad_id"], "scope_id": a["scope_id"], "amount": str(a["amount"]), "kind": a["kind"]} for a in plan.allocations],
        "unallocated": str(plan.unallocated), "binding": plan.binding}
    return CaseResult(req.case_id, status, row, spec, results, plan_summary, unresolved, ev.fingerprint())


def save_case(res: CaseResult, cases_dir: Path) -> None:
    cases_dir.mkdir(parents=True, exist_ok=True)
    tmp = cases_dir / f"{res.case_id}.json.tmp"
    tmp.write_text(json.dumps({"case_id": res.case_id, "status": res.status, "output_row": res.row,
                               "spec": res.spec.model_dump(mode="json"), "plan": res.plan,
                               "validation": [r.model_dump() for r in res.validation], "unresolved": res.unresolved,
                               "evidence_fingerprint": res.evidence_fingerprint}, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(cases_dir / f"{res.case_id}.json")
