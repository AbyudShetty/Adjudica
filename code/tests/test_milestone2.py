"""Regression tests for the evaluator-driven fixes (synthetic or sample evidence, no live model)."""
import json
from fractions import Fraction as Fr
from pathlib import Path

import pytest

from agent.compose import Facts, build_facts, check_fields, experiment_feasibility, literal_numbers
from agent.contracts import SourceRef
from agent.evidence import Dataset
from agent.interpret import enforce_obligations
from agent.llm import LLMResult, Message, ClaudeCLIProvider, RateGate, UsageSink
from agent.obligations import EvidenceObligation, REQUEST_CUE, covers, detect, grounded
from agent.optimize import solve
from agent.spec import (BookingComponent, BookingOption, CapacityLimit, DecisionSpec, ExperimentRequest, Objective, Obligation,
                        RateConstraint, Selector, compile_spec, normalize_spec, validate_spec)
from tests import synth

Q293 = ("Signed plan. Option S: $60 on ad_1 in R1 for 12 orders from 20 installs with 3 uninstalls. Option B: $60 on ad_2 in R2 for 8 "
        "orders from 20 installs with 1 uninstall. Bundle: $42 on ad_1 for 10 orders and $58 on ad_2 for 7; 1 uninstall from 12 "
        "installs and 1 from 18. The bundle overlaps both standalone buys. Apply the 10% limit to combined projected counts.")


def _ev(tmp_path, tables=None, **req):
    root = synth.build(tmp_path / "ds", tables or synth.base_tables(), [synth.request(**req)])
    ds = Dataset(root)
    return ds.case_view(ds.requests("requests.csv")[0])


def rq(q):
    return SourceRef(source_type="request", source_id="case_900", field="question", quote=q)


def bundle_spec(rate=None):
    S = BookingOption(id="S", ad_id="ad_1", scope_id="scope_1", price_usd="60", projection="signed_counts", signed_outcomes=12,
                      signed_numerator=3, signed_denominator=20, sources=[rq("$60 on ad_1 in R1 for 12 orders from 20 installs with 3 uninstalls")])
    B = BookingOption(id="B", ad_id="ad_2", scope_id="scope_2", price_usd="60", projection="signed_counts", signed_outcomes=8,
                      signed_numerator=1, signed_denominator=20, sources=[rq("$60 on ad_2 in R2 for 8 orders from 20 installs with 1 uninstall")])
    X = BookingOption(id="X", price_usd="100", projection="signed_counts", overlaps_with=["S", "B"], components=[
        BookingComponent(ad_id="ad_1", scope_id="scope_1", spend_usd="42", signed_outcomes=10, signed_numerator=1, signed_denominator=12),
        BookingComponent(ad_id="ad_2", scope_id="scope_2", spend_usd="58", signed_outcomes=7, signed_numerator=1, signed_denominator=18)],
        sources=[rq("$42 on ad_1 for 10 orders and $58 on ad_2 for 7; 1 uninstall from 12 installs and 1 from 18")])
    rates = rate or [RateConstraint(id="acct", aggregation="portfolio", operator="<=", limit_pct="10", basis="projected",
                                    replaces_request_default=True, sources=[rq("Apply the 10% limit to combined projected counts")])]
    return DecisionSpec(case_id="case_900", mode="bookings_only", bookings=[S, B, X], rate_constraints=rates)


def big_caps():
    t = synth.base_tables()
    t["case_scopes"][0]["max_spend_usd"] = t["case_scopes"][1]["max_spend_usd"] = 100.0
    return t


def test_bundle_components_overlap_and_portfolio_projected_rate(tmp_path):
    ev = _ev(tmp_path, big_caps(), budget_usd="120", objective="max_confirmed_outcomes", question=Q293)
    spec = bundle_spec()
    assert not [r for r in validate_spec(spec, ev) if r.status == "fail"]
    model = compile_spec(normalize_spec(spec, ev), ev)
    assert {r.row_id for r in model.rows} >= {"overlap:B:X", "overlap:S:X", "rate:acct:all"}
    plan = solve(model)
    # S+B: 20 outcomes, uninstalls 4/40 = 10% (inclusive) beats the bundle's 17
    assert {o["option_id"] for o in plan.selected_options} == {"S", "B"}
    assert sorted((a["ad_id"], a["scope_id"], a["amount"]) for a in plan.allocations) == [("ad_1", "scope_1", 60), ("ad_2", "scope_2", 60)]


