"""Per-case orchestration: evidence -> interpretation -> compile/solve/verify -> synthesis -> validation."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from campaign_agent.contracts import POLICY_VERSION, Request, sha256_json
from campaign_agent.evidence import Dataset
from campaign_agent.interpret import interpret
from campaign_agent.llm import Provider
from campaign_agent.optimize import solve
from campaign_agent.output import metric_row, to_csv_record
from campaign_agent.spec import DecisionSpec, compile_spec, normalize_spec, validate_spec
from campaign_agent.compose import synthesize
from campaign_agent.trace import Tracer
from campaign_agent.validate import validate_row


def _compute_code_fingerprint() -> str:
    import hashlib
    h = hashlib.sha256()
    for f in sorted(Path(__file__).parent.glob("*.py")):
        h.update(f.name.encode()); h.update(f.read_bytes())
    return h.hexdigest()


_CODE_FINGERPRINT = _compute_code_fingerprint()   # fixed at process start: records the code that actually ran, not later edits


def code_fingerprint() -> str:
    """sha256 over the decision-relevant source (agent/*.py) as loaded by this process."""
    return _CODE_FINGERPRINT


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
    claims: list = None
    media_observations: dict = None
    provenance: dict = None


def visible_ids(ev) -> dict:
    """Every record the model can see, including peer research reports for deliveries the request names."""
    return {"scopes": list(ev.scopes), "deliveries": list(ev.deliveries),
            "outcome_reports": [r["report_id"] for r in ev.outcome_reports + ev.peer["outcome_reports"]],
            "secondary_reports": [r["report_id"] for r in ev.secondary_reports + ev.peer["secondary_reports"]],
            "ad_limits": [r["limit_id"] for r in ev.ad_limits], "ab_tests": sorted({r["comparison_id"] for r in ev.ab_tests}),
            "video_segments": [r["segment_report_id"] for r in ev.video_segments], "ads": list(ev.ads),
            "peer_deliveries": list(ev.peer["deliveries"])}


def run_case(ds: Dataset, req: Request, provider: Optional[Provider], run_id: str, trace_dir: Optional[Path],
             work_dir: Path) -> CaseResult:
    tr = Tracer(run_id, req.case_id, trace_dir / f"{req.case_id}.jsonl" if trace_dir else None)
    ev = ds.case_view(req)
    tr.emit("case_start", {"request": req, "evidence_fingerprint": ev.fingerprint()})
    tr.emit("evidence_compiled", {"counts": ev.receipts[-1], "brief_path": ev.brief["path"] if ev.brief else None, "visible_ids": visible_ids(ev)})
    excluded = [r for r in ev.receipts if r["kind"] in ("excluded", "rejected_reference")]
    if excluded:
        tr.emit("evidence_excluded", {"receipts": excluded})

    if provider is None:   # deterministic-only path (tests / baseline): default policy spec
        spec, media_obs = DecisionSpec(case_id=req.case_id, assumptions=["no model: default policy only"]), {}
        spec_results = validate_spec(spec, ev)
    else:
        spec, media_obs, spec_results = interpret(ev, provider, tr, work_dir / "media")
    spec = normalize_spec(spec, ev)
    tr.emit("spec_validated", {"final": True, "spec": spec, "results": spec_results})

    model = compile_spec(spec, ev)
    tr.emit("metrics_computed", {"rows": [metric_row(req, m) for m in model.metrics.values()],
                                 "report_selection": {f"{a}|{s}": m.selection for (a, s), m in model.metrics.items()},
                                 "pooling_policy": "latest visible report per (delivery, series) unless an assessment cites authority; "
                                                   "distinct deliveries pooled only with identical secondary window_days; "
                                                   "deliveries excluded by assessment are not pooled"})
    plan = solve(model)
    tr.emit("optimization", {
        "objective": model.objective, "ordering": model.ordering, "solver": plan.solver, "status": plan.status, "stages": plan.stages,
        "candidates": [{"var_id": c.var_id, "ad_id": c.ad_id, "scope_id": c.scope_id, "kind": c.kind, "ub_usd": c.ub_usd} for c in model.candidates],
        "rows": [{"row_id": r.row_id, "origin": r.origin, "op": r.op, "rhs": r.rhs} for r in model.rows],
        "gate_log": model.gate_log, "blocked": model.blocked, "applied_caps": model.applied_caps,
        "capacity_receipts": model.capacity_receipts,
        "booking_options": [{"var_id": c.var_id, "option_id": c.option_id, "price": c.ub_usd, "components": c.components}
                            for c in model.candidates if c.kind == "booking"]})
    tr.emit("plan_verified", {"checks": plan.verification, "binding": plan.binding, "allocations": plan.allocations,
                              "unallocated": plan.unallocated, "selected_options": plan.selected_options})

    calc_receipts = [e["payload"] for e in tr.events if e["type"] == "tool_result" and e["payload"].get("tool") == "calc"]
    row, synth_results, claim_receipts = synthesize(ev, spec, model, plan, media_obs, calc_receipts, provider, tr)
    out_results = validate_row(row, ev, plan, set(media_obs))
    to_csv_record(row)   # serialization invariants (raises on violation)
    results = spec_results + synth_results + out_results
    tr.emit("validation", {"results": results})
    hard_fail = any(r.status == "fail" and r.severity == "critical" and r.check_id.startswith(("output.", "plan.")) for r in out_results)
    unresolved = [o.id for o in spec.obligations if o.resolution in ("unresolved", "conflict", "missing_evidence", "unsupported")]
    status = "error" if hard_fail else ("held" if plan.status == "held" else
                                        "degraded" if any(r.status == "fail" for r in results) or unresolved else "ok")
    tr.emit("case_end", {"status": status, "output_row_sha256": sha256_json(row), "fallback": provider is None, "unresolved": unresolved})
    plan_summary = {"status": plan.status, "solver": plan.solver, "ordering": model.ordering, "allocations": [
        {"ad_id": a["ad_id"], "scope_id": a["scope_id"], "amount": str(a["amount"]), "kind": a["kind"]} for a in plan.allocations],
        "selected_options": [{**o, "price": str(o["price"]), "projected_net": None if o["projected_net"] is None else str(o["projected_net"]),
                              "components": [{k: (str(v) if v is not None and not isinstance(v, (int, str)) else v) for k, v in c.items()}
                                             for c in o["components"]]} for o in plan.selected_options],
        "capacity_receipts": model.capacity_receipts,
        "unallocated": str(plan.unallocated), "binding": plan.binding}
    calls = [e["payload"] for e in tr.events if e["type"] == "llm_call"]
    provenance = {"providers": sorted({c.get("provider") for c in calls if c.get("provider")}),
                  "models": sorted({c.get("model") for c in calls if c.get("model")}),
                  "resolved_models": sorted({c.get("resolved_model") for c in calls if c.get("resolved_model")}),
                  "llm_calls": len(calls), "attempts": sum(len(c.get("attempts") or []) for c in calls),
                  "code_sha256": code_fingerprint(), "policy_version": POLICY_VERSION}
    return CaseResult(req.case_id, status, row, spec, results, plan_summary, unresolved, ev.fingerprint(), claim_receipts, media_obs,
                      provenance)


def save_case(res: CaseResult, cases_dir: Path) -> None:
    """Atomic checkpoint with a self-checksum (sha256 of the canonical body) verified on resume/assembly."""
    cases_dir.mkdir(parents=True, exist_ok=True)
    body = json.loads(json.dumps({
        "case_id": res.case_id, "status": res.status, "output_row": res.row, "output_row_sha256": sha256_json(res.row),
        "spec": res.spec.model_dump(mode="json"), "plan": res.plan, "validation": [r.model_dump() for r in res.validation],
        "unresolved": res.unresolved, "evidence_fingerprint": res.evidence_fingerprint, "claims": res.claims or [],
        "media_observations": list((res.media_observations or {}).values()), "provenance": res.provenance}, ensure_ascii=False, default=str))
    body["checkpoint_sha256"] = sha256_json(body)
    tmp = cases_dir / f"{res.case_id}.json.tmp"
    tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    tmp.replace(cases_dir / f"{res.case_id}.json")


def load_checkpoint(path: Path) -> Optional[dict]:
    """Returns the checkpoint body if intact, else None (the case is re-run)."""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    want = body.pop("checkpoint_sha256", None)
    if want is None or sha256_json(body) != want or sha256_json(body.get("output_row")) != body.get("output_row_sha256"):
        return None
    return body
