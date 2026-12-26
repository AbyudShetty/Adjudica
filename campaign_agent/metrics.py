"""Deterministic metric engine: report selection, compatible pooling, evidence statuses, what-if calculators.

All arithmetic is exact (Fraction). Rounding happens only in `round2` at presentation.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from typing import Any, Optional

from campaign_agent.evidence import CaseEvidence

# a record that says it is a dashboard placeholder, replaced or not approved is never selected (the evaluator reads raw rows the same way)
RETIRED_DEFINITION = re.compile(r"dashboard placeholder|superseded by|not (?:approved|valid) for (?:the )?current", re.I)
STATUS_RANK = {"confirmed": 0, "projected": 1, "partial_window": 2, "pending": 3, "unavailable": 4}
MATURITY_TO_STATUS = {"final": "confirmed", "partial_window": "partial_window", "provisional": "pending",
                      "incomplete_cohort": "partial_window"}


def F(x: Any) -> Fraction:
    """Exact conversion from DB float / CSV text. Floats go through repr to keep the published decimal."""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, float):
        return Fraction(repr(x))
    return Fraction(str(x))


def round2(x: Optional[Fraction]) -> Optional[float]:
    if x is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        d = (Decimal(x.numerator) / Decimal(x.denominator)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)  # sample convention: 82/16 -> 5.12
    return float(d)


def money_out(x: Fraction) -> float | int:
    """Presentation of a cent-grid amount: int when whole dollars."""
    assert (x * 100).denominator == 1, f"amount not on cent grid: {x}"
    return int(x) if x.denominator == 1 else float(round2(x))


def compare(value: Fraction, op: str, limit: Fraction) -> bool:
    return value <= limit if op == "<=" else value >= limit


def worst(statuses: list[str]) -> str:
    return max(statuses, key=STATUS_RANK.__getitem__) if statuses else "unavailable"


# ---------------- report selection ----------------
@dataclass
class Assessment:
    """Typed model judgment about one visible record (from DecisionSpec.evidence_assessments)."""
    record_id: str
    maturity: Optional[str] = None           # final | partial_window | provisional | incomplete_cohort
    authority: Optional[str] = None          # controlling | superseded | not_authoritative
    exclude_from_pooling: bool = False
    known_numerator: Optional[int] = None    # pending cohort: count already adjudicated
    max_additional: Optional[int] = None     # pending cohort: most the unresolved members can still add


def select_report(series: list[dict], assessments: dict[str, Assessment]) -> Optional[dict]:
    """Latest visible report of one series, honouring explicit authority assessments."""
    usable = [r for r in series if assessments.get(r["report_id"], Assessment(r["report_id"])).authority
              not in ("superseded", "not_authoritative") and not RETIRED_DEFINITION.search(r.get("measurement_definition") or "")]
    controlling = [r for r in usable if assessments.get(r["report_id"], Assessment("")).authority == "controlling"]
    pool = controlling or usable
    return max(pool, key=lambda r: (r["reported_on"], r["report_id"])) if pool else None


def _status_of(rep: Optional[dict], value_col: str, assessments: dict[str, Assessment]) -> str:
    if rep is None:
        return "unavailable"
    if rep[value_col] is None:
        return "pending" if rep.get("settles_on") else "unavailable"
    a = assessments.get(rep["report_id"])
    return MATURITY_TO_STATUS.get(a.maturity, "confirmed") if a and a.maturity else "confirmed"


@dataclass
class PairMetric:
    ad_id: str
    scope_id: str
    delivery_ids: list[str]
    spend: Fraction
    outcomes: Optional[int]
    primary_status: str
    primary_value: Optional[Fraction]
    numerator: Optional[int]
    denominator: Optional[int]
    secondary_status: str
    secondary_pct: Optional[Fraction]
    meets_limit: Optional[bool]
    outcome_report_ids: list[str] = field(default_factory=list)
    secondary_report_ids: list[str] = field(default_factory=list)
    pending_settles_on: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    selection: list[dict] = field(default_factory=list)   # report-series receipts: selected / rejected + reason
    bound: Optional[dict] = None             # {known, max_add, den, best_pct, worst_pct}: stated bounds of a partly adjudicated cohort
    bound_clears: Optional[bool] = None      # the adverse end of the bound meets the request's limit (the report stays pending)

    @property
    def clears_secondary(self) -> bool:
        return self.meets_limit is True or self.bound_clears is True

    @property
    def key(self) -> tuple[str, str]:
        return (self.ad_id, self.scope_id)


def pair_metrics(ev: CaseEvidence, ad_id: str, scope_id: str, *, assessments: dict[str, Assessment] | None = None,
                 unit_value: Optional[Fraction] = None, incentive: Fraction = Fraction(0)) -> PairMetric:
    """Pooled metrics for one (ad, scope) over its compatible visible deliveries."""
    assessments = assessments or {}
    req = ev.request
    dels = sorted((d for d in ev.deliveries.values() if d["ad_id"] == ad_id and d["scope_id"] == scope_id),
                  key=lambda d: d["delivery_id"])
    notes: list[str] = []
    used = [d for d in dels if not (assessments.get(d["delivery_id"]) and assessments[d["delivery_id"]].exclude_from_pooling)]
    if len(used) < len(dels):
        notes.append("excluded_from_pooling:" + ",".join(d["delivery_id"] for d in dels if d not in used))
    spend, n, num, den = Fraction(0), 0, 0, 0
    p_status, s_status, out_ids, sec_ids, settles, windows = [], [], [], [], [], set()
    selection: list[dict] = []
    spans: list[tuple[int, int, int, int]] = []   # per delivery: (lowest, highest) final numerator, denominator, window
    bounded, unbounded = False, False
    for d in dels:
        if d not in used:
            selection.append({"delivery_id": d["delivery_id"], "series": None, "selected": None, "rejected": [],
                              "reason": "delivery excluded from pooling by assessment"})
    for d in used:
        spend += F(d["spend_usd"])
        o_series = [r for r in ev.outcome_reports if r["delivery_id"] == d["delivery_id"]
                    and r["event"] == req.success_event and r["stage"] == "outcome"]
        s_series = [r for r in ev.secondary_reports if r["delivery_id"] == d["delivery_id"] and r["metric"] == req.secondary_metric]
        o, s = select_report(o_series, assessments), select_report(s_series, assessments)
        for name, series, chosen in (("outcome:" + req.success_event, o_series, o), ("secondary:" + req.secondary_metric, s_series, s)):
            rej = []
            for r in series:
                if chosen is not None and r["report_id"] == chosen["report_id"]:
                    continue
                a = assessments.get(r["report_id"])
                why = (f"assessment:{a.authority}" if a and a.authority in ("superseded", "not_authoritative")
                       else "controlling_report_selected" if chosen is not None and assessments.get(chosen["report_id"])
                       and assessments[chosen["report_id"]].authority == "controlling" else "superseded_by_later_visible_snapshot")
                rej.append({"report_id": r["report_id"], "reported_on": r["reported_on"], "reason": why})
            selection.append({"delivery_id": d["delivery_id"], "series": name, "selected": chosen["report_id"] if chosen else None,
                              "rejected": rej, "reason": "latest visible report (snapshots replace, never summed)" if chosen else "no visible report"})
        ps, ss = _status_of(o, "count", assessments), _status_of(s, "numerator", assessments)
        if s is not None and s["numerator"] is not None and not s["denominator"]:
            ss = "unavailable"  # zero denominator
            notes.append(f"zero_denominator:{s['report_id']}")
        b = assessments.get(s["report_id"]) if s else None
        if ss == "confirmed":
            spans.append((s["numerator"], s["numerator"], s["denominator"], s["window_days"]))
        elif (s is not None and s["numerator"] is None and s["denominator"] and s.get("settles_on") and b
              and b.known_numerator is not None and b.max_additional is not None):
            spans.append((b.known_numerator, b.known_numerator + b.max_additional, s["denominator"], s["window_days"]))
            bounded = True
        else:
            unbounded = True
        p_status.append(ps); s_status.append(ss)
        for rep, ids in ((o, out_ids), (s, sec_ids)):
            if rep:
                ids.append(rep["report_id"])
                if rep.get("settles_on"):
                    settles.append(rep["settles_on"])
        if ps != "unavailable" and o["count"] is not None:
            n += o["count"]
        if ss in ("confirmed", "partial_window"):
            num += s["numerator"]; den += s["denominator"]; windows.add(s["window_days"])
    if len(windows) > 1:  # never pool cohorts with different review windows
        s_status.append("unavailable"); notes.append(f"incompatible_windows:{sorted(windows)}")
    ps, ss = worst(p_status), worst(s_status)
    outcomes = n if ps in ("confirmed", "partial_window") else None

    pv: Optional[Fraction] = None
    if outcomes is not None:
        if req.objective == "cost_per_outcome":
            pv = spend / outcomes if outcomes else None
        elif req.objective == "max_confirmed_outcomes":
            pv = Fraction(outcomes)
        else:  # net_value
            pv = (unit_value - incentive) * outcomes - spend if unit_value is not None else None
        if pv is None:
            ps = "unavailable"; notes.append("primary_undefined")
    sv = Fraction(num * 100, den) if ss in ("confirmed", "partial_window") and den else None
    meets = compare(sv, req.secondary_operator, F(req.secondary_limit_pct)) if ss == "confirmed" and sv is not None else None
    bound = bound_clears = None
    if bounded and not unbounded and len({w for *_, w in spans}) == 1:
        lo, hi, bden = (sum(x[i] for x in spans) for i in (0, 1, 2))
        lim, op = F(req.secondary_limit_pct), req.secondary_operator
        low, high = Fraction(lo * 100, bden), Fraction(hi * 100, bden)
        bound = {"known": lo, "max_add": hi - lo, "den": bden, "low_pct": low, "high_pct": high}
        bound_clears = compare(high if op == "<=" else low, op, lim)   # the adverse end must clear the limit
    return PairMetric(ad_id, scope_id, [d["delivery_id"] for d in used], spend, outcomes, ps, pv,
                      num if sv is not None else None, den if sv is not None else None, ss, sv, meets,
                      out_ids, sec_ids, sorted(set(settles)), notes, selection, bound, bound_clears)


def delivered_pairs(ev: CaseEvidence, eligible_only: bool = True) -> list[tuple[str, str]]:
    """Client (ad, scope) pairs delivered in this case's scopes (sample convention: eligible scopes)."""
    pairs = {(d["ad_id"], d["scope_id"]) for d in ev.deliveries.values()
             if ev.ads.get(d["ad_id"], {}).get("ad_source") == "campaign"
             and (not eligible_only or ev.scopes[d["scope_id"]]["eligible"] == 1)}
    return sorted(pairs, key=lambda p: (p[1], p[0]))