def test_bundle_per_market_rule_and_component_allocation(tmp_path):
    ev = _ev(tmp_path, big_caps(), budget_usd="120", objective="max_confirmed_outcomes", question=Q293 + " Each funded market must stay at or below 12%.")
    rates = bundle_spec().rate_constraints + [RateConstraint(id="mkt", aggregation="per_market", operator="<=", limit_pct="12", basis="projected",
                                                             replaces_request_default=True, sources=[rq("Each funded market must stay at or below 12%")])]
    plan = solve(compile_spec(bundle_spec(rates).model_copy(update={"rate_constraints": rates}), ev))
    # S alone is 3/20 = 15% in R1 -> per-market fails; bundle components are 1/12 and 1/18 -> bundle selected
    assert [o["option_id"] for o in plan.selected_options] == ["X"]
    assert sorted((a["ad_id"], a["scope_id"], a["amount"]) for a in plan.allocations) == [("ad_1", "scope_1", 42), ("ad_2", "scope_2", 58)]
    assert plan.unallocated == 20


def test_booking_component_scope_cap_binds(tmp_path):
    t = big_caps()
    t["case_scopes"][0]["max_spend_usd"] = 50.0     # S needs $60 in scope_1; bundle needs $42
    ev = _ev(tmp_path, t, budget_usd="120", objective="max_confirmed_outcomes", question=Q293)
    plan = solve(compile_spec(bundle_spec(), ev))
    assert "S" not in {o["option_id"] for o in plan.selected_options}


def test_component_values_must_be_stated(tmp_path):
    ev = _ev(tmp_path, big_caps(), budget_usd="120", question=Q293)
    bad = bundle_spec()
    bad.bookings[2].components[0].signed_outcomes = 11
    assert "fidelity.booking.X.components" in {r.check_id for r in validate_spec(bad, ev) if r.status == "fail"}


def test_capacity_receipts_and_lowering(tmp_path):
    t = synth.base_tables()
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 55.0, capacity=12)]
    ev = _ev(tmp_path, t, question="At most 3 qualifying sales can be fulfilled for ad_1.")
    model = compile_spec(DecisionSpec(case_id="case_900"), ev)
    assert model.capacity_receipts == [{"limit_id": "ad-limit_1", "pair": ["ad_1", "scope_1"], "remaining_capacity": 12,
                                        "dollar_cap_applied": 55.0, "status": "unconverted",
                                        "why": "no unit or unit-to-spend conversion is established by the evidence; the signed dollar cap governs"}]
    assert {a["ad_id"]: a["amount"] for a in solve(model).allocations}["ad_1"] == 55
    cl = CapacityLimit(id="cap3", selector=Selector(ad_ids=["ad_1"]), units="qualifying_outcomes", capacity=3,
                       sources=[rq("At most 3 qualifying sales")])
    spec = DecisionSpec(case_id="case_900", capacity_limits=[cl])
    assert not [r for r in validate_spec(spec, ev) if r.status == "fail"]
    plan = solve(compile_spec(spec, ev))
    assert {a["ad_id"]: a["amount"] for a in plan.allocations}["ad_1"] == 15     # 3 outcomes at 10/$50


def test_ordering_normalized_for_count_and_net(tmp_path):
    ev = _ev(tmp_path, objective="net_value", outcome_value_usd="9")
    spec = normalize_spec(DecisionSpec(case_id="case_900", objective=Objective(ordering="utilization_first")), ev)
    assert spec.objective.ordering == "primary_first" and compile_spec(spec, ev).ordering == "primary_first"
    ev2 = _ev(tmp_path / "b")
    assert normalize_spec(DecisionSpec(case_id="case_900"), ev2).objective.ordering == "utilization_first"


