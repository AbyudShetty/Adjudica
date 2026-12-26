"""Temporal isolation, cross-case leakage, snapshots, statuses, pooling compatibility, authority, peer isolation."""
import copy

from campaign_agent.evidence import Dataset
from campaign_agent.metrics import Assessment, pair_metrics
from campaign_agent.optimize import solve
from campaign_agent.spec import DecisionSpec, compile_spec
from tests import synth


def _ev(tmp_path, tables=None, **req):
    root = synth.build(tmp_path / "ds", tables or synth.base_tables(), [synth.request(**req)])
    ds = Dataset(root)
    return ds.case_view(ds.requests("requests.csv")[0])


def test_future_publication_excluded_not_tagged(tmp_path):
    t = synth.base_tables()
    t["outcome_reports"].append(synth.outcome("outcome-report_99", "delivery_1", 1, on="2026-05-11"))
    t["ad_limits"] = [synth.limit("ad-limit_9", "scope_1", "ad_1", 5.0, eff="2026-05-11", rep="2026-05-11")]
    ev = _ev(tmp_path, t)
    ids = {r["report_id"] for r in ev.outcome_reports}
    assert "outcome-report_99" not in ids and "outcome-report_99" not in ev.records()
    assert not ev.ad_limits and ev.get_record("ad-limit_9") is None
    assert {"kind": "excluded", "table": "outcome_reports", "id": "outcome-report_99", "reason": "published_after_cutoff"} in ev.receipts


def test_inclusive_cutoff_boundary(tmp_path):
    t = synth.base_tables()
    t["outcome_reports"].append(synth.outcome("outcome-report_98", "delivery_1", 12, on="2026-05-10"))
    ev = _ev(tmp_path, t)
    assert pair_metrics(ev, "ad_1", "scope_1").outcomes == 12   # report dated exactly as_of is visible


def test_superseded_snapshots_not_summed(tmp_path):
    t = synth.base_tables()
    t["outcome_reports"].append(synth.outcome("outcome-report_97", "delivery_1", 7, on="2026-05-06"))
    m = pair_metrics(_ev(tmp_path, t), "ad_1", "scope_1")
    assert m.outcomes == 7 and m.outcome_report_ids == ["outcome-report_97"]


def test_cross_case_ad_reuse_does_not_leak(tmp_path):
    t = synth.base_tables()
    t["case_scopes"].append(synth.scope("scope_50", case="case_901"))
    t["delivery_report"].append(synth.delivery("delivery_50", "scope_50", "ad_1", 10.0))
    t["outcome_reports"].append(synth.outcome("outcome-report_50", "delivery_50", 999))
    ev = _ev(tmp_path, t, question="Compare with delivery_50 please.")
    assert "delivery_50" not in ev.deliveries and "delivery_50" not in ev.peer["deliveries"]
    assert any(r.get("id") == "delivery_50" and r.get("reason") == "other_case" for r in ev.receipts)
    assert pair_metrics(ev, "ad_1", "scope_1").outcomes == 10


def test_pending_vs_confirmed_zero(tmp_path):
    t = synth.base_tables()
    t["secondary_reports"][0] = synth.secondary("secondary-report_1", "delivery_1", 0, 20)
    t["secondary_reports"][1] = synth.secondary("secondary-report_2", "delivery_2", None, 25, settles="2026-05-12")
    ev = _ev(tmp_path, t)
    z, p = pair_metrics(ev, "ad_1", "scope_1"), pair_metrics(ev, "ad_2", "scope_2")
    assert (z.secondary_status, z.secondary_pct, z.meets_limit) == ("confirmed", 0, True)
    assert (p.secondary_status, p.secondary_pct, p.meets_limit, p.pending_settles_on) == ("pending", None, None, ["2026-05-12"])


def test_incompatible_windows_not_pooled(tmp_path):
    t = synth.base_tables()
    t["delivery_report"].append(synth.delivery("delivery_4", "scope_1", "ad_1", 50.0))
    t["outcome_reports"].append(synth.outcome("outcome-report_4", "delivery_4", 10))
    t["secondary_reports"].append(synth.secondary("secondary-report_4", "delivery_4", 1, 20, window=7))
    m = pair_metrics(_ev(tmp_path, t), "ad_1", "scope_1")
    assert m.outcomes == 20 and m.secondary_status == "unavailable" and any("incompatible_windows" in n for n in m.notes)