# ---------------- what-if calculators (tool registry) ----------------
def _fr(v) -> Fraction:
    return F(v)


def calc_rate_pct(num, den):
    den = _fr(den)
    return {"value": round2(_fr(num) * 100 / den) if den else None, "unit": "percent"}


def calc_rate_with_delta(num, den, d_num=0, d_den=0):
    n2, d2 = _fr(num) + _fr(d_num), _fr(den) + _fr(d_den)
    return {"numerator": float(n2), "denominator": float(d2), "value": round2(n2 * 100 / d2) if d2 else None, "unit": "percent"}


def calc_limit_count(den, operator, limit_pct):
    """Largest numerator allowed under '<=' (or smallest required under '>=') for a fixed cohort size."""
    x = _fr(den) * _fr(limit_pct) / 100
    v = math.floor(x) if operator == "<=" else math.ceil(x)
    return {"value": v, "unit": "count", "bound_exact": float(x)}


def calc_pp_gap(rate_pct, limit_pct):
    return {"value": round2(_fr(limit_pct) - _fr(rate_pct)), "unit": "percentage_points"}


def calc_per_100(count, base):
    return {"value": round2(_fr(count) * 100 / _fr(base)) if _fr(base) else None, "unit": "per_100"}


def calc_cost_per(spend, count):
    return {"value": round2(_fr(spend) / _fr(count)) if _fr(count) else None, "unit": "USD"}