def test_experiment_feasibility_units_rate_start_and_review(tmp_path):
    ev = _ev(tmp_path, as_of="2026-01-27", question="test slot opens 2026-01-28, $22 each arm, $6 setup once, 15 per arm, 34 available, "
                                                   "18 assigned per arm per day, two review days, result by 2026-01-31")
    plan = solve(compile_spec(DecisionSpec(case_id="case_900"), ev))
    e = ExperimentRequest(per_arm_usd="22", one_time_fees_usd="6", result_date="2026-01-31", earliest_start_date="2026-01-28",
                          min_units_per_arm=15, available_units_per_arm=34, assignments_per_arm_per_day=18, reporting_days=2,
                          sources=[rq("$22 each arm")])
    ex = experiment_feasibility(DecisionSpec(case_id="case_900", experiment=e), plan, ev)
    assert (ex["estimated_cost_usd"], ex["delivery_days"], ex["earliest_result_date"], ex["fits_deadline"]) == (50, 1, "2026-01-31", True)
    late = e.model_copy(update={"earliest_start_date": "2026-01-29"})
    assert experiment_feasibility(DecisionSpec(case_id="case_900", experiment=late), plan, ev)["fits_deadline"] is False
    short = e.model_copy(update={"available_units_per_arm": 10})
    assert experiment_feasibility(DecisionSpec(case_id="case_900", experiment=short), plan, ev)["fits_deadline"] is False
    vague = e.model_copy(update={"reporting_days": None})
    assert experiment_feasibility(DecisionSpec(case_id="case_900", experiment=vague), plan, ev)["fits_deadline"] is None


def test_report_selection_receipts(tmp_path):
    t = synth.base_tables()
    t["outcome_reports"].append(synth.outcome("outcome-report_97", "delivery_1", 7, on="2026-05-06"))
    m = compile_spec(DecisionSpec(case_id="case_900"), _ev(tmp_path, t)).metrics[("ad_1", "scope_1")]
    sel = next(x for x in m.selection if x["series"] == "outcome:sale")
    assert sel["selected"] == "outcome-report_97" and sel["rejected"][0]["report_id"] == "outcome-report_1" \
        and sel["rejected"][0]["reason"] == "superseded_by_later_visible_snapshot"


# ---------------- evidence obligations ----------------
def test_obligation_detection_cues(tmp_path):
    assert not REQUEST_CUE.search("can still book the placement") and not REQUEST_CUE.search("area A still shows audiences")
    assert REQUEST_CUE.search("Decide which still to use") and REQUEST_CUE.search("put instructions earlier in the booth cut")
    t = synth.base_tables()
    t["ads"][0]["media_path"] = "media/starbucks/scheduled-pickup-1094349916323568.mp4"
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 50.0, reason="The slot requires the product to be visible in the opening shot."),
                      synth.limit("ad-limit_2", "scope_1", "ad_1", 50.0, eff="2026-05-20", rep="2026-05-09",
                                  reason="Next window requires a side-on view.")]
    obs = detect(_ev(tmp_path, t))
    assert [(o.purpose, o.ad_id, o.delivery_id, o.trigger["source_id"]) for o in obs] == [("eligibility", "ad_1", "delivery_1", "ad-limit_1")]
    assert detect(_ev(tmp_path / "b")) == []          # text-only ads, no cues -> no forced tool calls


def test_obligation_coverage_grounding_and_fail_closed(tmp_path):
    ev = _ev(tmp_path)
    ob = EvidenceObligation("evob:1", "eligibility", "ad_1", "scope_1", "delivery_1", (0, 5000), "q",
                            {"source_type": "record", "source_id": "ad-limit_1", "field": "reason", "quote": "Approved."})
    good = {"ad_id": "ad_1", "delivery_id": "delivery_1", "requested_window_ms": [0, 5000], "extraction_status": "ok", "observation_status": "ok"}
    assert covers(good, ob) and not covers(good | {"delivery_id": "delivery_9"}, ob) and not covers(good | {"requested_window_ms": [0, 2000]}, ob)
    media = {"media-obs:abc": good | {"observation_id": "media-obs:abc", "observation_text": "runner faces the camera outdoors"}}
    spec = DecisionSpec(case_id="case_900")
    held, res = enforce_obligations(spec, ev, [ob], media)          # satisfied but not cited -> pair held
    assert any(o.id == "unresolved:evob:1" and o.affects.ad_ids == ["ad_1"] for o in held.obligations)
    assert {a["ad_id"] for a in solve(compile_spec(held, ev)).allocations} == {"ad_2"}
    cited = spec.model_copy(update={"obligations": [Obligation(id="ok", summary="footage meets requirement", kind="hard_constraint",
                            sources=[SourceRef(source_type="media", source_id="media-obs:abc", quote="runner faces the camera")])]})
    ok, res2 = enforce_obligations(cited, ev, [ob], media)
    assert grounded(ok, ob) and not any(o.id.startswith("unresolved:") for o in ok.obligations)
    assert not [r for r in validate_spec(ok, ev, media) if r.status == "fail"]


