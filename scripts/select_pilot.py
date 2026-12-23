"""Reproducible stratified pilot selection from INPUT characteristics only (no allocations, no answers).

  python scripts/select_pilot.py [--n 20] [--seed 20261213] [--out pilot/pilot_cases.json]

Features are derived from the request text and the evidence visible at each case's cutoff (record structure, not outcomes).
Selection is greedy set cover over feature "strata" with per-objective quotas; ties break by sha256(seed:case_id).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

from campaign_agent import obligations as evob  # noqa: E402
from campaign_agent.evidence import Dataset  # noqa: E402

CUES = {
    "shared_or_crossing_cap": r"\bshared (?:[\w-]+ ){0,3}cap|combined (?:[\w-]+ ){0,3}cap|covers .{0,40} together|\bshared (?:cap|limit)",
    "portfolio_or_market_rate": r"account-wide|combined projected|portfolio|each funded market|funded-market|across .{0,30} combined",
    "fixed_booking_or_reservation": r"fixed (?:booking|option|quote)|booking options?|reservation|full[- ]budget|whole block|cannot be prorated|at most once|bundle|signed (?:block )?quotes?",
    "min_evidence_threshold": r"\bat least \d+ (?:confirmed|settled|qualifying|valid)|\bminimum of \d+",
    "commercial_terms": r"contribution|incentive|per-order|per qualifying|net value|signed terms",
    "test_pricing_or_timing": r"per arm|per-arm|each arm|setup|result (?:by|date)|review (?:date|window)|by (?:january|february|march|april|may|june|july|august|september|october|november|december) \d|have a result|report by",
    "peer_reference": r"\bdelivery_\d+\b|peer|benchmark|reference extract",
    "completed_comparison_question": r"A/B|completed (?:test|trial|comparison)|finished test|completed arm|both arms",
    "creative_request": r"timestamp|image detail|line of copy|footage|actual creative|framing|opening|new creative|creative brief",
    "reporting_ambiguity_text": r"placeholder|dashboard|signed review|replac|incomplete|pending|settles|still open|final day|partial",
    "counterfactual_calc": r"one more|if one|second (?:substitution|return)|would still meet|largest number|tolerate|cushion|per \$100|per dollar|attendance",
}


def features(ds: Dataset, req) -> dict:
    ev = ds.case_view(req)
    q = req.question
    f = {name: bool(re.search(p, q, re.I)) for name, p in CUES.items()}
    f["objective:" + req.objective] = True
    versions = Counter((l["scope_id"], l["ad_id"]) for l in ev.ad_limits)
    f["dated_limit_versions"] = any(n >= 2 for n in versions.values()) or any(l["effective_on"] > ev.as_of for l in ev.ad_limits)
    f["limit_reason_text"] = any(len(l["reason"]) > 120 for l in ev.ad_limits)
    f["media_dependent_eligibility"] = any(o.purpose == "eligibility" for o in evob.detect(ev))
    f["pending_secondary_visible"] = any(r["numerator"] is None for r in ev.secondary_reports)
    f["measurement_definition_text"] = any(r["measurement_definition"] for r in ev.outcome_reports)
    f["multiple_secondary_metrics"] = len({r["metric"] for r in ev.secondary_reports}) > 1
    f["mixed_review_windows"] = len({r["window_days"] for r in ev.secondary_reports}) > 1
    f["has_ab_test"] = bool(ev.ab_tests)
    f["has_video_segments"] = bool(ev.video_segments)
    f["ineligible_scope_with_data"] = any(ev.scopes[d["scope_id"]]["eligible"] != 1 for d in ev.deliveries.values())
    f["multi_delivery_pair"] = any(n > 1 for n in Counter((d["ad_id"], d["scope_id"]) for d in ev.deliveries.values()).values())
    f["null_scope_cap"] = any(s["eligible"] == 1 and s["max_spend_usd"] is None for s in ev.scopes.values())
    f["positive_capacity_count"] = any((l["remaining_capacity"] or 0) > 0 for l in ev.ad_limits)
    f["operator:>="] = req.secondary_operator == ">="
    f["scopes>=3"] = len(ev.scopes) >= 3
    return {k: v for k, v in f.items() if v}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--seed", default="20261213")
    ap.add_argument("--out", default=str(CODE / "pilot" / "pilot_cases.json"))
    a = ap.parse_args()
    ds = Dataset()
    reqs = ds.requests("marketing_requests.csv")
    feats = {r.case_id: features(ds, r) for r in reqs}
    tie = lambda cid: hashlib.sha256(f"{a.seed}:{cid}".encode()).hexdigest()
    freq = Counter(k for f in feats.values() for k in f)
    strata = sorted(freq)                        # every observed feature is a stratum to cover
    need = {s: (2 if freq[s] >= 6 else 1) for s in strata}
    need.update({"objective:net_value": 4, "objective:max_confirmed_outcomes": 3, "media_dependent_eligibility": 3})
    chosen, covered = [], Counter()
    pool = set(feats)
    while len(chosen) < a.n and pool:
        def gain(cid):   # rarer strata weigh more
            return sum((1.0 / freq[s]) * 100 for s in feats[cid] if covered[s] < need[s])
        best = max(pool, key=lambda c: (round(gain(c), 6), tie(c)))
        chosen.append(best); pool.discard(best)
        for s in feats[best]:
            covered[s] += 1
    out = {"selection": "stratified greedy set cover over input characteristics (no outcomes or answers used)",
           "seed": a.seed, "n": len(chosen), "pool": len(reqs),
           "case_ids": sorted(chosen, key=lambda c: int(c.split("_")[1])),
           "coverage": {s: covered[s] for s in strata}, "uncovered_strata": [s for s in strata if covered[s] == 0],
           "pool_frequency": dict(freq),
           "cases": {c: sorted(feats[c]) for c in sorted(chosen, key=lambda c: int(c.split("_")[1]))}}
    p = Path(a.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: out[k] for k in ("n", "case_ids", "uncovered_strata")}))
    for s in strata:
        print(f"  {s:42s} pool={freq[s]:4d} pilot={covered[s]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
