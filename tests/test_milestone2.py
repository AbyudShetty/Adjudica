"""Regression tests for the evaluator-driven fixes (synthetic or sample evidence, no live model)."""
import json

import pytest

from campaign_agent.compose import build_facts, check_fields, entity_mentions, experiment_feasibility, literal_numbers
from campaign_agent.contracts import SourceRef
from campaign_agent.evidence import Dataset
from campaign_agent.interpret import enforce_obligations, ungrounded_feedback
from campaign_agent.llm import LLMResult, Message, ClaudeCLIProvider, RateGate, UsageSink
from campaign_agent.obligations import EvidenceObligation, REQUEST_CUE, covers, detect, grounded
from campaign_agent.optimize import solve
from campaign_agent.spec import (BookingComponent, BookingOption, CapacityLimit, DecisionSpec, ExperimentRequest, Objective, Obligation,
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
    assert ex["headroom_usd"] == max(0, plan.unallocated - 50) and ex["shortfall_usd"] == max(0, 50 - plan.unallocated)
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
    good = {"ad_id": "ad_1", "delivery_id": "delivery_1", "requested_window_ms": [0, 5000], "extraction_status": "ok", "observation_status": "ok",
            "features": [{"feature": "placement approved", "present": "yes"}]}
    assert covers(good, ob) and not covers(good | {"delivery_id": "delivery_9"}, ob) and not covers(good | {"requested_window_ms": [0, 2000]}, ob)
    media = {"media-obs:abc": good | {"observation_id": "media-obs:abc", "observation_text": "runner faces the camera outdoors"}}
    spec = DecisionSpec(case_id="case_900")
    held, res = enforce_obligations(spec, ev, [ob], media)          # satisfied but not cited -> pair held
    assert any(o.id == "unresolved:evob:1" and o.affects.ad_ids == ["ad_1"] for o in held.obligations)
    assert {a["ad_id"] for a in solve(compile_spec(held, ev)).allocations} == {"ad_2"}
    cited = spec.model_copy(update={"obligations": [Obligation(id="ok", summary="footage meets requirement", kind="hard_constraint",
                            sources=[SourceRef(source_type="media", source_id="media-obs:abc", quote="runner faces the camera")])]})
    assert [i for i, _ in ungrounded_feedback(spec, [ob])] == ["evob:1"] and ungrounded_feedback(cited, [ob]) == []   # asked to repair before holding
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
    from campaign_agent.llm import ProviderUnavailable
    p = ClaudeCLIProvider("m", gate=RateGate(0), rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.2, exe="unused")
    monkeypatch.setattr(p, "_invoke", lambda *a: LLMResult(None, "error", {}, False, error="429"))
    with pytest.raises(ProviderUnavailable):
        p.complete("s", [Message("x")], {"type": "object"}, role="interpret", case_id="c")


def test_checkpoint_integrity(ds, sample_requests, tmp_path):
    from campaign_agent.agent import load_checkpoint, run_case, save_case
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
    from campaign_agent.spec import EvidenceAssessment
    ev = ds.case_view(sample_requests["case_01"])     # secondary-report_04 is the only visible (pending) report of its series
    a = EvidenceAssessment(record_id="secondary-report_04", authority="not_authoritative", reason="settles late",
                           sources=[SourceRef(source_type="record", source_id="secondary-report_04")])
    spec = DecisionSpec(case_id="case_01", assessments=[a])
    assert "fidelity.assessment.secondary-report_04" in {r.check_id for r in validate_spec(spec, ev) if r.status == "fail"}
    from campaign_agent.interpret import harden
    hardened = harden(spec, [r for r in validate_spec(spec, ev) if r.status == "fail"])
    assert hardened.assessments == [] and compile_spec(hardened, ev).metrics[("ad_12", "scope_29")].secondary_status == "pending"


def test_creative_source_ownership(ds, sample_requests):
    from campaign_agent.compose import source_owned_by
    ev = ds.case_view(sample_requests["case_01"])
    assert source_owned_by("video-segment_02", "ad_13", ev, {}) and source_owned_by("delivery_03", "ad_13", ev, {})
    assert not source_owned_by("ad_12", "ad_13", ev, {}) and not source_owned_by("delivery_04", "ad_13", ev, {})
    assert not source_owned_by("media-obs:x", "ad_13", ev, {"media-obs:x": {"ad_id": "ad_12"}})


def test_tracer_preserves_aborted_trace(tmp_path):
    from campaign_agent.trace import Tracer
    p = tmp_path / "case_1.jsonl"
    Tracer("r", "case_1", p).emit("case_start", {})
    Tracer("r", "case_1", p).emit("case_start", {})
    assert (tmp_path / "case_1.aborted-1.jsonl").exists() and len(p.read_text().splitlines()) == 1


def test_missing_deliverable_detected(ds, sample_requests):
    from campaign_agent.compose import missing_deliverables
    from campaign_agent.spec import Deliverable
    ev = ds.case_view(sample_requests["case_01"])
    spec = DecisionSpec(case_id="case_01", deliverables=[Deliverable(id="d1", kind="test_proposal", description="opening test")])
    assert missing_deliverables(spec, {"comparisons": [{"status": "analyzed"}]}, ev)
    assert not missing_deliverables(spec, {"comparisons": [{"status": "proposed"}]}, ev)


def test_resume_refuses_provider_switch_and_checkpoints_record_provenance(ds, sample_requests, tmp_path, monkeypatch):
    import types
    import campaign_agent.cli as m
    from campaign_agent.agent import load_checkpoint, run_case, save_case
    res = run_case(ds, sample_requests["case_04"], None, "run-t", None, tmp_path)
    save_case(res, tmp_path / "cases")
    prov = load_checkpoint(tmp_path / "cases" / "case_04.json")["provenance"]
    assert prov["code_sha256"] and prov["policy_version"] and prov["providers"] == []   # deterministic path: no model
    a = types.SimpleNamespace(provider="claude-cli", model=None, reasoning_effort="medium")
    b = types.SimpleNamespace(provider="codex-cli", model=None, reasoning_effort="medium")
    ia, ib = m.run_identity(a, "x.csv"), m.run_identity(b, "x.csv")
    assert ia["model"] == "claude-sonnet-5-5" and ib["model"] == "gpt-6.2-sol" and ia != ib
    assert {k for k in ia if ia[k] != ib[k]} == {"provider", "model", "reasoning_effort"}   # prompts and code are provider-independent


def test_media_observation_ids_are_per_delivery(ds, sample_requests, tmp_path):
    """Same image asset + same question for two different deliveries must produce distinct receipts (regression: id collision)."""
    from campaign_agent.llm import FixtureProvider
    from campaign_agent.media import inspect_media
    ev = ds.case_view(sample_requests["case_32"])        # ad_101/ad_102 are image ads with one delivery each
    prov = FixtureProvider(lambda *a: {"observation_text": "x", "features": [], "uncertainty": "u"})
    o1 = inspect_media(ev, prov, tmp_path, ad_id="ad_102", question="q", delivery_id="delivery_517")
    o2 = inspect_media(ev, prov, tmp_path, ad_id="ad_102", question="q", delivery_id=None)
    assert o1["observation_id"] and o1["observation_id"] != o2["observation_id"]
    assert o1["observation_id"] == inspect_media(ev, prov, tmp_path, ad_id="ad_102", question="q", delivery_id="delivery_517")["observation_id"]


def _ab_tables():
    t = synth.base_tables()
    t["delivery_report"] += [synth.delivery("delivery_5", "scope_1", "ad_1", 30.0)]
    t["outcome_reports"] += [synth.outcome("outcome-report_5", "delivery_5", 6)]
    t["secondary_reports"] += [synth.secondary("secondary-report_5", "delivery_5", 2, 10)]
    ab = lambda arm, d, note: dict(comparison_id="ab-test_9", arm_id=arm, delivery_id=d, assignment_method=note, changed_element="copy line",
                                   held_fixed="audience", reported_on="2026-05-05")
    t["ab_tests"] = [ab("arm_01", "delivery_2", "control"), ab("arm_02", "delivery_1", "treatment"), ab("arm_02", "delivery_5", "second treatment")]
    return t


def test_arm_facts_pool_distinct_deliveries(tmp_path):
    ev = _ev(tmp_path, _ab_tables())
    spec = DecisionSpec(case_id="case_900")
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    arm2 = {r["statistic"]: r for r in facts.rows if r["entity"].get("arm_id") == "arm_02"}
    assert arm2["arm_spend_usd"]["value"] == 80 and arm2["arm_qualifying_outcomes"]["value"] == 16     # 50+30 spend, 10+6 outcomes
    assert (arm2["arm_secondary_numerator"]["value"], arm2["arm_secondary_denominator"]["value"]) == (3, 30)   # 1/20 + 2/10, counts not percentages
    assert arm2["arm_cost_per_outcome"]["value"] == 5 and arm2["arm_cost_per_outcome"]["entity"]["deliveries"] == "delivery_1,delivery_5"
    assert not any("ab-test_9" in r["sources"] for r in facts.rows if r["statistic"].startswith("arm_") and not r["statistic"].startswith("arm_outcome"))
    assert [r["entity"]["delivery_id"] for r in facts.rows if r["statistic"] == "arm_delivery_spend_usd"] == ["delivery_1", "delivery_5"]


def test_excluded_refill_not_pooled_into_arm(tmp_path):
    from campaign_agent.spec import EvidenceAssessment
    ev = _ev(tmp_path, _ab_tables())
    a = EvidenceAssessment(record_id="delivery_5", exclude_from_pooling=True, reason="refill from audience expansion",
                           sources=[SourceRef(source_type="record", source_id="ab-test_9", field="assignment_method")])
    spec = DecisionSpec(case_id="case_900", assessments=[a])
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    arm2 = {r["statistic"]: r["value"] for r in facts.rows if r["entity"].get("arm_id") == "arm_02"}
    assert arm2["arm_spend_usd"] == 50 and arm2["arm_deliveries_excluded"] == 1


def test_evidence_detail_cannot_cite_comparison_row_for_report_numbers(tmp_path):
    ev = _ev(tmp_path, _ab_tables())
    spec = DecisionSpec(case_id="case_900")
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    fid = next(r["id"] for r in facts.rows if r["statistic"] == "arm_qualifying_outcomes" and r["entity"]["arm_id"] == "arm_01")
    out = {"rationale": "", "evidence_refs": [{"source_id": "ab-test_9", "detail": f"{{{{{fid}}}}} outcomes"},
                                              {"source_id": "outcome-report_2", "detail": f"{{{{{fid}}}}} outcomes"}]}
    issues = check_fields(out, facts.by_id(), ev, "")
    assert "evidence[0].detail" in issues and "evidence[1].detail" not in issues


def test_dated_clearance_clause_is_not_a_content_requirement_but_content_clause_is(tmp_path):
    from campaign_agent.obligations import _content_requirement
    r = "London clearance for the new overlay begins 2026-12-10. The existing cut remains approved. The slot requires a side-on view."
    assert _content_requirement(r).group(0).lower() == "side-on"
    assert _content_requirement("London clearance for the new overlay begins 2026-12-10. Media is $23 per arm.") is None


def test_video_with_unknown_served_window_cannot_certify_eligibility():
    ob = EvidenceObligation("evob:1", "eligibility", "ad_1", "scope_1", "delivery_1", None, "q",
                            {"source_type": "record", "source_id": "x", "field": "reason", "quote": "side-on view required"})
    vid = {"ad_id": "ad_1", "delivery_id": "delivery_1", "requested_window_ms": [0, 6000], "extraction_status": "ok", "observation_status": "ok",
           "features": [{"feature": "side-on view", "present": "yes"}]}
    assert not covers(vid, ob)
    img = {k: v for k, v in vid.items() if k != "requested_window_ms"}
    assert covers(img, ob)                     # a still image has no playback window


def test_coverage_flags_uncited_note_terms_and_ignores_cap_amount(tmp_path):
    from campaign_agent.spec import coverage_gaps
    t = synth.base_tables()
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 47.0,
                                  reason="Signed clearance. Media floor is $22 for each arm and setup is $6 once. Allow two days after delivery for reports. Cap is $47.")]
    ev = _ev(tmp_path, t, question="Fund the placement.")
    kinds = {(g["kind"], g["text"]) for g in coverage_gaps(DecisionSpec(case_id="case_900"), ev)}
    assert {("note_amount", "$22"), ("note_amount", "$6"), ("note_duration", "two days"), ("note_fee", "setup"), ("note_fee", "once")} <= kinds
    assert ("note_amount", "$47") not in kinds
    cited = DecisionSpec(case_id="case_900", experiment=ExperimentRequest(
        per_arm_usd="22", one_time_fees_usd="6", reporting_days=2,
        sources=[SourceRef(source_type="record", source_id="ad-limit_1", field="reason",
                           quote="Media floor is $22 for each arm and setup is $6 once. Allow two days after delivery")]))
    left = {g["text"] for g in coverage_gaps(cited, ev)}
    assert not ({"$22", "$6", "two days", "setup", "once"} & left)