# ---------------- claims ----------------
def test_literal_number_exemptions():
    corpus = "order ahead in the app for $6"
    assert literal_numbers("ad_13 in scope_29 and outcome-report_02", corpus) == []
    assert literal_numbers('the copy says "Order ahead in the app for $6"', corpus) == []
    assert literal_numbers("clicks per 100 playbacks rose", corpus) == []
    assert literal_numbers("costs $3.94 per order at 12%", corpus) == ["$3.94", "12%"]
    assert literal_numbers('copy "buy 2 get 1"', corpus) == ["2", "1"]          # not a verbatim quote of visible text


def test_entity_and_source_binding(tmp_path, ds, sample_requests):
    ev = ds.case_view(sample_requests["case_35"])
    spec = DecisionSpec(case_id="case_35")
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    fm = facts.by_id()
    fid = lambda stat, **e: next(r["id"] for r in facts.rows if r["statistic"] == stat and all(r["entity"].get(k) == v for k, v in e.items()))
    funnel = fid("funnel_count", delivery_id="delivery_521")
    qual = fid("qualifying_outcomes", ad_id="ad_75")
    net = fid("cost_per_outcome", ad_id="ad_76")
    out = {"rationale": f"ad_75 costs {{{{{net}}}}} per drive.",          # ad_76's fact in a sentence about ad_75
           "evidence_refs": [{"source_id": "outcome-report_1041", "detail": f"{{{{{qual}}}}} attended drives"},   # wrong report
                             {"source_id": "outcome-report_1042", "detail": f"{{{{{qual}}}}} attended drives"},
                             {"source_id": "outcome-report_1041", "detail": f"{{{{{funnel}}}}} test drives booked"}]}
    issues = check_fields(out, fm, ev, "")
    assert any("entity_binding" in p for p in issues["rationale"])
    assert "evidence[0].detail" in issues and "evidence[1].detail" not in issues and "evidence[2].detail" not in issues


def test_case12_net_per_dollar_is_a_fact(ds, sample_requests):
    ev = ds.case_view(sample_requests["case_12"])
    spec = normalize_spec(DecisionSpec(case_id="case_12"), ev)
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    vals = {(r["entity"].get("ad_id"), r["entity"].get("scope_id")): r["display"] for r in facts.rows if r["statistic"] == "net_value_per_usd"}
    assert vals[("ad_53", "scope_101")] == "$5.39" and vals[("ad_53", "scope_46")] == "$4.70"


