"""Worked-sample regression for the deterministic core (no model): the reference plans are read ONLY here."""
import csv
import json
from fractions import Fraction

import pytest

from campaign_agent.metrics import F, delivered_pairs
from campaign_agent.optimize import solve
from campaign_agent.output import allocation_rows, metric_row
from campaign_agent.spec import DecisionSpec, compile_spec

GOLD = {r["case_id"]: r for r in csv.DictReader(open(
    __import__("campaign_agent.evidence", fromlist=["DATASET_DIR"]).DATASET_DIR / "sample_output.csv", encoding="utf-8", newline=""))}


def _plan(ds, req):
    ev = ds.case_view(req)
    model = compile_spec(DecisionSpec(case_id=req.case_id), ev)
    return ev, model, solve(model)


@pytest.mark.parametrize("case_id", sorted(GOLD))
def test_allocation_and_balance(ds, sample_requests, case_id):
    req = sample_requests[case_id]
    _, _, plan = _plan(ds, req)
    gold = GOLD[case_id]
    want = {(a["ad_variant_id"], a["scope"]["scope_id"]): F(a["allocation_usd"]) for a in json.loads(gold["allocations_json"])}
    got = {(a["ad_id"], a["scope_id"]): a["amount"] for a in plan.allocations}
    assert plan.status == "optimal"
    assert got == want
    assert plan.unallocated == F(gold["unallocated_budget_usd"])
    assert plan.total + plan.unallocated == F(req.budget_usd)


def test_all_270_metric_entries(ds, sample_requests):
    checked = 0
    for case_id, gold in GOLD.items():
        req = sample_requests[case_id]
        ev, model, _ = _plan(ds, req)
        want = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in json.loads(gold["decision_metrics_json"])}
        assert set(want) == set(delivered_pairs(ev)), case_id  # coverage convention
        for key, w in want.items():
            got = metric_row(req, model.metrics[key])
            for part in ("primary", "secondary"):
                for fld in ("value", "status"):
                    g, e = got[part][fld], w[part][fld]
                    assert (g is None and e is None) or (g is not None and e is not None and Fraction(str(g)) == Fraction(str(e))) \
                        if fld == "value" else g == e, (case_id, key, part, fld, g, e)
            assert got["secondary"]["meets_limit"] == w["secondary"]["meets_limit"], (case_id, key)
            if "spend_usd" in w:
                assert Fraction(str(got["spend_usd"])) == Fraction(str(w["spend_usd"])) and got["qualifying_outcomes"] == w["qualifying_outcomes"]
            checked += 1
    assert checked == 270


def test_allocation_rows_serialize(ds, sample_requests):
    req = sample_requests["case_01"]
    _, _, plan = _plan(ds, req)
    assert allocation_rows(plan) == [
        {"ad_variant_id": "ad_13", "scope": {"scope_id": "scope_29"}, "allocation_usd": 110},
        {"ad_variant_id": "ad_12", "scope": {"scope_id": "scope_110"}, "allocation_usd": 55}]
