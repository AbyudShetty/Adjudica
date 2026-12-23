"""Production-side validation of a finished output row (the independent evaluator re-checks separately)."""
from __future__ import annotations

from campaign_agent.contracts import OutputRow, ValidationResult
from campaign_agent.evidence import CaseEvidence
from campaign_agent.metrics import F, delivered_pairs
from campaign_agent.optimize import Plan

STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}


def validate_row(row: dict, ev: CaseEvidence, plan: Plan, media_ids: set[str]) -> list[ValidationResult]:
    out: list[ValidationResult] = []

    def chk(cid, ok, msg="", sev="critical"):
        out.append(ValidationResult(check_id=cid, severity=sev, status="pass" if ok else "fail", message="" if ok else msg))

    try:
        OutputRow(case_id=row["case_id"], allocations=row["allocations_json"], unallocated_budget_usd=row["unallocated_budget_usd"],
                  decision_metrics=row["decision_metrics_json"], creative_recommendations=row["creative_recommendations_json"],
                  comparisons=row["comparisons_json"], evidence_refs=row["evidence_refs_json"], rationale=row["rationale"])
        chk("output.schema", True)
    except Exception as e:  # pydantic ValidationError
        chk("output.schema", False, str(e)[:500])
    req = ev.request
    total = sum((F(a["allocation_usd"]) for a in row["allocations_json"]), F(0))
    chk("output.reconciliation", total + F(row["unallocated_budget_usd"]) == F(req.budget_usd),
        f"{total} + {row['unallocated_budget_usd']} != {req.budget_usd}")
    for a in row["allocations_json"]:
        sid, aid = a["scope"]["scope_id"], a["ad_variant_id"]
        sc, ad = ev.scopes.get(sid), ev.ads.get(aid)
        chk(f"output.eligibility.{aid}.{sid}", bool(sc and sc["eligible"] == 1 and ad and ad["ad_source"] == "campaign"),
            "allocation outside eligible scopes / client ads")
        chk(f"output.cent_grid.{aid}.{sid}", (F(a["allocation_usd"]) * 100).denominator == 1 and F(a["allocation_usd"]) > 0, "bad amount")
    for sid, sc in ev.scopes.items():
        s = sum((F(a["allocation_usd"]) for a in row["allocations_json"] if a["scope"]["scope_id"] == sid), F(0))
        if sc["max_spend_usd"] is not None:
            chk(f"output.scope_cap.{sid}", s <= F(sc["max_spend_usd"]), f"{s} > {sc['max_spend_usd']}")
    chk("plan.verified", plan.status in ("optimal", "held") and all(c["ok"] for c in plan.verification), f"plan status {plan.status}")
    keys = {(m["ad_variant_id"], m["scope"]["scope_id"]) for m in row["decision_metrics_json"]}
    chk("output.metric_coverage", set(delivered_pairs(ev)) <= keys, "decision_metrics missing eligible delivered pairs", "high")
    for m in row["decision_metrics_json"]:
        p, s = m["primary"], m["secondary"]
        ok = p["status"] in STATUSES and s["status"] in STATUSES and (s["meets_limit"] is None or s["status"] == "confirmed") \
            and (p["value"] is not None or p["status"] != "confirmed")
        chk(f"output.metric_status.{m['ad_variant_id']}.{m['scope']['scope_id']}", ok, "inconsistent status/value", "high")
    visible = set(ev.records()) | media_ids
    for e in row["evidence_refs_json"]:
        chk(f"output.evidence_id.{e['source_id']}", e["source_id"] in visible, "evidence id not visible at cutoff")
    return out