def test_spelled_out_counts_satisfy_fidelity(tmp_path):
    t = synth.base_tables()
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 47.0, reason="Allow two days after delivery for the claims review.")]
    ev = _ev(tmp_path, t, question="Fund and test.")
    e = ExperimentRequest(reporting_days=2, sources=[SourceRef(source_type="record", source_id="ad-limit_1", field="reason",
                                                               quote="Allow two days after delivery for the claims review.")])
    assert not [r for r in validate_spec(DecisionSpec(case_id="case_900", experiment=e), ev) if r.status == "fail"]
    bad = e.model_copy(update={"reporting_days": 3})
    assert any(r.check_id.endswith("reporting_days") for r in validate_spec(DecisionSpec(case_id="case_900", experiment=bad), ev) if r.status == "fail")


def test_mention_of_existing_cut_is_not_a_content_requirement():
    from campaign_agent.obligations import _content_requirement
    r = ("London clearance for the new overlay begins 2026-12-10. The existing booth cut remains approved for rollout. "
         "Media is $23 per arm. The slot requires a side-on view of the product.")
    assert _content_requirement(r).group(0).lower() == "side-on"
    assert _content_requirement("The existing booth cut remains approved for rollout. Media is $23 per arm.") is None
    for ok in ["The fit placement requires a side-on view that shows the clip.", "The still must visibly show a light upper.",
               "An isolated pack shot cannot fill this reservation.", "The meal-planning placement is cleared only for a playback window with the table visible.",
               "A window that shows only the prompt is insufficient."]:
        assert _content_requirement(ok) is not None, ok