def calc_net_contribution(unit_value, count, spend, incentive=0):
    return {"value": round2((_fr(unit_value) - _fr(incentive)) * _fr(count) - _fr(spend)), "unit": "USD"}


def calc_reservation(price, hist_outcomes, hist_spend, unit_contribution, incentive=0):
    proj = math.floor(_fr(price) * _fr(hist_outcomes) / _fr(hist_spend))
    net = proj * (_fr(unit_contribution) - _fr(incentive)) - _fr(price)
    return {"projected_outcomes": proj, "net_usd": round2(net), "rounding": "floor"}


def calc_share_pct(part, whole):
    return calc_rate_pct(part, whole)


def calc_complement_pct(rate_pct):
    return {"value": round2(100 - _fr(rate_pct)), "unit": "percent"}


def calc_test_cost(arms, per_arm_usd, one_time_fees_usd=0, available_usd=None):
    cost = _fr(arms) * _fr(per_arm_usd) + _fr(one_time_fees_usd)
    out = {"estimated_cost_usd": round2(cost)}
    if available_usd is not None:
        out |= {"available_for_test_usd": round2(_fr(available_usd)), "fits_budget": cost <= _fr(available_usd),
                "shortfall_usd": round2(max(Fraction(0), cost - _fr(available_usd))),
                "per_arm_affordable_usd": round2(max(Fraction(0), _fr(available_usd) - _fr(one_time_fees_usd)) / _fr(arms))}
    return out


def calc_date_add(start, days):
    return {"value": (date.fromisoformat(start) + timedelta(days=int(days))).isoformat()}


def calc_days_between(start, end):
    return {"value": (date.fromisoformat(end) - date.fromisoformat(start)).days, "unit": "days"}


CALCULATORS: dict[str, Any] = {
    "rate_pct": calc_rate_pct, "rate_with_delta": calc_rate_with_delta, "limit_count": calc_limit_count,
    "pp_gap": calc_pp_gap, "per_100": calc_per_100, "cost_per": calc_cost_per,
    "net_contribution": calc_net_contribution, "reservation": calc_reservation, "share_pct": calc_share_pct,
    "complement_pct": calc_complement_pct, "test_cost": calc_test_cost, "date_add": calc_date_add,
    "days_between": calc_days_between,
}


def run_calculator(name: str, args: dict) -> dict:
    fn = CALCULATORS.get(name)
    if fn is None:
        return {"error": f"unknown calculator {name}", "available": sorted(CALCULATORS)}
    try:
        return {"calculator": name, "args": args, "result": fn(**args)}
    except (TypeError, ValueError, ZeroDivisionError) as e:
        return {"calculator": name, "args": args, "error": str(e)}