# ---------------- runtime ----------------
def test_rate_limit_attempts_are_distinct_and_gate_cools_down(tmp_path, monkeypatch):
    sink = UsageSink(tmp_path / "usage.jsonl", "run-x")
    gate = RateGate(0)
    p = ClaudeCLIProvider("m", sink=sink, gate=gate, rate_limit_backoff_s=0.01, max_retries=0, exe="unused")   # 429s not bounded by max_retries
    seq = [LLMResult(None, "error", {}, False, error="429"), LLMResult(None, "error", {}, False, error="429"),
           LLMResult({"ok": 1}, "ok", {"output_tokens": 3}, False, resolved_model="m")]
    monkeypatch.setattr(p, "_invoke", lambda *a: seq.pop(0))
    res = p.complete("s", [Message("x")], {"type": "object"}, role="interpret", case_id="case_1")
    recs = [json.loads(l) for l in (tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert res.status == "ok" and [r["status"] for r in recs] == ["error", "error", "ok"] and gate.rate_limit_events == 2
    assert len({r["attempt_id"] for r in recs}) == 3 and [r["retries"] for r in recs] == [0, 1, 2]
    assert res.attempts[-1]["attempt_id"] == recs[-1]["attempt_id"] and all(r["prompt_sha256"] == res.prompt_sha256 for r in recs)


def test_rate_limit_exhaustion_raises(tmp_path, monkeypatch):
    from agent.llm import ProviderUnavailable
    p = ClaudeCLIProvider("m", gate=RateGate(0), rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.2, exe="unused")
    monkeypatch.setattr(p, "_invoke", lambda *a: LLMResult(None, "error", {}, False, error="429"))
    with pytest.raises(ProviderUnavailable):
        p.complete("s", [Message("x")], {"type": "object"}, role="interpret", case_id="c")


def test_checkpoint_integrity(ds, sample_requests, tmp_path):
    from agent.agent import load_checkpoint, run_case, save_case
    res = run_case(ds, sample_requests["case_04"], None, "run-t", None, tmp_path)
    save_case(res, tmp_path / "cases")
    p = tmp_path / "cases" / "case_04.json"
    assert load_checkpoint(p)["output_row"] == json.loads(json.dumps(res.row))
    body = json.loads(p.read_text(encoding="utf-8"))
    body["output_row"]["unallocated_budget_usd"] = 0
    p.write_text(json.dumps(body), encoding="utf-8")
    assert load_checkpoint(p) is None
    p.write_text("{truncated", encoding="utf-8")
    assert load_checkpoint(p) is None


def test_frame_references_are_identifiers_not_claims():
    assert literal_numbers("visible in frames 3-5 and frame #9", "") == []
    assert literal_numbers("frame 9 shows 12 people", "") == ["12"]


def test_authority_cannot_reject_the_only_report(ds, sample_requests):
    from agent.spec import EvidenceAssessment
    ev = ds.case_view(sample_requests["case_01"])     # secondary-report_04 is the only visible (pending) report of its series
    a = EvidenceAssessment(record_id="secondary-report_04", authority="not_authoritative", reason="settles late",
                           sources=[SourceRef(source_type="record", source_id="secondary-report_04")])
    spec = DecisionSpec(case_id="case_01", assessments=[a])
    assert "fidelity.assessment.secondary-report_04" in {r.check_id for r in validate_spec(spec, ev) if r.status == "fail"}
    from agent.interpret import harden
    hardened = harden(spec, [r for r in validate_spec(spec, ev) if r.status == "fail"])
    assert hardened.assessments == [] and compile_spec(hardened, ev).metrics[("ad_12", "scope_29")].secondary_status == "pending"


def test_creative_source_ownership(ds, sample_requests):
    from agent.compose import source_owned_by
    ev = ds.case_view(sample_requests["case_01"])
    assert source_owned_by("video-segment_02", "ad_13", ev, {}) and source_owned_by("delivery_03", "ad_13", ev, {})
    assert not source_owned_by("ad_12", "ad_13", ev, {}) and not source_owned_by("delivery_04", "ad_13", ev, {})
    assert not source_owned_by("media-obs:x", "ad_13", ev, {"media-obs:x": {"ad_id": "ad_12"}})


def test_tracer_preserves_aborted_trace(tmp_path):
    from agent.trace import Tracer
    p = tmp_path / "case_1.jsonl"
    Tracer("r", "case_1", p).emit("case_start", {})
    Tracer("r", "case_1", p).emit("case_start", {})
    assert (tmp_path / "case_1.aborted-1.jsonl").exists() and len(p.read_text().splitlines()) == 1


def test_missing_deliverable_detected(ds, sample_requests):
    from agent.compose import missing_deliverables
    from agent.spec import Deliverable
    ev = ds.case_view(sample_requests["case_01"])
    spec = DecisionSpec(case_id="case_01", deliverables=[Deliverable(id="d1", kind="test_proposal", description="opening test")])
    assert missing_deliverables(spec, {"comparisons": [{"status": "analyzed"}]}, ev)
    assert not missing_deliverables(spec, {"comparisons": [{"status": "proposed"}]}, ev)