def test_image_ad_with_two_deliveries_has_one_eligibility_obligation(tmp_path):
    t = synth.base_tables()
    t["ads"][0]["media_path"] = "media/amul/x.jpg"
    t["delivery_report"].append(synth.delivery("delivery_6", "scope_1", "ad_1", 20.0))
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 50.0, reason="The slot requires the store address to be visible.")]
    obs = [o for o in detect(_ev(tmp_path, t)) if o.purpose == "eligibility"]
    assert len(obs) == 1 and obs[0].ad_id == "ad_1"
    t["ads"][0]["media_path"] = "media/amul/x.mp4"
    assert len([o for o in detect(_ev(tmp_path / "v", t)) if o.purpose == "eligibility"]) == 2     # a video: per delivered window


def test_comparison_row_cannot_back_report_numbers_but_core_refs_supply_them(tmp_path):
    from campaign_agent.compose import core_refs
    ev = _ev(tmp_path, _ab_tables())
    spec = DecisionSpec(case_id="case_900")
    model = compile_spec(spec, ev)
    plan = solve(model)
    facts, _ = build_facts(ev, spec, model, plan, {}, [])
    ids = {sid for sid, _ in core_refs(ev, plan, model, facts)}
    assert {"outcome-report_2", "outcome-report_1"} <= ids       # the arm-level reports are cited directly


def test_text_only_providers_are_refused_unless_allowed(capsys):
    import argparse
    import campaign_agent.cli as m
    from campaign_agent.llm import AntigravityCLIProvider, ClaudeCLIProvider, CodexCLIProvider, CopilotCLIProvider
    for name, cls in {"antigravity-cli": AntigravityCLIProvider, "claude-cli": ClaudeCLIProvider,
                      "codex-cli": CodexCLIProvider, "copilot-cli": CopilotCLIProvider}.items():
        assert (name in m.TEXT_ONLY) == (not cls(exe="x").capabilities().images)
    args = argparse.Namespace(requests="sample", provider="antigravity-cli", allow_text_only=False, allow_scored=False)
    assert m.cmd_run(args) == 2 and "cannot inspect images" in capsys.readouterr().err


