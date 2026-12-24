"""Evidence-grounded synthesis + deterministic assembly of the output row.

Facts are typed rows {id, entity, statistic, value, unit, basis, sources}. The model writes narrative fields and
cites every number through a placeholder `{{F<n>}}`; code renders the exact value and records a CLAIM RECEIPT
(field, fact, entity, statistic, value, basis, sources). Checks:
  - no literal numbers in prose (except inside record ids and verbatim quotes of visible text),
  - placeholders must exist; sentences citing an entity-bound fact must name that entity (warn -> repair),
  - an evidence_ref detail may only cite facts whose sources include that evidence id (source binding),
  - visual creative claims require a media observation of that ad; timestamps must match recorded windows.
Code fills every computed field (allocations, metrics, test cost/feasibility). One targeted repair, then
deterministic replacement of anything still unsupported.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Optional

from campaign_agent.contracts import ValidationResult
from campaign_agent.evidence import CaseEvidence
from campaign_agent.llm import Message, Provider
from campaign_agent.media import fmt_ms
from campaign_agent.metrics import Assessment, F, compare, pair_metrics
from campaign_agent.optimize import Plan, relaxation_effects
from campaign_agent.output import allocation_rows, metric_row, num_out
from campaign_agent.spec import CompiledModel, DecisionSpec, effective_limit
from campaign_agent.trace import Tracer, llm_event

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


# ======================= fact table =======================
class Facts:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, statistic: str, value: Any, unit: str, basis: str, sources: list[str], **entity) -> str:
        if value is None:
            return ""
        fid = f"F{len(self.rows) + 1}"
        ent = {k: v for k, v in entity.items() if v is not None}
        self.rows.append({"id": fid, "entity": ent, "statistic": statistic, "value": _val(value), "unit": unit,
                          "display": display(value, unit), "basis": basis, "sources": [s for s in sources if s]})
        return fid

    def by_id(self) -> dict[str, dict]:
        return {r["id"]: r for r in self.rows}


def _val(v):
    if isinstance(v, Fraction):
        return num_out(v)
    return v


def display(v: Any, unit: str) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (Fraction, int, float)):
        x = num_out(F(v))                       # int when whole, else half-even 2 dp
        if isinstance(x, int):
            s = f"{x:,}"
        elif unit == "USD":
            s = f"{x:,.2f}"                     # $3.90, not $3.9
        else:
            s = f"{x:,.2f}".rstrip("0").rstrip(".")
        return {"USD": f"${s}", "percent": f"{s}%", "pp": f"{s} percentage points"}.get(unit, s)
    return str(v)


def arm_metrics(ev: CaseEvidence, spec: DecisionSpec) -> list[dict]:
    """Deterministic per-arm results (each delivery raw) for each visible completed comparison."""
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
                isolate = {k: v for k, v in assess.items() if k != d["delivery_id"]} | {
                    o["delivery_id"]: Assessment(o["delivery_id"], exclude_from_pooling=True)
                    for o in ev.deliveries.values() if o["delivery_id"] != d["delivery_id"]}
                m = pair_metrics(ev, d["ad_id"], d["scope_id"], assessments=isolate)
                per.append({"delivery_id": d["delivery_id"], "ad_id": d["ad_id"], "scope_id": d["scope_id"], "metric": m,
                            "excluded_by_assessment": bool(assess.get(d["delivery_id"]) and assess[d["delivery_id"]].exclude_from_pooling)})
            arms.append({"arm_id": arm, "deliveries": per, "assignment_method": members[0]["assignment_method"],
                         "changed_element": members[0]["changed_element"], "held_fixed": members[0]["held_fixed"]})
        out.append({"comparison_id": cid, "arms": arms})
    return out


def experiment_feasibility(spec: DecisionSpec, plan: Plan, ev: CaseEvidence) -> Optional[dict]:
    """Cash (published fits_budget) + timing/assignment feasibility from evidence-stated inputs only."""
    e = spec.experiment
    if e is None:
        return None
    out: dict[str, Any] = {"arms": e.arms, "available_for_test_usd": plan.unallocated}
    if e.per_arm_usd is not None:
        fees = F(e.one_time_fees_usd) if e.one_time_fees_usd else Fraction(0)
        cost = e.arms * F(e.per_arm_usd) + fees
        out |= {"per_arm_usd": F(e.per_arm_usd), "one_time_fees_usd": fees, "estimated_cost_usd": cost,
                "fits_budget": cost <= plan.unallocated, "shortfall_usd": max(Fraction(0), cost - plan.unallocated),
                "headroom_usd": max(Fraction(0), plan.unallocated - cost),   # what the client asks as "how much room is left above the test"
                "per_arm_affordable_usd": max(Fraction(0), plan.unallocated - fees) / e.arms}
    if e.min_units_per_arm is not None and e.available_units_per_arm is not None:
        out["units_feasible"] = e.min_units_per_arm <= e.available_units_per_arm
    delivery_days = e.delivery_days
    if delivery_days is None and e.min_units_per_arm and e.assignments_per_arm_per_day:
        delivery_days = math.ceil(e.min_units_per_arm / e.assignments_per_arm_per_day)
        out["delivery_days_derived"] = f"ceil({e.min_units_per_arm} / {e.assignments_per_arm_per_day})"
    start = max(ev.as_of, e.earliest_start_date or ev.as_of)
    out["start_date"] = start
    if delivery_days is not None:
        out["delivery_days"] = delivery_days
    if e.reporting_days is not None:
        out["reporting_days"] = e.reporting_days
    if delivery_days is not None and e.reporting_days is not None:   # start date is day zero
        out["earliest_result_date"] = (date.fromisoformat(start) + timedelta(days=delivery_days + e.reporting_days)).isoformat()
    if e.result_date:
        out["result_date"] = e.result_date
        if "earliest_result_date" in out:
            out["fits_deadline"] = out["earliest_result_date"] <= e.result_date and out.get("units_feasible", True)
        else:
            out["fits_deadline"] = None
            out["fits_deadline_note"] = "delivery/reporting duration not established by the evidence"
    return out


def record_ids(refs) -> list[str]:
    """Record ids a spec item cites (signed notes, quotes, reports): the real origin of values the spec carries."""
    return list(dict.fromkeys(r.source_id for r in refs if r.source_type == "record"))


def ev_window(ev: CaseEvidence, m) -> Optional[int]:
    """Secondary review window of a pair metric (None when it has no confirmed secondary)."""
    ws = {r["window_days"] for r in ev.secondary_reports if r["report_id"] in m.secondary_report_ids}
    return next(iter(ws)) if len(ws) == 1 else None


def build_facts(ev: CaseEvidence, spec: DecisionSpec, model: CompiledModel, plan: Plan, media_obs: dict, calc_receipts: list) -> tuple[Facts, dict]:
    req, f = ev.request, Facts()
    lim, op = F(req.secondary_limit_pct), req.secondary_operator
    cid = req.case_id
    f.add("budget_usd", F(req.budget_usd), "USD", "request", [cid], case=cid)
    f.add("secondary_limit_pct", lim, "percent", "request", [cid], case=cid, metric=req.secondary_metric, operator=op)
    f.add("as_of", req.as_of, "date", "request", [cid], case=cid)
    f.add("decision_deadline", req.decision_deadline, "date", "request", [cid], case=cid)
    if req.outcome_value_usd:
        f.add("outcome_value_usd", F(req.outcome_value_usd), "USD", "request", [cid], case=cid)
    if req.incentive_cost_usd:
        f.add("incentive_per_outcome_usd", F(req.incentive_cost_usd), "USD", "request", [cid], case=cid)
    # plan
    total = Fraction(0)
    for a in plan.allocations:
        total += a["amount"]
        in_force = effective_limit([x for x in ev.ad_limits if x["ad_id"] == a["ad_id"] and x["scope_id"] == a["scope_id"]], ev.as_of)
        # the amount rests on the scope and, where one is in force, the signed ad limit that bounds it
        f.add("allocation_usd", a["amount"], "USD", "plan", [a["scope_id"]] + ([in_force["limit_id"]] if in_force else []), ad_id=a["ad_id"], scope_id=a["scope_id"])
    f.add("allocated_total_usd", total, "USD", "plan", [cid], case=cid)
    f.add("unallocated_usd", plan.unallocated, "USD", "plan", [cid], case=cid)
    for sid, sc in ev.scopes.items():
        region = sc["region"]
        if sc["max_spend_usd"] is not None:
            f.add("scope_cap_usd", F(sc["max_spend_usd"]), "USD", "observed", [sid], scope_id=sid, region=region)
            used = sum((a["amount"] for a in plan.allocations if a["scope_id"] == sid), Fraction(0))
            if sc["eligible"] == 1:
                f.add("scope_room_after_plan_usd", F(sc["max_spend_usd"]) - used, "USD", "plan", [sid], scope_id=sid, region=region)
    for (a, s) in sorted({(l["ad_id"], l["scope_id"]) for l in ev.ad_limits}):
        l = effective_limit([x for x in ev.ad_limits if x["ad_id"] == a and x["scope_id"] == s], ev.as_of)
        if l is not None and l["max_spend_usd"] is not None:
            f.add("ad_limit_in_force_usd", F(l["max_spend_usd"]), "USD", "observed", [l["limit_id"]], ad_id=a, scope_id=s)
            used = sum((x["amount"] for x in plan.allocations if (x["ad_id"], x["scope_id"]) == (a, s)), Fraction(0))
            f.add("ad_limit_room_after_plan_usd", F(l["max_spend_usd"]) - used, "USD", "plan", [l["limit_id"]], ad_id=a, scope_id=s)
    booked = {b.id: [cid] + record_ids(b.sources) for b in spec.bookings}   # price and counts come from the signed quote, not the request
    for o in plan.selected_options:
        f.add("selected_option_price_usd", o["price"], "USD", "plan", booked.get(o["option_id"], [cid]), option_id=o["option_id"])
        if o.get("projected_outcomes") is not None:
            f.add("selected_option_projected_outcomes", o["projected_outcomes"], "count", "projected", booked.get(o["option_id"], [cid]), option_id=o["option_id"])
    for g in model.gate_log:
        if "option" in g and g.get("projected_outcomes") is not None:
            f.add("option_projected_outcomes", g["projected_outcomes"], "count", "projected", booked.get(g["option"], [cid]), option_id=g["option"])
            if g.get("projected_net") is not None:
                f.add("option_projected_net_usd", F(g["projected_net"]), "USD", "projected", booked.get(g["option"], [cid]), option_id=g["option"])
    # per-pair metrics (+ derived)
    for (a, s), m in model.metrics.items():
        region = ev.scopes[s]["region"]
        ent = dict(ad_id=a, scope_id=s, region=region)
        dsrc, osrc, ssrc = m.delivery_ids, m.outcome_report_ids, m.secondary_report_ids
        f.add("spend_usd", m.spend, "USD", "observed", dsrc, **ent)
        f.add("qualifying_outcomes", m.outcomes, "count", "observed", osrc, event=req.success_event, **ent)
        if m.primary_value is not None:
            f.add(req.objective, m.primary_value, "count" if req.objective == "max_confirmed_outcomes" else "USD", "observed", dsrc + osrc, **ent)
        if m.outcomes:
            f.add("outcomes_per_100_usd", Fraction(m.outcomes * 100) / m.spend, "per_100_usd", "derived", dsrc + osrc, **ent)
            if req.objective != "cost_per_outcome":
                f.add("cost_per_outcome", m.spend / m.outcomes, "USD", "derived", dsrc + osrc, **ent)
        if req.objective == "net_value" and m.primary_value is not None and m.spend:
            f.add("net_value_per_usd", m.primary_value / m.spend, "USD", "derived", dsrc + osrc, **ent)
        if m.secondary_pct is not None:
            f.add("secondary_rate_pct", m.secondary_pct, "percent", "observed", ssrc, metric=req.secondary_metric, **ent)
            f.add("secondary_numerator", m.numerator, "count", "observed", ssrc, metric=req.secondary_metric, **ent)
            f.add("secondary_denominator", m.denominator, "count", "observed", ssrc, metric=req.secondary_metric, **ent)
            f.add("secondary_complement_pct", 100 - m.secondary_pct, "percent", "derived", ssrc, metric=req.secondary_metric, **ent)
            margin = (lim - m.secondary_pct) if op == "<=" else (m.secondary_pct - lim)
            f.add("secondary_margin_to_limit_pp", margin, "pp", "derived", ssrc + [cid], metric=req.secondary_metric, **ent)
            if m.denominator:
                bound = m.denominator * lim / 100
                f.add("secondary_max_numerator_within_limit" if op == "<=" else "secondary_min_numerator_for_limit",
                      math.floor(bound) if op == "<=" else math.ceil(bound), "count", "derived", ssrc + [cid], metric=req.secondary_metric, **ent)
                f.add("secondary_rate_if_numerator_plus_1_pct", Fraction((m.numerator + 1) * 100, m.denominator), "percent", "derived", ssrc,
                      metric=req.secondary_metric, **ent)
                if m.numerator:
                    f.add("secondary_rate_if_numerator_minus_1_pct", Fraction((m.numerator - 1) * 100, m.denominator), "percent", "derived",
                          ssrc, metric=req.secondary_metric, **ent)
        if m.bound:
            bd, mk = m.bound, dict(metric=req.secondary_metric)
            f.add("bound_known_count", bd["known"], "count", "derived", ssrc + [cid], **mk, **ent)
            f.add("bound_max_additional_count", bd["max_add"], "count", "derived", ssrc + [cid], **mk, **ent)
            f.add("bound_denominator", bd["den"], "count", "observed", ssrc, **mk, **ent)
            f.add("bound_low_rate_pct", bd["low_pct"], "percent", "derived", ssrc + [cid], **mk, **ent)
            f.add("bound_high_rate_pct", bd["high_pct"], "percent", "derived", ssrc + [cid], **mk, **ent)
            f.add("bound_clears_limit", bool(m.bound_clears), "bool", "derived", ssrc + [cid], **mk, **ent)
            room = math.floor(bd["den"] * lim / 100) - bd["known"] if op == "<=" else None
            if room is not None and room >= 0:
                f.add("bound_additional_tolerable_count", room, "count", "derived", ssrc + [cid], **mk, **ent)
        for d in m.pending_settles_on:   # cite only the report(s) that actually settle on that date
            owners = [r["report_id"] for r in ev.outcome_reports + ev.secondary_reports
                      if r["report_id"] in ssrc + osrc and r.get("settles_on") == d]
            f.add("pending_report_settles_on", d, "date", "schedule", owners or ssrc + osrc, **ent)
    # funnel, ineligible, peer
    for r in ev.outcome_reports:
        d = ev.deliveries[r["delivery_id"]]
        ent = dict(ad_id=d["ad_id"], scope_id=d["scope_id"], region=ev.scopes[d["scope_id"]]["region"], delivery_id=d["delivery_id"])
        elig = ev.scopes[d["scope_id"]]["eligible"] == 1
        if r["stage"] == "funnel" and r["count"] is not None:
            f.add("funnel_count", r["count"], "count", "observed", [r["report_id"]], event=r["event"], stage="funnel", **ent)
        elif not elig and r["count"] is not None and r["event"] == req.success_event:
            f.add("qualifying_outcomes_ineligible_scope", r["count"], "count", "observed", [r["report_id"]], event=r["event"], **ent)
    for r in ev.secondary_reports:
        d = ev.deliveries[r["delivery_id"]]
        if ev.scopes[d["scope_id"]]["eligible"] != 1 and r["numerator"] is not None and r["denominator"]:
            f.add("secondary_rate_pct_ineligible_scope", Fraction(r["numerator"] * 100, r["denominator"]), "percent", "observed",
                  [r["report_id"]], ad_id=d["ad_id"], scope_id=d["scope_id"], metric=r["metric"])
    for d in ev.deliveries.values():
        if ev.scopes[d["scope_id"]]["eligible"] != 1:
            f.add("spend_usd_ineligible_scope", F(d["spend_usd"]), "USD", "observed", [d["delivery_id"]], ad_id=d["ad_id"],
                  scope_id=d["scope_id"], delivery_id=d["delivery_id"])
    for did, d in ev.peer["deliveries"].items():
        f.add("peer_spend_usd", F(d["spend_usd"]), "USD", "observed", [did], ad_id=d["ad_id"], delivery_id=did, peer=True)
    for r in ev.peer["outcome_reports"]:
        if r["count"] is not None:
            f.add("peer_count", r["count"], "count", "observed", [r["report_id"]], delivery_id=r["delivery_id"], event=r["event"], peer=True)
    # comparisons: one fact set per ARM, pooled over its compatible deliveries (distinct deliveries, never snapshots)
    comps = arm_metrics(ev, spec)
    for c in comps:
        arm_out = {}
        for arm in c["arms"]:
            ms = [x for x in arm["deliveries"] if "metric" in x]
            use = [x for x in ms if not x["excluded_by_assessment"]]
            if len(ms) > len(use):   # refill/biased deliveries are excluded from the pooled arm and reported on their own
                f.add("arm_deliveries_excluded", len(ms) - len(use), "count", "derived", [x["delivery_id"] for x in ms if x not in use],
                      comparison_id=c["comparison_id"], arm_id=arm["arm_id"])
            if not use:
                continue
            ids = [x["delivery_id"] for x in use]
            ents = {x["ad_id"] for x in use}, {x["scope_id"] for x in use}
            ent = dict(comparison_id=c["comparison_id"], arm_id=arm["arm_id"], ad_id=sorted(ents[0])[0] if len(ents[0]) == 1 else None,
                       scope_id=sorted(ents[1])[0] if len(ents[1]) == 1 else None,
                       delivery_id=ids[0] if len(ids) == 1 else None, deliveries=",".join(ids) if len(ids) > 1 else None)
            outs = [x["metric"].outcomes for x in use]
            secs = [x["metric"] for x in use]
            windows = {w for x in use for w in [ev_window(ev, x["metric"])]}
            confirmed = all(m.primary_status == "confirmed" for m in (x["metric"] for x in use))
            sec_ok = all(m.secondary_status == "confirmed" for m in secs) and len(windows) == 1
            # an outcome count rests on outcome reports, a secondary rate on secondary reports: never cite one for the other
            src = ids + [r for m in secs for r in m.outcome_report_ids]
            src_sec = ids + [r for m in secs for r in m.secondary_report_ids]
            spend = sum((m.spend for m in secs), Fraction(0))
            n = sum(outs) if confirmed and all(o is not None for o in outs) else None
            f.add("arm_spend_usd", spend, "USD", "observed", src, **ent)
            f.add("arm_qualifying_outcomes", n, "count", "observed", src, **ent)
            if n:
                f.add("arm_cost_per_outcome", spend / n, "USD", "derived", src, **ent)
            if sec_ok:
                num, den = sum(m.numerator for m in secs), sum(m.denominator for m in secs)
                pct = Fraction(num * 100, den) if den else None
                f.add("arm_secondary_rate_pct", pct, "percent", "observed", src_sec, **ent)
                f.add("arm_secondary_numerator", num, "count", "observed", src_sec, **ent)
                f.add("arm_secondary_denominator", den, "count", "observed", src_sec, **ent)
                if pct is not None:
                    f.add("arm_meets_limit", compare(pct, op, lim), "bool", "derived", src_sec + [cid], **ent)
            if len(use) > 1:   # also keep the per-delivery breakdown (auditable pooling)
                for x in use:
                    m = x["metric"]
                    e2 = dict(comparison_id=c["comparison_id"], arm_id=arm["arm_id"], ad_id=x["ad_id"], scope_id=x["scope_id"], delivery_id=x["delivery_id"])
                    s2 = [x["delivery_id"]] + m.outcome_report_ids
                    s2_sec = [x["delivery_id"]] + m.secondary_report_ids
                    f.add("arm_delivery_spend_usd", m.spend, "USD", "observed", s2, **e2)
                    f.add("arm_delivery_qualifying_outcomes", m.outcomes, "count", "observed", s2, **e2)
                    f.add("arm_delivery_secondary_rate_pct", m.secondary_pct, "percent", "observed", s2_sec, **e2)
            if n is not None:
                arm_out[arm["arm_id"]] = (n, spend)
        if len(arm_out) == 2:
            (a1, (o1, s1)), (a2, (o2, s2)) = sorted(arm_out.items())
            if s1 == s2:
                f.add("arm_outcome_difference_equal_spend", o1 - o2, "count", "derived", [c["comparison_id"]], comparison_id=c["comparison_id"],
                      arms=f"{a1}-{a2}")
                if o2:
                    f.add("arm_outcome_lift_pct", Fraction((o1 - o2) * 100, o2), "percent", "derived", [c["comparison_id"]],
                          comparison_id=c["comparison_id"], arms=f"{a1} vs {a2}")
    # segments
    for sg in ev.video_segments:
        d = ev.deliveries.get(sg["delivery_id"], {})
        ent = dict(segment_id=sg["segment_report_id"], delivery_id=sg["delivery_id"], ad_id=d.get("ad_id"))
        src = [sg["segment_report_id"]]
        f.add("segment_window", f"{fmt_ms(sg['segment_start_ms'])}–{fmt_ms(sg['segment_end_ms'])}", "window", "observed", src, **ent)
        f.add("segment_playbacks_at_start", sg["playbacks_at_start"], "count", "observed", src, **ent)
        f.add("segment_playbacks_at_end", sg["playbacks_at_end"], "count", "observed", src, **ent)
        f.add("segment_cta_clicks", sg["cta_clicks"], "count", "observed", src, **ent)
        if sg["playbacks_at_start"]:
            f.add("segment_cta_per_100_playbacks", Fraction(sg["cta_clicks"] * 100, sg["playbacks_at_start"]), "per_100", "derived", src, **ent)
            f.add("segment_retention_pct", Fraction(sg["playbacks_at_end"] * 100, sg["playbacks_at_start"]), "percent", "derived", src, **ent)
    # media observations
    for oid, o in media_obs.items():
        for fr in o.get("frames", []):
            if "decoded_ms" in fr:
                f.add("observed_frame_time", fmt_ms(fr["decoded_ms"]), "timestamp", "observed", [oid], ad_id=o.get("ad_id"),
                      delivery_id=o.get("delivery_id"), frame=fr["index"])
        if o.get("window_label"):
            f.add("observed_window", o["window_label"], "window", "observed", [oid], ad_id=o.get("ad_id"), delivery_id=o.get("delivery_id"))
    # experiment
    ex = experiment_feasibility(spec, plan, ev)
    if ex:
        src = [cid] + record_ids(spec.experiment.sources)   # price, fee, slot and review days come from the signed note
        for k, v in ex.items():
            if k in ("arms", "delivery_days", "reporting_days"):
                f.add(f"test_{k}", v, "count", "derived", src, case=cid)
            elif isinstance(v, (Fraction, int)) and not isinstance(v, bool):
                f.add(f"test_{k}", v, "USD", "derived", src, case=cid)
            elif isinstance(v, bool):
                f.add(f"test_{k}", v, "bool", "derived", src, case=cid)
            elif k.endswith("date"):
                f.add(f"test_{k}", v, "date", "derived", src, case=cid)
    for rc in calc_receipts:
        summ = rc.get("summary") or ""
        try:
            res = json.loads(summ).get("result")
        except (ValueError, AttributeError):
            res = None
        if isinstance(res, dict) and "value" in res and res["value"] is not None:
            f.add(f"calc:{json.loads(summ).get('calculator')}", res["value"], res.get("unit", ""), "derived", ["calc"], calc=json.dumps(json.loads(summ).get("args")))
    context = {
        "question": req.question, "objective": req.objective, "success_event": req.success_event, "secondary_metric": req.secondary_metric,
        "objective_ordering": spec.objective.ordering, "plan_status": plan.status, "binding_constraints": plan.binding,
        "relaxing_one_limit_changes_plan": relaxation_effects(model, plan) if plan.status == "optimal" else {},
        "scopes": [{k: s[k] for k in ("scope_id", "region", "audience", "eligible", "language")} for s in ev.scopes.values()],
        "ads": [{k: a[k] for k in ("ad_id", "ad_source", "brand", "cta", "ad_copy", "media_path")} for a in ev.ads.values()],
        "ad_limit_reasons": [{"limit_id": l["limit_id"], "ad_id": l["ad_id"], "scope_id": l["scope_id"], "reason": l["reason"],
                              "in_force_at_cutoff": l["effective_on"] <= ev.as_of} for l in ev.ad_limits],
        "comparison_designs": [{"comparison_id": c["comparison_id"], "arms": [{"arm_id": a["arm_id"], "deliveries": [x["delivery_id"] for x in a["deliveries"]],
                                 "assignment_method": a["assignment_method"], "changed_element": a["changed_element"], "held_fixed": a["held_fixed"]}
                                for a in c["arms"]]} for c in comps],
        "gates": [{"subject": g.get("pair") or g.get("option"), "fundable": g["fundable"], "why": g["why"]} for g in model.gate_log],
        "blocked_or_unresolved": model.blocked, "capacity_receipts": model.capacity_receipts,
        "media_observations": [{k: o.get(k) for k in ("observation_id", "ad_id", "delivery_id", "window_label", "basis", "purpose",
                                                       "observation_text", "features", "visible_text", "uncertainty")} for o in media_obs.values()],
        "deliverables": [d.model_dump(include={"id", "kind", "description"}) for d in spec.deliverables],
        "obligations": [o.model_dump(include={"id", "summary", "kind", "resolution", "reason"}) for o in spec.obligations],
        "experiment_requested": spec.experiment is not None, "assumptions": spec.assumptions,
    }
    return f, context


# ======================= claims =======================
PLACEHOLDER = re.compile(r"\{\{\s*(F\d+)\s*\}\}")
ID_TOKEN = re.compile(r"\b[a-z]+(?:-[a-z]+)*_\d+\b|\bmedia-obs:[0-9a-f]+(?:#\w+)?\b")
QUOTED = re.compile(r"\"[^\"]+\"|“[^”]+”|‘[^’]+’|'[^']{3,}'")
NUMBER = re.compile(r"(?<![\w])\$?\d[\d,]*(?:\.\d+)?%?")
# unit phrases and observation frame references ("frames 3-5", "image #2") are identifiers, not numeric claims
UNIT_PHRASE = re.compile(r"\bper \$?100\b|\b100 (?:playbacks|starts|views|impressions)\b|"
                         r"\b(?:frames?|images?) #?\d+(?:\s*(?:[-–,]|and|to)\s*#?\d+)*", re.I)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("’", "'").replace("“", '"').replace("”", '"')).strip().lower()


def literal_numbers(text: str, corpus: str, known_ids: Iterable[str] = ()) -> list[str]:
    """Digits in prose that are not placeholders, record ids (incl. the spec's own option ids), unit phrases, or verbatim quotes of visible text."""
    t = PLACEHOLDER.sub(" ", text or "")
    for k in sorted(set(known_ids), key=len, reverse=True):   # e.g. booking option "dallas-ad-28": an identifier, not a count
        t = re.sub(rf"(?<![\w-]){re.escape(k)}(?![\w-])", " ", t, flags=re.I)
    t = ID_TOKEN.sub(" ", t)
    t = UNIT_PHRASE.sub(" ", t)
    for q in QUOTED.findall(t):
        if _norm(q.strip("\"'“”‘’")) in corpus:
            t = t.replace(q, " ")
    return NUMBER.findall(t)


def render(text: str, facts: dict[str, dict], field: str, receipts: list) -> tuple[str, list[str]]:
    missing = []

    def sub(m):
        fid = m.group(1)
        fact = facts.get(fid)
        if fact is None:
            missing.append(fid)
            return m.group(0)
        receipts.append({"field": field, "fact_id": fid, "entity": fact["entity"], "statistic": fact["statistic"],
                         "value": fact["value"], "unit": fact["unit"], "basis": fact["basis"], "sources": fact["sources"]})
        return fact["display"]
    return PLACEHOLDER.sub(sub, text or ""), missing


def entity_mentions(fact: dict, sentence: str, ev: CaseEvidence, option_ads: Optional[dict[str, list[str]]] = None) -> bool:
    ent = fact["entity"]
    keys = [ent.get(k) for k in ("ad_id", "scope_id", "delivery_id", "comparison_id", "arm_id", "segment_id", "option_id") if ent.get(k)]
    if not keys:
        return True
    names = list(keys)
    names += (option_ads or {}).get(ent.get("option_id"), [])   # an option is also named by the ads it books
    if ent.get("region"):
        names.append(ent["region"])
    if ent.get("scope_id") in ev.scopes:
        names.append(ev.scopes[ent["scope_id"]]["region"])
    if ent.get("ad_id") in ev.ads:
        names.append(ev.ads[ent["ad_id"]]["brand"]) if ev.ads[ent["ad_id"]]["ad_source"] == "peer" else None
    s = sentence.lower()
    return any(n and n.lower() in s for n in names) or bool(ent.get("arm_id") and "arm" in s)


SENT = re.compile(r"[^.;!?]+[.;!?]?")


def dedupe_proposals(comparisons: list[dict]) -> list[dict]:
    """The same proposed test (same arms) written twice keeps the more complete entry, in the position of the first."""
    best: dict[tuple, int] = {}
    out: list[dict] = []
    fill = lambda c: sum(bool(c.get(k)) for k in ("decision_rule", "varied", "held_fixed", "finding"))
    for c in comparisons:
        if c.get("status") != "proposed":
            out.append(c)
            continue
        key = tuple(c.get("arms") or [])
        if key in best:
            if fill(c) > fill(out[best[key]]):
                out[best[key]] = c
            continue
        best[key] = len(out)
        out.append(c)
    return out


def check_fields(out: dict, facts: dict[str, dict], ev: CaseEvidence, corpus: str,
                 option_ads: Optional[dict[str, list[str]]] = None) -> dict[str, list[str]]:
    issues: dict[str, list[str]] = {}
    known_ids = list(option_ads or {})
    for fname, text, ref_sid in text_fields(out):
        probs = []
        # creative `reference` holds a timestamp / copy line / image detail: validated by visual_grounding instead
        lit = [] if fname.endswith(".reference") else literal_numbers(text, corpus, known_ids)
        if lit:
            probs.append(f"literal numbers {lit} (cite facts with {{{{F<n>}}}})")
        for fid in PLACEHOLDER.findall(text or ""):
            if fid not in facts:
                probs.append(f"unknown fact {fid}")
        if ref_sid is not None:   # evidence ref: facts must be sourced from that record
            for fid in PLACEHOLDER.findall(text or ""):
                fa = facts.get(fid)
                if fa and ref_sid not in fa["sources"]:
                    probs.append(f"source_binding: {fid} ({fa['statistic']}) is not supported by {ref_sid} (sources {fa['sources']})")
        else:
            for sent in SENT.findall(text or ""):
                for fid in PLACEHOLDER.findall(sent):
                    fa = facts.get(fid)
                    if fa and not entity_mentions(fa, PLACEHOLDER.sub(lambda m: "", sent), ev, option_ads):
                        probs.append(f"entity_binding: {fid} ({fa['statistic']} of {fa['entity']}) used in a sentence that does not name that entity")
        if probs:
            issues[fname] = probs
    for i, c in enumerate(out.get("comparisons", [])):
        if c.get("status") == "proposed":
            gaps = [k for k in ("decision_rule", "varied", "held_fixed") if not c.get(k)]
            if gaps:
                issues.setdefault(f"comparison[{i}].decision_rule", []).append(f"proposed test lacks {', '.join(gaps)}")
    return issues


def missing_deliverables(spec: DecisionSpec, out: dict, ev: CaseEvidence) -> list[str]:
    """Spec deliverables whose required output structure is absent from the synthesis."""
    cmps, recs = out.get("comparisons", []), out.get("creative_recommendations", [])
    need = {"test_proposal": any(c.get("status") == "proposed" for c in cmps),
            "comparison_analysis": any(c.get("status") == "analyzed" for c in cmps) or not ev.ab_tests,
            "creative_edit": bool(recs), "creative_brief": bool(recs)}
    return [f"{d.id} ({d.kind}): {d.description[:120]}" for d in spec.deliverables if need.get(d.kind) is False]


def text_fields(out: dict) -> list[tuple[str, str, Optional[str]]]:
    fields = [("rationale", out.get("rationale", ""), None)]
    for i, c in enumerate(out.get("creative_recommendations", [])):
        fields += [(f"creative[{i}].{k}", str(c.get(k) or ""), None) for k in ("proposed_change", "reason", "reference")]
    for i, c in enumerate(out.get("comparisons", [])):
        fields += [(f"comparison[{i}].{k}", str(c.get(k) or ""), None) for k in ("finding", "decision_rule")]
    for i, e in enumerate(out.get("evidence_refs", [])):
        fields.append((f"evidence[{i}].detail", e.get("detail", ""), e.get("source_id")))
    return fields


TIMESTAMP = re.compile(r"\b(\d{1,2}):(\d{2}(?:\.\d)?)\b")


def visual_grounding(rec: dict, ev: CaseEvidence, media_obs: dict, corpus_copy: str) -> tuple[bool, list[str], str]:
    """(ok, observation_ids, reason) for one creative recommendation."""
    ad = rec.get("ad_variant_id")
    ref = rec.get("reference") or ""
    obs_ids = [k for k, o in media_obs.items() if o.get("ad_id") == ad and o.get("observation_status") == "ok"]
    if ad is None:
        return True, [], "new idea (no base variant)"
    if ad not in ev.ads:
        return False, [], f"unknown ad {ad}"
    if not (ev.ads[ad]["media_path"] or "").strip():
        return True, [], "text-only ad: copy-grounded"
    if ref and _norm(ref.strip("\"'“”")) in corpus_copy:
        return True, obs_ids, "verbatim copy line"
    ts = [(int(m.group(1)) * 60 + float(m.group(2))) * 1000 for m in TIMESTAMP.finditer(ref)]
    if ts:
        windows = [(s["segment_start_ms"], s["segment_end_ms"]) for s in ev.video_segments
                   if ev.deliveries.get(s["delivery_id"], {}).get("ad_id") == ad]
        windows += [tuple(o["requested_window_ms"]) for o in media_obs.values() if o.get("ad_id") == ad and o.get("requested_window_ms")]
        if any(not any(w[0] - 100 <= t <= w[1] + 100 for w in windows) for t in ts):
            return False, obs_ids, "timestamp outside recorded segment/observed windows"
    if not obs_ids:
        return False, [], "visual claim about a media ad without a media observation"
    return True, obs_ids, "media observation"


# ======================= assembly =======================
def deterministic_rationale(ev: CaseEvidence, plan: Plan, facts: Facts) -> str:
    byk = {(r["statistic"], r["entity"].get("ad_id"), r["entity"].get("scope_id")): r["id"] for r in facts.rows}
    parts = []
    for a in plan.allocations:
        fid = byk.get(("allocation_usd", a["ad_id"], a["scope_id"]))
        cpo = byk.get((ev.request.objective, a["ad_id"], a["scope_id"]))
        parts.append(f"{a['ad_id']} in {ev.scopes[a['scope_id']]['region']} gets {{{{{fid}}}}}" + (f" ({ev.request.objective.replace('_', ' ')} {{{{{cpo}}}}})" if cpo else ""))
    s = ("Fund " + "; ".join(parts) + ", the placements with confirmed evidence that meet every applicable limit.") if parts else \
        "No placement has confirmed qualifying evidence that meets every applicable limit at the cutoff."
    un = byk.get(("unallocated_usd", None, None))
    if plan.unallocated and un:
        s += f" {{{{{un}}}}} stays unallocated because the remaining placements are capped, pending, failing a limit, or blocked."
    return s


def synthesize(ev: CaseEvidence, spec: DecisionSpec, model: CompiledModel, plan: Plan, media_obs: dict, calc_receipts: list,
               provider: Optional[Provider], tracer: Tracer) -> tuple[dict, list[ValidationResult], list[dict]]:
    req, results = ev.request, []
    facts, context = build_facts(ev, spec, model, plan, media_obs, calc_receipts)
    fmap = facts.by_id()
    corpus = _norm(" ".join([req.question] + [a["ad_copy"] or "" for a in ev.ads.values()] + [l["reason"] for l in ev.ad_limits]
                            + [r[k] for r in ev.ab_tests for k in ("changed_element", "held_fixed")]
                            + [str(o.get("observation_text", "")) + " " + " ".join(o.get("visible_text") or []) for o in media_obs.values()]))
    corpus_copy = _norm(" ".join(a["ad_copy"] or "" for a in ev.ads.values()))
    option_ads = {c.option_id: sorted({p["ad_id"] for p in c.components}) for c in model.candidates if c.kind == "booking" and c.option_id}
    visible = set(ev.records()) | set(media_obs) | {req.case_id, req.campaign_id}
    out: dict = {"creative_recommendations": [], "comparisons": [], "evidence_refs": [], "rationale": ""}
    issues: dict[str, list[str]] = {}
    if provider is not None:
        system = (PROMPTS / "synthesize.md").read_text(encoding="utf-8")
        table = "\n".join(f"{r['id']} | {json.dumps(r['entity'], ensure_ascii=False)} | {r['statistic']} | {r['display']} | {r['basis']} | "
                          f"{','.join(r['sources'])}" for r in facts.rows)
        convo = [Message("FACT TABLE (id | entity | statistic | value | basis | sources):\n" + table
                         + "\n\nCONTEXT (non-numeric):\n" + json.dumps(context, ensure_ascii=False, default=str))]
        max_attempts = 1 if bool(getattr(provider, "single_pass_synthesis", False)) else 2
        for attempt in range(max_attempts):
            res = provider.complete(system, convo, SYNTH_SCHEMA, role="synthesize" if attempt == 0 else "repair", case_id=req.case_id)
            tracer.emit("llm_call", llm_event(provider, res, role="synthesize" if attempt == 0 else "repair", attempt=attempt))
            if res.status != "ok":
                break
            out = res.data
            out["comparisons"] = dedupe_proposals(out.get("comparisons", []))
            issues = check_fields(out, fmap, ev, corpus, option_ads)
            inspected = sorted({o["ad_id"] for o in media_obs.values() if o.get("observation_status") == "ok"})
            for i, c in enumerate(out.get("creative_recommendations", [])):
                ok, _, why = visual_grounding(c, ev, media_obs, corpus_copy)
                if not ok:   # name what IS inspected so the single repair pass can act on it
                    issues.setdefault(f"creative[{i}].reference", []).append(
                        f"visual grounding: {why} (ad {c.get('ad_variant_id')}; ads with a media observation: {inspected}; "
                        "cite a detail of one of those, a verbatim copy line, or omit the reference)")
            bad_ids = [e.get("source_id") for e in out.get("evidence_refs", []) if e.get("source_id") not in visible]
            bad_cmp = [c.get("comparison_id") for c in out.get("comparisons", []) if c.get("status") == "analyzed"
                       and c.get("comparison_id") not in {r["comparison_id"] for r in ev.ab_tests}]
            if (miss := missing_deliverables(spec, out, ev)):
                issues["deliverables"] = [f"requested deliverable missing: {m}" for m in miss]
            shape = {k: (len(v) if isinstance(v, (list, str)) else None) for k, v in out.items()}   # what the model actually returned
            tracer.emit("synthesis", {"attempt": attempt, "reply_shape": shape, "issues": issues, "unknown_ids": bad_ids, "unrecorded_comparisons": bad_cmp})
            actionable = any(any(not p.startswith(("entity_binding", "source_binding")) for p in values)
                             for values in issues.values())
            if not actionable and not bad_ids and not bad_cmp:
                break
            if attempt == 0:
                tracer.emit("repair", {"attempt": 1, "reasons": list(issues) + [f"id:{i}" for i in bad_ids] + [f"cmp:{c}" for c in bad_cmp]})
                convo += [Message("Your reply: " + json.dumps(out, ensure_ascii=False)),
                          Message("Fix these problems and return the corrected full reply:\n" + json.dumps(issues, ensure_ascii=False)
                                  + f"\nUnknown evidence ids: {bad_ids}. Analyzed entries without a recorded comparison: {bad_cmp}.")]
    # ---- deterministic enforcement and rendering ----
    receipts: list[dict] = []
    if provider is not None:   # re-check on the final reply: a still-missing deliverable is reported, never fabricated
        miss = missing_deliverables(spec, out, ev)
        issues.pop("deliverables", None)
        if miss:
            issues["deliverables"] = [f"requested deliverable missing: {m}" for m in miss]
    # soft: entity binding (heuristic) and evidence-detail source binding (the detail is dropped and replaced by deterministic refs)
    hard = {k: v for k, v in issues.items() if any(not p.startswith(("entity_binding", "source_binding")) for p in v)}
    dropped_refs = {k for k, v in issues.items() if k.startswith("evidence[") and any(p.startswith("source_binding") for p in v)}
    for k, v in issues.items():
        sev, st = ("high", "fail") if k in hard else ("medium", "warn")
        results.append(ValidationResult(check_id=f"claims.{k}", severity=sev, status=st, message="; ".join(v)[:600]))
    rat = out.get("rationale") or ""
    if "rationale" in hard or not rat:
        rat = deterministic_rationale(ev, plan, facts)
    rationale, _ = render(rat, fmap, "rationale", receipts)
    recs, moved_sources = [], []
    for i, c in enumerate(out.get("creative_recommendations", [])):
        c = dict(c)
        if f"creative[{i}].reason" in hard and not any(k in hard for k in (f"creative[{i}].proposed_change", f"creative[{i}].reference")):
            c.pop("reason", None)   # optional field: drop it alone, keep the requested recommendation
        elif any(k.startswith(f"creative[{i}].") for k in hard):
            continue
        ok, obs_ids, why = visual_grounding(c, ev, media_obs, corpus_copy)
        for k in ("proposed_change", "reason", "reference"):
            if c.get(k):   # receipts address the emitted position: dropped items compact the list
                c[k], _ = render(c[k], fmap, f"creative[{len(recs)}].{k}", receipts)
        if obs_ids:
            c["media_observation_ids"] = obs_ids
        if c.get("source_id") and c["source_id"] not in visible:
            c.pop("source_id")
        if c.get("source_id") and c.get("ad_variant_id") and not source_owned_by(c["source_id"], c["ad_variant_id"], ev, media_obs):
            moved_sources.append((c.pop("source_id"), f"Inspiration for the {c['ad_variant_id']} recommendation ({c.get('element', '')})."))
        recs.append(c)
    cmps = []
    cmp_ids = {r["comparison_id"]: {r2["arm_id"] for r2 in ev.ab_tests if r2["comparison_id"] == r["comparison_id"]} for r in ev.ab_tests}
    ex = experiment_feasibility(spec, plan, ev)
    for i, c in enumerate(out.get("comparisons", [])):
        if any(k.startswith(f"comparison[{i}].") for k in hard):
            continue
        mark = len(receipts)   # a dropped comparison must not leave receipts that point at the next one's position
        c = dict(c)
        for field in ("varied", "held_fixed"):
            c[field] = [render(value, fmap, f"comparison[{len(cmps)}].{field}[{index}]", receipts)[0]
                        for index, value in enumerate(c.get(field, []))]
        if c["status"] == "proposed":
            c["arms"] = [render(value, fmap, f"comparison[{len(cmps)}].arms[{index}]", receipts)[0]
                         for index, value in enumerate(c.get("arms", []))]
        if c["status"] == "analyzed":
            if c.get("comparison_id") not in cmp_ids or not set(c.get("arms", [])) <= cmp_ids[c["comparison_id"]]:
                results.append(ValidationResult(check_id=f"claims.comparison_id.{i}", severity="high", status="fail",
                                                message=f"unknown comparison/arms {c.get('comparison_id')} {c.get('arms')}"))
                del receipts[mark:]
                continue
        else:
            c["comparison_id"] = None
            for k in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline"):
                c.pop(k, None)
            if ex and "estimated_cost_usd" in ex:
                c |= {"estimated_cost_usd": num_out(ex["estimated_cost_usd"]), "available_for_test_usd": num_out(ex["available_for_test_usd"]),
                      "fits_budget": ex["fits_budget"]}
            if ex and ex.get("result_date") is not None:
                c["fits_deadline"] = ex.get("fits_deadline")
                for k in ("earliest_result_date", "start_date", "delivery_days", "reporting_days", "units_feasible"):
                    if k in ex:
                        c[k] = ex[k]
        for k in ("finding", "decision_rule"):
            if c.get(k):
                c[k], _ = render(c[k], fmap, f"comparison[{len(cmps)}].{k}", receipts)
        cmps.append(c)
    refs, seen = [], set()
    for i, e in enumerate(out.get("evidence_refs", [])):
        sid = e.get("source_id")
        if sid in visible and sid not in seen and f"evidence[{i}].detail" not in hard and f"evidence[{i}].detail" not in dropped_refs:
            d, _ = render(e.get("detail", ""), fmap, f"evidence[{len(refs)}].detail", receipts)
            refs.append({"source_id": sid, "detail": d}); seen.add(sid)
    for sid, detail in moved_sources:
        if sid not in seen:
            refs.append({"source_id": sid, "detail": detail}); seen.add(sid)
    for sid, detail in core_refs(ev, plan, model, facts):
        if sid not in seen:
            d, _ = render(detail, fmap, "evidence.core", receipts)
            refs.append({"source_id": sid, "detail": d}); seen.add(sid)
    for oid in media_obs:
        if oid not in seen and media_obs[oid].get("observation_status") == "ok":
            o = media_obs[oid]
            refs.append({"source_id": oid, "detail": f"Frames of {o['ad_id']} {o.get('window_label') or ''} ({o.get('basis')}): "
                                                     f"{(o.get('observation_text') or '')[:200]}".strip()})
            seen.add(oid)
    row = {"case_id": req.case_id, "allocations_json": allocation_rows(plan), "unallocated_budget_usd": num_out(plan.unallocated),
           "decision_metrics_json": [metric_row(req, m) for m in model.metrics.values()],
           "creative_recommendations_json": recs, "comparisons_json": cmps,
           "evidence_refs_json": refs, "rationale": " ".join(rationale.split())}   # flattened exactly as serialized
    tracer.emit("claims", {"receipts": receipts, "fact_count": len(facts.rows)})
    return row, results, receipts


def source_owned_by(sid: str, ad_id: str, ev: CaseEvidence, media_obs: dict) -> bool:
    """A creative `source_id` must be the ad itself, its delivery/segment, or an observation of that ad."""
    if sid == ad_id:
        return True
    if sid in media_obs:
        return media_obs[sid].get("ad_id") == ad_id
    d = ev.deliveries.get(sid) or ev.peer["deliveries"].get(sid)
    if d is not None:
        return d["ad_id"] == ad_id
    seg = next((x for x in ev.video_segments if x["segment_report_id"] == sid), None)
    if seg is not None:
        return ev.deliveries.get(seg["delivery_id"], {}).get("ad_id") == ad_id
    return not sid.startswith("ad_")   # other record types (reports, limits) are not creative ownership claims


def core_refs(ev: CaseEvidence, plan: Plan, model: CompiledModel, facts: Facts) -> list[tuple[str, str]]:
    req = ev.request
    byk = {(r["statistic"], r["entity"].get("ad_id"), r["entity"].get("scope_id"), tuple(r["sources"])): r["id"] for r in facts.rows}
    look = lambda stat, a=None, s=None, src=(): next((v for (st, x, y, so), v in byk.items() if st == stat and x == a and y == s
                                                      and set(src) <= set(so)), None)
    refs = [(req.case_id, f"Budget {{{{{look('budget_usd')}}}}}; {req.secondary_metric} {req.secondary_operator} "
                          f"{{{{{look('secondary_limit_pct')}}}}}; cutoff {{{{{look('as_of')}}}}}.")]
    for a in plan.allocations:
        m = model.metrics.get((a["ad_id"], a["scope_id"]))
        sc = ev.scopes[a["scope_id"]]
        cap = look("scope_cap_usd", None, a["scope_id"])
        refs.append((a["scope_id"], f"Eligible {sc['region']} placement; scope cap " + (f"{{{{{cap}}}}}." if cap else "none published.")))
        if m:
            for rid in m.outcome_report_ids:
                fid = look("qualifying_outcomes", a["ad_id"], a["scope_id"], (rid,))
                if fid:
                    refs.append((rid, f"{a['ad_id']}: {{{{{fid}}}}} {req.success_event} (controlling qualifying-outcome report)."))
            for rid in m.secondary_report_ids:
                n_, d_ = look("secondary_numerator", a["ad_id"], a["scope_id"], (rid,)), look("secondary_denominator", a["ad_id"], a["scope_id"], (rid,))
                if n_ and d_:
                    refs.append((rid, f"{a['ad_id']}: {req.secondary_metric} {{{{{n_}}}}} of {{{{{d_}}}}} reviewed."))
    for f in facts.rows:   # per-arm report facts: cite the controlling reports, never the comparison table, for the numbers
        if f["statistic"] in ("arm_qualifying_outcomes", "arm_secondary_numerator") and f["entity"].get("comparison_id"):
            for rid in f["sources"]:
                if rid.startswith(("outcome-report", "secondary-report")):
                    refs.append((rid, f"Arm {f['entity']['arm_id']} of {f['entity']['comparison_id']}: " + (
                        f"{{{{{f['id']}}}}} {req.success_event}." if f["statistic"] == "arm_qualifying_outcomes" else f"{req.secondary_metric} numerator {{{{{f['id']}}}}}.")))
    for c in model.applied_caps:
        if c.get("limit_id") and any([a["ad_id"], a["scope_id"]] == c["pair"] for a in plan.allocations):
            fid = look("ad_limit_in_force_usd", c["pair"][0], c["pair"][1])
            if fid:
                refs.append((c["limit_id"], f"Ad limit {{{{{fid}}}}} in force at the cutoff for {c['pair'][0]} in {c['pair'][1]}."))
    return refs
