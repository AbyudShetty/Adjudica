"""Evidence-grounded synthesis + deterministic assembly of the output row.

The model writes narrative fields from a facts sheet of computed/observed values only. Code fills every
computed field (allocations, metrics, test cost/feasibility), validates ids, and rejects prose numbers that do
not trace to the facts sheet (one targeted repair, then deterministic replacement).
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

from agent.contracts import ValidationResult
from agent.evidence import CaseEvidence
from agent.llm import Message, Provider
from agent.media import fmt_ms
from agent.metrics import Assessment, F, pair_metrics, round2
from agent.optimize import Plan
from agent.output import allocation_rows, metric_row, num_out
from agent.spec import CompiledModel, DecisionSpec
from agent.trace import Tracer

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
STR_LIST = {"type": "array", "items": {"type": "string"}}
SYNTH_SCHEMA = {
    "type": "object",
    "properties": {
        "creative_recommendations": {"type": "array", "items": {"type": "object", "properties": {
            "ad_variant_id": {"type": ["string", "null"]}, "element": {"type": "string"}, "proposed_change": {"type": "string"},
            "reference": {"type": "string"}, "reason": {"type": "string"}, "source_id": {"type": "string"}},
            "required": ["ad_variant_id", "element", "proposed_change"]}},
        "comparisons": {"type": "array", "items": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["analyzed", "proposed"]}, "comparison_id": {"type": ["string", "null"]},
            "arms": STR_LIST, "varied": STR_LIST, "held_fixed": STR_LIST, "finding": {"type": "string"},
            "decision_rule": {"type": "string"}}, "required": ["status", "comparison_id", "arms", "varied", "held_fixed"]}},
        "evidence_refs": {"type": "array", "items": {"type": "object", "properties": {
            "source_id": {"type": "string"}, "detail": {"type": "string"}}, "required": ["source_id", "detail"]}},
        "rationale": {"type": "string"},
    },
    "required": ["creative_recommendations", "comparisons", "evidence_refs", "rationale"],
}


# ---------------- facts ----------------
def arm_metrics(ev: CaseEvidence, spec: DecisionSpec) -> list[dict]:
    """Deterministic per-arm results for each visible completed comparison."""
    assess = {a.record_id: Assessment(a.record_id, a.maturity, a.authority, a.exclude_from_pooling) for a in spec.assessments}
    req, out = ev.request, []
    for cid in sorted({r["comparison_id"] for r in ev.ab_tests}):
        rows = [r for r in ev.ab_tests if r["comparison_id"] == cid]
        arms = []
        for arm in sorted({r["arm_id"] for r in rows}):
            members = [r for r in rows if r["arm_id"] == arm]
            per = []
            for r in members:
                d = ev.deliveries.get(r["delivery_id"])
                if d is None:
                    per.append({"delivery_id": r["delivery_id"], "in_case": False})
                    continue
                isolate = {k: v for k, v in assess.items() if k != d["delivery_id"]} | {   # this delivery only, raw
                    o["delivery_id"]: Assessment(o["delivery_id"], exclude_from_pooling=True)
                    for o in ev.deliveries.values() if o["delivery_id"] != d["delivery_id"]}
                m = pair_metrics(ev, d["ad_id"], d["scope_id"], assessments=isolate)
                row = metric_row(req, m)
                per.append({"delivery_id": d["delivery_id"], "ad_id": d["ad_id"], "scope_id": d["scope_id"], "spend_usd": row["spend_usd"],
                            "qualifying_outcomes": m.outcomes, "primary": row["primary"], "secondary": row["secondary"],
                            "excluded_by_assessment": bool(assess.get(d["delivery_id"]) and assess[d["delivery_id"]].exclude_from_pooling)})
            arms.append({"arm_id": arm, "deliveries": per, "assignment_method": members[0]["assignment_method"],
                         "changed_element": members[0]["changed_element"], "held_fixed": members[0]["held_fixed"],
                         "reported_on": members[0]["reported_on"]})
        out.append({"comparison_id": cid, "arms": arms})
    return out


def segment_facts(ev: CaseEvidence) -> list[dict]:
    out = []
    for s in ev.video_segments:
        out.append({"segment_report_id": s["segment_report_id"], "delivery_id": s["delivery_id"],
                    "window": f"{fmt_ms(s['segment_start_ms'])}–{fmt_ms(s['segment_end_ms'])}",
                    "start_s": s["segment_start_ms"] / 1000, "end_s": s["segment_end_ms"] / 1000,
                    "playbacks_at_start": s["playbacks_at_start"], "playbacks_at_end": s["playbacks_at_end"], "cta_clicks": s["cta_clicks"],
                    "cta_per_100_playbacks": round2(Fraction(s["cta_clicks"] * 100, s["playbacks_at_start"])) if s["playbacks_at_start"] else None,
                    "retention_pct": round2(Fraction(s["playbacks_at_end"] * 100, s["playbacks_at_start"])) if s["playbacks_at_start"] else None})
    return out


def experiment_facts(spec: DecisionSpec, plan: Plan, ev: CaseEvidence) -> Optional[dict]:
    e = spec.experiment
    if e is None:
        return None
    out: dict[str, Any] = {"arms": e.arms, "available_for_test_usd": num_out(plan.unallocated)}
    if e.per_arm_usd is not None:
        cost = e.arms * F(e.per_arm_usd) + (F(e.one_time_fees_usd) if e.one_time_fees_usd else 0)
        out |= {"per_arm_usd": num_out(F(e.per_arm_usd)), "one_time_fees_usd": num_out(F(e.one_time_fees_usd or 0)),
                "estimated_cost_usd": num_out(cost), "fits_budget": cost <= plan.unallocated,
                "shortfall_usd": num_out(max(Fraction(0), cost - plan.unallocated)),
                "per_arm_affordable_usd": num_out(max(Fraction(0), plan.unallocated - F(e.one_time_fees_usd or 0)) / e.arms)}
    if e.result_date:
        out["result_date"] = e.result_date
        if e.delivery_days is not None and e.reporting_days is not None:
            ready = date.fromisoformat(ev.as_of) + timedelta(days=e.delivery_days + e.reporting_days)
            out |= {"earliest_result_date": ready.isoformat(), "fits_deadline": ready.isoformat() <= e.result_date}
        else:
            out["fits_deadline"] = None
            out["fits_deadline_note"] = "delivery/reporting duration not established by the evidence"
    return out


def facts_sheet(ev: CaseEvidence, spec: DecisionSpec, model: CompiledModel, plan: Plan, media_obs: dict, calc_receipts: list) -> dict:
    req = ev.request
    return {
        "request": req.model_dump(),
        "objective_ordering": spec.objective.ordering,
        "plan": {"status": plan.status, "allocations": allocation_rows(plan), "unallocated_budget_usd": num_out(plan.unallocated),
                 "binding_constraints": plan.binding},
        "metrics": [metric_row(req, m) for m in model.metrics.values()],
        "ineligible_or_excluded_deliveries": [
            {"delivery_id": d["delivery_id"], "ad_id": d["ad_id"], "scope_id": d["scope_id"], "scope_eligible": ev.scopes[d["scope_id"]]["eligible"],
             "spend_usd": d["spend_usd"], "outcome_counts": [(r["report_id"], r["event"], r["count"]) for r in ev.outcome_reports if r["delivery_id"] == d["delivery_id"]],
             "secondary": [(r["report_id"], r["metric"], r["numerator"], r["denominator"]) for r in ev.secondary_reports if r["delivery_id"] == d["delivery_id"]]}
            for d in ev.deliveries.values() if ev.scopes[d["scope_id"]]["eligible"] != 1],
        "funnel_reports": [(r["report_id"], r["delivery_id"], r["event"], r["count"]) for r in ev.outcome_reports if r["stage"] == "funnel"],
        "gates": model.gate_log,
        "blocked_or_unresolved": model.blocked,
        "applied_limits": model.applied_caps,
        "scopes": [{k: s[k] for k in ("scope_id", "region", "audience", "eligible", "max_spend_usd", "language")} for s in ev.scopes.values()],
        "ad_limits": [{k: l[k] for k in ("limit_id", "scope_id", "ad_id", "max_spend_usd", "effective_on", "reported_on", "reason")} for l in ev.ad_limits],
        "ads": [{k: a[k] for k in ("ad_id", "ad_source", "brand", "cta", "ad_copy", "media_path")} for a in ev.ads.values()],
        "comparisons": arm_metrics(ev, spec),
        "video_segments": segment_facts(ev),
        "media_observations": list(media_obs.values()),
        "experiment": experiment_facts(spec, plan, ev),
        "calculations": calc_receipts,
        "peer_evidence": ev.peer,
        "deliverables": [d.model_dump() for d in spec.deliverables],
        "obligations": [{k: o.model_dump()[k] for k in ("id", "summary", "kind", "resolution", "reason")} for o in spec.obligations],
        "assumptions": spec.assumptions,
    }


# ---------------- numeric claim check ----------------
NUMBER = re.compile(r"(?<![\w.:/-])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\w])")


def _allowed_numbers(facts: dict) -> set[Fraction]:
    allowed: set[Fraction] = {Fraction(0), Fraction(1), Fraction(2), Fraction(100)}

    def add(v: Fraction):
        allowed.add(v)
        allowed.add(Fraction(round2(v)).limit_denominator(100))
        allowed.add(Fraction(round(float(v))))
        allowed.add(Fraction(round(float(v), 1)).limit_denominator(10))

    def walk(o):
        if isinstance(o, bool) or o is None:
            return
        if isinstance(o, (int, float)):
            add(F(o))
        elif isinstance(o, str):
            for m in re.finditer(r"\d+(?:\.\d+)?", o):
                add(F(m.group(0)))
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    walk(facts)
    return allowed


def unsupported_numbers(text: str, allowed: set[Fraction]) -> list[str]:
    bad = []
    for m in NUMBER.finditer(text or ""):
        whole, frac = m.group(1).replace(",", ""), m.group(2)
        v = F(f"{whole}.{frac}" if frac else whole)
        if v not in allowed:
            bad.append(m.group(0))
    return bad


def _text_fields(out: dict) -> list[tuple[str, str]]:
    fields = [("rationale", out.get("rationale", ""))]
    for i, c in enumerate(out.get("creative_recommendations", [])):
        fields += [(f"creative[{i}].{k}", str(c.get(k) or "")) for k in ("proposed_change", "reason")]
    for i, c in enumerate(out.get("comparisons", [])):
        fields += [(f"comparison[{i}].{k}", str(c.get(k) or "")) for k in ("finding", "decision_rule")]
    for i, e in enumerate(out.get("evidence_refs", [])):
        fields.append((f"evidence[{i}].detail", e.get("detail", "")))
    return fields


# ---------------- assembly ----------------
def deterministic_rationale(ev: CaseEvidence, plan: Plan, model: CompiledModel) -> str:
    if plan.allocations:
        funded = "; ".join(f"{a['ad_id']} in {ev.scopes[a['scope_id']]['region']} ({a['scope_id']}) ${num_out(a['amount'])}" for a in plan.allocations)
        s = f"Fund {funded}: confirmed {ev.request.objective.replace('_', ' ')} evidence that meets the {ev.request.secondary_metric.replace('_', ' ')} limit."
    else:
        s = "No placement has confirmed qualifying evidence that meets every applicable limit at the cutoff."
    if plan.unallocated:
        s += f" ${num_out(plan.unallocated)} stays unallocated because the remaining placements are capped, pending, failing a limit, or blocked."
    return s


def synthesize(ev: CaseEvidence, spec: DecisionSpec, model: CompiledModel, plan: Plan, media_obs: dict, calc_receipts: list,
               provider: Optional[Provider], tracer: Tracer) -> tuple[dict, list[ValidationResult]]:
    req, results = ev.request, []
    facts = facts_sheet(ev, spec, model, plan, media_obs, calc_receipts)
    allowed = _allowed_numbers(facts)
    visible = set(ev.records()) | set(media_obs) | {req.case_id, req.campaign_id}
    out: dict = {"creative_recommendations": [], "comparisons": [], "evidence_refs": [], "rationale": ""}
    if provider is not None:
        system = (PROMPTS / "synthesize.md").read_text(encoding="utf-8")
        convo = [Message("FACTS SHEET:\n" + json.dumps(facts, ensure_ascii=False, default=str))]
        for attempt in range(2):
            res = provider.complete(system, convo, SYNTH_SCHEMA, role="synthesize" if attempt == 0 else "repair", case_id=req.case_id)
            tracer.emit("llm_call", {"role": "synthesize", "attempt": attempt, "status": res.status, "cache_hit": res.cache_hit, "usage": res.usage})
            if res.status != "ok":
                break
            out = res.data
            bad = [(f, unsupported_numbers(t, allowed)) for f, t in _text_fields(out)]
            bad = [(f, b) for f, b in bad if b]
            bad_ids = [e.get("source_id") for e in out.get("evidence_refs", []) if e.get("source_id") not in visible]
            tracer.emit("synthesis", {"attempt": attempt, "unsupported_numbers": bad, "unknown_ids": bad_ids})
            if not bad and not bad_ids:
                break
            if attempt == 0:
                tracer.emit("repair", {"attempt": 1, "reasons": [f for f, _ in bad] + [f"id:{i}" for i in bad_ids]})
                convo += [Message("Your reply: " + json.dumps(out, ensure_ascii=False)),
                          Message("These numbers are not in the facts sheet (remove or replace with facts-sheet figures): "
                                  + json.dumps(bad) + "; unknown source ids: " + json.dumps(bad_ids) + ". Return the corrected full reply.")]
    # ---- deterministic enforcement ----
    for f, b in [(f, unsupported_numbers(t, allowed)) for f, t in _text_fields(out)]:
        if b:
            results.append(ValidationResult(check_id=f"claims.unsupported_number.{f}", severity="high", status="fail",
                                            message=f"removed field with numbers not in facts: {b}"))
    if any(r.check_id == "claims.unsupported_number.rationale" for r in results) or not out.get("rationale"):
        out["rationale"] = deterministic_rationale(ev, plan, model)
    out["creative_recommendations"] = [c for i, c in enumerate(out.get("creative_recommendations", []))
                                       if not any(r.check_id.startswith(f"claims.unsupported_number.creative[{i}]") for r in results)]
    cmps = []
    cmp_ids = {c["comparison_id"]: {a["arm_id"] for a in c["arms"]} for c in facts["comparisons"]}
    for i, c in enumerate(out.get("comparisons", [])):
        if any(r.check_id.startswith(f"claims.unsupported_number.comparison[{i}]") for r in results):
            continue
        if c["status"] == "analyzed":
            if c.get("comparison_id") not in cmp_ids or not set(c.get("arms", [])) <= cmp_ids[c["comparison_id"]]:
                results.append(ValidationResult(check_id=f"claims.comparison_id.{i}", severity="high", status="fail",
                                                message=f"unknown comparison/arms {c.get('comparison_id')} {c.get('arms')}"))
                continue
        else:
            c["comparison_id"] = None
            for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline"):
                c.pop(k, None)
            ex = facts["experiment"]
            if ex and "estimated_cost_usd" in ex:
                c |= {"estimated_cost_usd": ex["estimated_cost_usd"], "available_for_test_usd": ex["available_for_test_usd"],
                      "fits_budget": ex["fits_budget"]}
            if ex and ex.get("result_date") is not None:
                c["fits_deadline"] = ex.get("fits_deadline")
        cmps.append(c)
    out["comparisons"] = cmps
    refs, seen = [], set()
    for e in out.get("evidence_refs", []):
        sid = e.get("source_id")
        if sid in visible and sid not in seen and not any(r.check_id == f"claims.unsupported_number.evidence[{out['evidence_refs'].index(e)}].detail" for r in results):
            refs.append({"source_id": sid, "detail": e.get("detail", "")}); seen.add(sid)
    for sid, detail in core_refs(ev, plan, model):
        if sid not in seen:
            refs.append({"source_id": sid, "detail": detail}); seen.add(sid)
    row = {"case_id": req.case_id, "allocations_json": allocation_rows(plan), "unallocated_budget_usd": num_out(plan.unallocated),
           "decision_metrics_json": [metric_row(req, m) for m in model.metrics.values()],
           "creative_recommendations_json": out["creative_recommendations"], "comparisons_json": out["comparisons"],
           "evidence_refs_json": refs, "rationale": out["rationale"]}
    return row, results


def core_refs(ev: CaseEvidence, plan: Plan, model: CompiledModel) -> list[tuple[str, str]]:
    req = ev.request
    refs = [(req.case_id, f"Budget ${num_out(F(req.budget_usd))}; {req.secondary_metric} {req.secondary_operator} {num_out(F(req.secondary_limit_pct))}%; cutoff {req.as_of}.")]
    for a in plan.allocations:
        m = model.metrics.get((a["ad_id"], a["scope_id"]))
        sc = ev.scopes[a["scope_id"]]
        refs.append((a["scope_id"], f"Eligible {sc['region']} placement; scope cap {'none published' if sc['max_spend_usd'] is None else '$' + str(num_out(F(sc['max_spend_usd'])))}."))
        if m:
            for rid in m.outcome_report_ids:
                refs.append((rid, f"{a['ad_id']} {req.success_event} count used for the primary metric."))
            for rid in m.secondary_report_ids:
                refs.append((rid, f"{a['ad_id']} {req.secondary_metric} {m.numerator} of {m.denominator}."))
    for c in model.applied_caps:
        if c.get("limit_id") and any([a["ad_id"], a["scope_id"]] == c["pair"] for a in plan.allocations):
            refs.append((c["limit_id"], f"Ad limit ${c['max_spend_usd']} in force at the cutoff for {c['pair'][0]} in {c['pair'][1]}."))
    return refs