def test_option_ids_are_identifiers_and_options_are_named_by_their_ads(ds, sample_requests):
    # booking option ids such as "dallas-ad-28" are spec labels, not numeric claims
    assert literal_numbers("Book dallas-ad-28 over dallas-ad-29.", "", ["dallas-ad-28", "dallas-ad-29"]) == []
    assert literal_numbers("Book dallas-ad-28 for 28 orders.", "", ["dallas-ad-28"]) == ["28"]
    ev = ds.case_view(sample_requests["case_01"])
    fact = {"entity": {"option_id": "dallas-ad-28"}}
    assert not entity_mentions(fact, "ad_28 projects more orders", ev)
    assert entity_mentions(fact, "ad_28 projects more orders", ev, {"dallas-ad-28": ["ad_28"]})


def test_limit_runs_only_n_pending_cases_and_resume_finishes_the_rest(tmp_path, monkeypatch, capsys):
    import argparse
    import campaign_agent.cli as m
    monkeypatch.setattr(m, "CODE", tmp_path)
    base = dict(requests="sample", provider="none", allow_text_only=False, allow_scored=False, cases="case_01,case_02,case_03", cases_file=None,
                resume=None, allow_identity_change=False, worker_label=None, finalize=False, concurrency=1, model=None, reasoning_effort="medium",
                timeout=60, min_interval=0, rate_limit_backoff=1, max_rate_limit_wait=1, dev_cache=False, limit=2)
    assert m.cmd_run(argparse.Namespace(**base)) == 1                    # incomplete: only 2 of 3 ran
    run_id = next((tmp_path / "runs").iterdir()).name
    assert len(list((tmp_path / "runs" / run_id / "cases").glob("*.json"))) == 2
    manifest = json.loads((tmp_path / "runs" / run_id / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["model_config"]["environment"]["python"] and manifest["model_config"]["environment"]["numpy"]
    assert m.cmd_run(argparse.Namespace(**(base | {"resume": run_id, "limit": None}))) == 0
    assert len(list((tmp_path / "runs" / run_id / "cases").glob("*.json"))) == 3


def test_test_facts_cite_the_signed_note_that_supplies_their_inputs(tmp_path):
    ev = _ev(tmp_path, as_of="2026-01-27", question="test slot opens 2026-01-28, $22 each arm, $6 setup once, 15 per arm, 34 available, "
                                                   "18 assigned per arm per day, two review days, result by 2026-01-31")
    note = SourceRef(source_type="record", source_id="ad-limit_77", field="reason", quote="The agreed media floor is $22 for each arm")
    e = ExperimentRequest(per_arm_usd="22", one_time_fees_usd="6", result_date="2026-01-31", earliest_start_date="2026-01-28",
                          min_units_per_arm=15, available_units_per_arm=34, assignments_per_arm_per_day=18, reporting_days=2, sources=[rq("$22 each arm"), note])
    spec = DecisionSpec(case_id="case_900", experiment=e)
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    cost = next(r for r in facts.rows if r["statistic"] == "test_estimated_cost_usd")
    assert cost["sources"] == ["case_900", "ad-limit_77"]


def test_authority_cannot_discard_the_latest_pending_report_without_a_supersession_reason(tmp_path):
    from campaign_agent.spec import EvidenceAssessment
    t = synth.base_tables()
    t["secondary_reports"] += [synth.secondary("secondary-report_97", "delivery_1", 2, 50, on="2026-05-05"),
                               synth.secondary("secondary-report_98", "delivery_1", None, None, on="2026-05-06", settles="2026-05-10")]
    ev = _ev(tmp_path, t, question="If the latest audit is pending, defer that ad. The signed review replaces the earlier snapshot.")

    def failed(reason, quote):
        a = EvidenceAssessment(record_id="secondary-report_98", authority="not_authoritative", reason=reason,
                               sources=[SourceRef(source_type="request", source_id="case_900", field="question", quote=quote)])
        return "fidelity.assessment.secondary-report_98" in {r.check_id for r in validate_spec(DecisionSpec(case_id="case_900", assessments=[a]), ev) if r.status == "fail"}
    assert failed("latest audit is pending, so ignore it", "If the latest audit is pending, defer that ad.")        # the case_189 failure
    assert not failed("the signed review replaces it", "The signed review replaces the earlier snapshot.")


def test_proposed_tests_need_a_decision_rule_and_duplicates_collapse(ds, sample_requests):
    from campaign_agent.compose import dedupe_proposals
    full = {"status": "proposed", "arms": ["a", "b"], "varied": ["x"], "held_fixed": ["y"], "decision_rule": "switch only if both improve"}
    partial = {"status": "proposed", "arms": ["a", "b"], "varied": ["x"], "held_fixed": ["y"]}
    other = {"status": "proposed", "arms": ["a", "c"], "varied": ["x"], "held_fixed": ["y"], "decision_rule": "r"}
    assert dedupe_proposals([partial, full]) == [full] and dedupe_proposals([full, partial]) == [full]
    assert dedupe_proposals([partial, other]) == [partial, other]
    ev = ds.case_view(sample_requests["case_01"])
    issues = check_fields({"comparisons": [partial], "rationale": "", "creative_recommendations": [], "evidence_refs": []}, {}, ev, "")
    assert issues == {"comparison[0].decision_rule": ["proposed test lacks decision_rule"]}


def test_no_source_file_contains_control_characters():
    """A mangled regex escape (e.g. \b written as a backspace) once hid inside a pattern and silently disabled a check."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    bad = [str(p.relative_to(root)) for pattern in ("campaign_agent/*.py", "evaluator/*.py", "tests/*.py", "evaluator/tests/*.py", "scripts/*.py", "prompts/*.md")
           for p in root.glob(pattern) if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", p.read_text(encoding="utf-8"))]
    assert bad == []


def test_arm_facts_cite_outcome_reports_for_counts_and_secondary_reports_for_rates(ds, sample_requests):
    ev = ds.case_view(sample_requests["case_01"])
    spec = DecisionSpec(case_id="case_01")
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    arm = [r for r in facts.rows if r["statistic"].startswith("arm_")]
    outcome_side = [r for r in arm if r["statistic"] in ("arm_spend_usd", "arm_qualifying_outcomes", "arm_cost_per_outcome")]
    rate_side = [r for r in arm if r["statistic"] in ("arm_secondary_rate_pct", "arm_secondary_numerator", "arm_secondary_denominator")]
    assert outcome_side and rate_side
    assert not any(s.startswith("secondary-report_") for r in outcome_side for s in r["sources"])
    assert not any(s.startswith("outcome-report_") for r in rate_side for s in r["sources"])


# ---- bounded pending cohort (case_642 class): a partly adjudicated cohort with a stated worst case ----
BOUND_Q = "The audit cohort is fixed at 100. 95 are adjudicated with 3 returns; 5 are unresolved and each can add at most one return."


def _bound_ev(tmp_path):
    t = synth.base_tables()
    t["secondary_reports"][0] = synth.secondary("secondary-report_1", "delivery_1", None, 100, settles="2026-05-20")
    return _ev(tmp_path, t, question=BOUND_Q)


def _bound_spec(known=3, extra=5):
    from campaign_agent.spec import EvidenceAssessment
    a = EvidenceAssessment(record_id="secondary-report_1", known_numerator=known, max_additional=extra, reason="3 returns among the 95 adjudicated, 5 unresolved",
                           sources=[rq(BOUND_Q)])
    return DecisionSpec(case_id="case_900", assessments=[a])


def _funds(model, ad="ad_1"):
    return any(a["ad_id"] == ad for a in solve(model).allocations)


def test_a_worst_case_that_meets_the_limit_clears_the_gate_while_the_report_stays_pending(tmp_path):
    ev = _bound_ev(tmp_path)
    assert not _funds(compile_spec(DecisionSpec(case_id="case_900"), ev))               # no stated bound: pending holds the pair
    spec = _bound_spec()                                                               # worst case 8/100 = 8% <= 10%
    assert not [r for r in validate_spec(spec, ev) if r.status == "fail"]
    model = compile_spec(spec, ev)
    m = model.metrics[("ad_1", "scope_1")]
    assert m.secondary_status == "pending" and m.meets_limit is None and m.numerator is None   # never reported as confirmed
    assert m.bound["known"] == 3 and m.bound["max_add"] == 5 and m.bound_clears is True
    assert _funds(model)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    stat = {r["statistic"]: r["display"] for r in facts.rows if r["entity"].get("ad_id") == "ad_1" and r["statistic"].startswith("bound_")}
    assert stat["bound_additional_tolerable_count"] == "7" and stat["bound_high_rate_pct"].startswith("8") and "bound_low_rate_pct" in stat


def test_a_worst_case_that_breaches_the_limit_keeps_the_pair_held(tmp_path):
    ev = _bound_ev(tmp_path)
    model = compile_spec(_bound_spec(known=3, extra=8), ev)                            # 11% > 10%
    assert model.metrics[("ad_1", "scope_1")].bound_clears is False and not _funds(model)


def test_a_count_bound_must_be_stated_in_the_cited_text_and_fit_the_cohort(tmp_path):
    ev = _bound_ev(tmp_path)
    def failed(spec):
        return {r.check_id for r in validate_spec(spec, ev) if r.status == "fail"}
    assert "fidelity.bound.secondary-report_1" in failed(_bound_spec(known=3, extra=2))     # "2" is not in the text
    assert "fidelity.bound.secondary-report_1" in failed(_bound_spec(known=98, extra=5))   # exceeds the cohort and the text
    other = _ev(tmp_path / "x", question=BOUND_Q)                                        # confirmed report: a bound does not apply
    assert any(r.check_id == "fidelity.bound.secondary-report_1" for r in validate_spec(_bound_spec(), other) if r.status == "fail")


def test_evaluator_applies_the_same_bound_independently():
    from evaluator.decisions import bound_clears
    q = {"case_id": "case_900", "question": BOUND_Q, "secondary_operator": "<=", "secondary_limit_pct": "10"}
    row = {"report_id": "r1", "numerator": None, "denominator": 100, "window_days": 3, "settles_on": "2026-05-20"}
    quote = {"source_type": "request", "source_id": "case_900", "quote": BOUND_Q}

    def run(known=3, extra=5, request=q, rows=None, sources=(quote,), reason=""):
        spec = {"assessments": [{"record_id": "r1", "known_numerator": known, "max_additional": extra, "reason": reason, "sources": list(sources)}]}
        return bound_clears(request, spec, rows or [(row, "pending")])
    assert run() is True and run(known=3, extra=8) is None            # 8 unresolved is not what the text states
    assert run(known=0, extra=0, reason="0 known, 0 additional, denominator 100") is None   # the case 643 mutation: invented counts, reason as proof
    assert run(known=5, extra=3) is None and run(known=0, extra=5) is None and run(known=-1, extra=5) is None   # swapped roles, wrong known, negative
    assert run(request=q | {"secondary_operator": ">="}) is None                               # floors never use a bound
    assert run(rows=[(dict(row, settles_on=None), "pending")]) is None                          # not genuinely pending
    assert run(rows=[(row, "pending"), (dict(row, report_id="r2", numerator=1, window_days=7), "confirmed")]) is None   # mixed windows
    assert run(sources=[dict(quote, quote="not in the request")]) is None
    assert bound_clears(q, {}, [(row, "pending")]) is None


def test_the_agent_rejects_invented_pending_bounds(tmp_path):
    from campaign_agent.spec import EvidenceAssessment

    base = _bound_ev(tmp_path)

    def problems(known, extra, reason="", sources=None, ev=None):
        ev = ev or base
        a = EvidenceAssessment(record_id="secondary-report_1", known_numerator=known, max_additional=extra, reason=reason, sources=sources or [rq(BOUND_Q)])
        return {r.check_id for r in validate_spec(DecisionSpec(case_id="case_900", assessments=[a]), ev) if r.status == "fail"}
    bad = "fidelity.bound.secondary-report_1"
    assert bad not in problems(3, 5)
    assert bad in problems(0, 0, reason="0 known, 0 additional, denominator 100")      # invented counts
    assert bad in problems(5, 3) and bad in problems(0, 5) and bad in problems(-1, 5)    # roles swapped, wrong known, negative
    assert bad in problems(3, 5, sources=[SourceRef(source_type="request", source_id="case_900", field="question", quote="not in the request")])
    t = synth.base_tables()
    t["secondary_reports"][0] = synth.secondary("secondary-report_1", "delivery_1", None, 100)      # no settlement date: unavailable, not pending
    assert bad in problems(3, 5, ev=_ev(tmp_path / "y", t, question=BOUND_Q))
    floor = _ev(tmp_path / "z", _bound_tables(), question=BOUND_Q, secondary_operator=">=")
    assert bad in problems(3, 5, ev=floor)


def _bound_tables():
    t = synth.base_tables()
    t["secondary_reports"][0] = synth.secondary("secondary-report_1", "delivery_1", None, 100, settles="2026-05-20")
    return t


def test_settlement_date_fact_cites_only_the_report_that_settles(tmp_path):
    ev = _bound_ev(tmp_path)                       # secondary-report_1 settles 2026-05-20; the outcome report does not
    spec = _bound_spec()
    model = compile_spec(spec, ev)
    facts, _ = build_facts(ev, spec, model, solve(model), {}, [])
    row = next(r for r in facts.rows if r["statistic"] == "pending_report_settles_on" and r["entity"]["ad_id"] == "ad_1")
    assert row["sources"] == ["secondary-report_1"]


def test_authority_overrides_and_exclusions_need_support_in_the_quoted_text(tmp_path):
    """Review D03: the model's own reason is not proof; promoting an older report or excluding a delivery needs cited support."""
    from campaign_agent.spec import EvidenceAssessment
    t = synth.base_tables()
    t["secondary_reports"] += [synth.secondary("secondary-report_97", "delivery_1", 2, 50, on="2026-05-05"),
                               synth.secondary("secondary-report_98", "delivery_1", None, None, on="2026-05-06", settles="2026-05-10")]
    ev = _ev(tmp_path, t, question="Use the latest report. The Spanish and English arms used the same video.")

    def failed(rid, quote, **kw):
        a = EvidenceAssessment(record_id=rid, reason=kw.pop("reason", "because"), sources=[rq(quote)], **kw)
        return f"fidelity.assessment.{rid}" in {r.check_id for r in validate_spec(DecisionSpec(case_id="case_900", assessments=[a]), ev) if r.status == "fail"}
    assert failed("secondary-report_98", "Use the latest report.", authority="not_authoritative", reason="This audit was withdrawn")   # reason alone
    assert failed("secondary-report_97", "Use the latest report.", authority="controlling", maturity="final")                          # promote the older one
    assert failed("delivery_1", "The Spanish and English arms used the same video.", exclude_from_pooling=True)                       # unrelated quote
    assert not failed("delivery_1", "Use the latest report.", exclude_from_pooling=False)


def test_inactive_replacement_caps_do_not_remove_the_live_cap():
    from campaign_agent.spec import SpendCap, _select_cap_versions
    live = SpendCap(id="cap_a", group="g", selector=Selector(), bound_usd="135", approval="approved", published_on="2026-05-01", effective_on="2026-05-01",
                    sources=[SourceRef(source_type="request", source_id="c", field="question", quote="q")])
    for kw in (dict(approval="unapproved"), dict(effective_on="2027-01-01")):
        repl = live.model_copy(update=dict(id="cap_b", supersedes=["cap_a"]) | kw)
        assert [c.id for c in _select_cap_versions([live, repl], "2026-05-19", [])] == ["cap_a"]


def test_a_stated_cap_that_never_reached_the_spec_is_reported(tmp_path):
    """Review D04 (case 333): an empty spec left the shared $135 cap unencoded; the plan then funded up to the budget."""
    from campaign_agent.spec import SpendCap, uncovered_caps
    ev = _ev(tmp_path, question="The shared cap covers ad_1 and ad_2 together. The shared cap effective on 2026-05-18 is $85.", budget_usd="100")
    assert [u["amount"] for u in uncovered_caps(DecisionSpec(case_id="case_900"), ev)] == ["$85"]
    cap = SpendCap(id="c1", group="g", selector=Selector(), bound_usd="85", sources=[rq("The shared cap effective on 2026-05-18 is $85.")])
    assert uncovered_caps(DecisionSpec(case_id="case_900", spend_caps=[cap]), ev) == []


def test_bookings_obey_zero_capacity_and_per_placement_rate_gates(tmp_path):
    """Review D05: the booking form skipped checks a divisible placement gets."""
    t = synth.base_tables()
    t["ad_limits"] = [synth.limit("ad-limit_1", "scope_1", "ad_1", 60.0, capacity=0)]
    ev = _ev(tmp_path, t, question="Book the $50 block on ad_1.")
    b = BookingOption(id="B1", ad_id="ad_1", scope_id="scope_1", price_usd="50", projection="floor_hist_rate", sources=[rq("Book the $50 block on ad_1.")])
    held = compile_spec(DecisionSpec(case_id="case_900", mode="bookings_only", bookings=[b]), ev)
    assert not held.candidates and any("zero remaining capacity" in w for g in held.gate_log for w in g.get("why", []))
    ok = ev  # without the zero-capacity limit the same booking is funded
    t2 = synth.base_tables()
    ev2 = _ev(tmp_path / "ok", t2, question="Book the $50 block on ad_1.")
    assert compile_spec(DecisionSpec(case_id="case_900", mode="bookings_only", bookings=[b]), ev2).candidates
    floor = RateConstraint(id="r1", aggregation="per_placement", operator="<=", limit_pct="2", basis="projected", selector=Selector(),
                           sources=[rq("Book the $50 block on ad_1.")])   # projected 1/20 history = 5% > 2%
    gated = compile_spec(DecisionSpec(case_id="case_900", mode="bookings_only", bookings=[b], rate_constraints=[floor]), ev2)
    assert not gated.candidates


def test_an_all_unclear_observation_does_not_satisfy_an_eligibility_obligation(tmp_path):
    """Reviews D06 (passes 1 and 2): an observed window says where the model looked, not what the placement requires."""
    ob = EvidenceObligation(id="ob1", purpose="eligibility", ad_id="ad_1", scope_id="scope_1", delivery_id="delivery_1", window_ms=None,
                            question="q", trigger={"quote": "The rider must be holding the wrapped bar"})
    seen = {"ad_id": "ad_1", "delivery_id": "delivery_1", "extraction_status": "ok", "observation_status": "ok"}
    feat = lambda *fs: seen | {"features": [{"feature": n, "present": p} for n, p in fs]}
    assert not covers(feat(("rider holding bar", "unclear")), ob) and not covers(feat(), ob) and not covers(seen, ob)   # unclear, empty, key missing
    assert not covers(feat(("camera present", "yes"), ("rider holding bar", "unclear")), ob)    # an unrelated definite answer is not the requirement
    assert covers(feat(("rider holding bar", "no")), ob)                                       # a definite answer on the required feature (the pair is then excluded)
    assert covers(feat(("camera present", "yes"), ("wrapped bar visible", "yes")), ob)



def test_resume_refuses_a_changed_case_selection_and_records_accepted_overrides(tmp_path, monkeypatch):
    """Review F04: a silent subset change must not reuse a run directory; an accepted override leaves a run-level record."""
    import argparse
    import campaign_agent.cli as m
    monkeypatch.setattr(m, "CODE", tmp_path)
    base = dict(requests="sample", provider="none", allow_text_only=False, allow_scored=False, cases="case_01,case_02", cases_file=None,
                resume=None, allow_identity_change=False, worker_label=None, finalize=False, concurrency=1, model=None, reasoning_effort="medium",
                timeout=60, min_interval=0, rate_limit_backoff=1, max_rate_limit_wait=1, dev_cache=False, limit=1)
    m.cmd_run(argparse.Namespace(**base))
    run_id = next((tmp_path / "runs").iterdir()).name
    assert m.cmd_run(argparse.Namespace(**(base | {"resume": run_id, "cases": "case_01"}))) == 2          # different case list
    assert not (tmp_path / "runs" / run_id / "identity_transitions.jsonl").exists()
    m.cmd_run(argparse.Namespace(**(base | {"resume": run_id, "cases": "case_01", "allow_identity_change": True})))
    assert "case selection" in (tmp_path / "runs" / run_id / "identity_transitions.jsonl").read_text(encoding="utf-8")


# ---- second review pass: reproductions turned into regressions (normal validation / lowering paths) ----
def test_pass2_bound_ignores_numbers_from_unrelated_sentences_and_matches_quotes_loosely(tmp_path):
    q = "The audit cohort is fixed at 100. 98 are adjudicated with 1 return; 2 are unresolved and each can add at most one return. The creative had 0 image edits."
    t = synth.base_tables()
    t["secondary_reports"][0] = synth.secondary("secondary-report_1", "delivery_1", None, 100, settles="2026-05-20")
    ev = _ev(tmp_path, t, question=q, secondary_limit_pct="3")
    from campaign_agent.spec import EvidenceAssessment

    def failed(known, quote):
        a = EvidenceAssessment(record_id="secondary-report_1", known_numerator=known, max_additional=2, reason="r", sources=[rq(quote)])
        return "fidelity.bound.secondary-report_1" in {r.check_id for r in validate_spec(DecisionSpec(case_id="case_900", assessments=[a]), ev) if r.status == "fail"}
    assert failed(0, "The creative had 0 image edits.")              # the zero is borrowed from an unrelated sentence
    assert failed(0, "98 are adjudicated with 1 return")             # even with a genuine cohort quote
    assert not failed(1, "98 are adjudicated with 1 return")
    assert not failed(1, "98  ARE adjudicated with 1 return")        # capitalisation and spacing do not matter


def test_pass2_authority_needs_the_records_own_series_and_obeys_latest_only(tmp_path):
    from campaign_agent.spec import EvidenceAssessment
    t = synth.base_tables()
    t["secondary_reports"] += [synth.secondary("secondary-report_97", "delivery_1", 2, 50, on="2026-05-05"),
                               synth.secondary("secondary-report_98", "delivery_1", None, None, on="2026-05-06", settles="2026-05-10")]
    ev = _ev(tmp_path, t, question="Use its latest published snapshot even if reconciliation is pending. The two batches had mutually exclusive subjects.")

    def failed(rid, quote, source_id=None, **kw):
        ref = SourceRef(source_type="record", source_id=source_id, field="measurement_definition", quote=quote) if source_id else rq(quote)
        a = EvidenceAssessment(record_id=rid, reason="r", sources=[ref], **kw)
        return f"fidelity.assessment.{rid}" in {r.check_id for r in validate_spec(DecisionSpec(case_id="case_900", assessments=[a]), ev) if r.status == "fail"}
    assert failed("secondary-report_97", "Use its latest published snapshot even if reconciliation is pending.", authority="controlling")   # latest-only wins, "reconciliation" is no cue
    assert failed("delivery_1", "The two batches had mutually exclusive subjects.", exclude_from_pooling=True)                               # "exclusive" is not "excluded"
    assert failed("secondary-report_98", "Signed review replacing the cumulative snapshot", source_id="outcome-report_2", authority="not_authoritative")   # another delivery's report


def test_pass2_a_cited_cap_is_not_an_enforced_cap_and_history_is_not_a_current_cap(tmp_path):
    from campaign_agent.spec import SpendCap, uncovered_caps
    q = "The shared cap published and effective on 2026-05-12 was $158. The shared cap published and effective on 2026-05-18 is $135."
    ev = _ev(tmp_path, question=q, budget_usd="150")
    objective_only = DecisionSpec(case_id="case_900")
    objective_only.objective.sources = [rq("The shared cap published and effective on 2026-05-18 is $135.")]
    assert [u["amount"] for u in uncovered_caps(objective_only, ev)] == ["$135"]          # a citation alone enforces nothing
    cap = SpendCap(id="c2", group="g", selector=Selector(), bound_usd="135", sources=[rq("The shared cap published and effective on 2026-05-18 is $135.")])
    assert uncovered_caps(DecisionSpec(case_id="case_900", spend_caps=[cap]), ev) == []   # the superseded $158 needs no typed cap


def test_pass2_supersession_links_must_name_an_earlier_version_of_the_same_cap():
    from campaign_agent.spec import SpendCap, _select_cap_versions
    src = [SourceRef(source_type="request", source_id="c", field="question", quote="q")]
    old = SpendCap(id="old", group="g", selector=Selector(), bound_usd="158", published_on="2026-05-12", effective_on="2026-05-12", sources=src)
    new = SpendCap(id="new", group="g", selector=Selector(), bound_usd="135", published_on="2026-05-18", effective_on="2026-05-18",
                   supersedes=["new", "old"], sources=src)
    assert [c.id for c in _select_cap_versions([old, new], "2026-05-19", [])] == ["new"]             # self-link ignored, real link honoured
    newer = SpendCap(id="newer", group="g", selector=Selector(), bound_usd="120", published_on="2026-05-30", effective_on="2026-05-30", supersedes=["new"], sources=src)
    old_bad = old.model_copy(update={"supersedes": ["new"]})                                         # an older version cannot supersede a later one
    assert [c.id for c in _select_cap_versions([old_bad, new, newer], "2026-05-19", [])] == ["new"]


def test_pass2_a_rate_override_replaces_the_request_gate_only_where_it_governs(tmp_path):
    t = synth.base_tables()
    t["secondary_reports"][0] = synth.secondary("secondary-report_1", "delivery_1", None, None, settles="2026-05-20")   # ad_1 pending
    ev = _ev(tmp_path, t, question="Fund the best placement.")
    only_ad2 = RateConstraint(id="r1", aggregation="per_placement", operator="<=", limit_pct="10", replaces_request_default=True,
                              selector=Selector(ad_ids=["ad_2"]), sources=[rq("Fund the best placement.")])
    model = compile_spec(DecisionSpec(case_id="case_900", rate_constraints=[only_ad2]), ev)
    assert all(c.ad_id != "ad_1" for c in model.candidates)       # ad_1 is outside the override: the request gate still holds it


def test_pass2_providers_require_a_completed_turn_and_a_clean_exit():
    import json as _j, types
    import campaign_agent.llm as llm
    from campaign_agent.llm import CodexCLIProvider, CopilotCLIProvider, ProviderUnavailable, RateGate
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    msg = {"type": "item.completed", "item": {"id": "i", "type": "agent_message", "text": '{"n": 1}', "phase": "final_answer"}}
    run = lambda out, rc: (lambda *a, **k: types.SimpleNamespace(stdout=out, stderr="", returncode=rc))
    p = CodexCLIProvider(gate=RateGate(0), exe="x", max_retries=0, rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.1)
    with __import__("pytest").MonkeyPatch.context() as mp:
        mp.setattr(llm.subprocess, "run", run(_j.dumps(msg) + "\n", 0))      # a message but no turn.completed
        with __import__("pytest").raises(ProviderUnavailable):
            p.complete("s", [llm.Message("x")], schema, role="t", case_id=None)
        c = CopilotCLIProvider(gate=RateGate(0), exe="x", max_retries=0, rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.1)
        mp.setattr(llm.subprocess, "run", run(_j.dumps({"type": "assistant.message", "data": {"content": '{"n": 1}'}}) + "\n", 1))   # exit 1
        with __import__("pytest").raises(ProviderUnavailable):
            c.complete("s", [llm.Message("x")], schema, role="t", case_id=None)


def test_pass2_budget_and_capacity_relaxation_and_mixed_precision_timestamps():
    from campaign_agent.optimize import relaxation_effects, solve
    from tests.test_optimize import alloc, div, model
    m = model([div("A", 6)], [], 100)                                    # only the budget limits A
    assert relaxation_effects(m, solve(m)) == {"budget": True}
    from evaluator.semantics import timestamp_slacks
    assert timestamp_slacks("00:00.0-00:03.049") == [50, 0]               # each value keeps its own precision
    assert timestamp_slacks("00:01-00:03") == [999, 999]


def test_pass2_experiment_cue_catches_design_requests():
    from evaluator.semantics import EXPERIMENT
    assert EXPERIMENT.search("Design an assignment plan for the next creative test.")
    assert not EXPERIMENT.search("Review the A/B report and the completed test drive.")