def test_compatible_deliveries_pooled(tmp_path):
    t = synth.base_tables()
    t["delivery_report"].append(synth.delivery("delivery_4", "scope_1", "ad_1", 50.0))
    t["outcome_reports"].append(synth.outcome("outcome-report_4", "delivery_4", 10))
    t["secondary_reports"].append(synth.secondary("secondary-report_4", "delivery_4", 1, 20))
    m = pair_metrics(_ev(tmp_path, t), "ad_1", "scope_1")
    assert (m.spend, m.outcomes, m.numerator, m.denominator, m.secondary_status) == (100, 20, 2, 40, "confirmed")


def test_explicit_report_authority(tmp_path):
    t = synth.base_tables()
    t["outcome_reports"].append(synth.outcome("outcome-report_96", "delivery_1", 25, on="2026-05-06", definition="Dashboard placeholder"))
    ev = _ev(tmp_path, t)
    assert pair_metrics(ev, "ad_1", "scope_1").outcomes == 10    # a record that calls itself a dashboard placeholder is never selected (as the evaluator reads raw rows)
    a = {"outcome-report_96": Assessment("outcome-report_96", authority="not_authoritative")}
    assert pair_metrics(ev, "ad_1", "scope_1", assessments=a).outcomes == 10


def test_peer_reference_isolated_from_funding(tmp_path):
    t = synth.base_tables()
    t["case_scopes"].append(synth.scope("scope_70", case=None))
    t["delivery_report"].append(synth.delivery("delivery_70", "scope_70", "ad_9", 10.0))
    t["outcome_reports"].append(synth.outcome("outcome-report_70", "delivery_70", 500))
    ev = _ev(tmp_path, t, question="Use delivery_70 as the benchmark.")
    assert "delivery_70" in ev.peer["deliveries"] and "delivery_70" not in ev.deliveries
    plan = solve(compile_spec(DecisionSpec(case_id="case_900"), ev))
    assert {a["ad_id"] for a in plan.allocations} <= {"ad_1", "ad_2"}


def test_ineligible_scope_never_funded(tmp_path):
    ev = _ev(tmp_path)
    plan = solve(compile_spec(DecisionSpec(case_id="case_900"), ev))
    assert all(a["scope_id"] != "scope_3" for a in plan.allocations)
    assert {(a["ad_id"], a["scope_id"], a["amount"]) for a in plan.allocations} == {("ad_1", "scope_1", 60), ("ad_2", "scope_2", 40)}


def test_spend_limit_versions_A1(tmp_path):
    t = synth.base_tables()
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 30.0, eff="2026-05-01", rep="2026-05-01"),
                      synth.limit("ad-limit_2", "scope_1", "ad_1", 55.0, eff="2026-05-12", rep="2026-05-09",
                                  reason="Next booking window.")]  # visible but future-effective -> not current permission
    plan = solve(compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path, t)))
    assert {(a["ad_id"], a["amount"]) for a in plan.allocations if a["scope_id"] == "scope_1"} == {("ad_1", 30)}


def test_zero_capacity_blocks(tmp_path):
    t = synth.base_tables()
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 0.0, capacity=0)]
    model = compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path, t))
    assert not any(c.ad_id == "ad_1" for c in model.candidates)


def test_irrelevant_future_evidence_and_row_order_invariance(tmp_path):
    base = solve(compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path / "a")))
    t = synth.base_tables()
    for k in t:
        t[k] = list(reversed(t[k]))
    t["outcome_reports"].append(synth.outcome("outcome-report_95", "delivery_2", 900, on="2026-06-01"))
    other = solve(compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path / "b", t)))
    key = lambda p: sorted((a["ad_id"], a["scope_id"], a["amount"]) for a in p.allocations)
    assert key(base) == key(other) and base.unallocated == other.unallocated


def test_identifier_renaming_invariance(tmp_path):
    t = copy.deepcopy(synth.base_tables())
    ren = {"ad_1": "ad_71", "ad_2": "ad_72"}
    for d in t["delivery_report"]:
        d["ad_id"] = ren.get(d["ad_id"], d["ad_id"])
    for a in t["ads"]:
        a["ad_id"] = ren.get(a["ad_id"], a["ad_id"])
    p1 = solve(compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path / "a")))
    p2 = solve(compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path / "b", t)))
    assert sorted((ren[a["ad_id"]], a["scope_id"], a["amount"]) for a in p1.allocations) == \
        sorted((a["ad_id"], a["scope_id"], a["amount"]) for a in p2.allocations)


def test_trace_manifest_lists_peer_research_reports(ds):
    from campaign_agent.agent import visible_ids
    req = next(r for r in ds.requests("marketing_requests.csv") if r.case_id == "case_68")   # names peer delivery_1977
    ids = visible_ids(ds.case_view(req))
    assert {"outcome-report_4154", "outcome-report_4155"} <= set(ids["outcome_reports"]) and "delivery_1977" in ids["peer_deliveries"]
