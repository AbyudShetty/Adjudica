"""DecisionSpec validation (references, fidelity, coverage) and lowering semantics on synthetic evidence."""
from campaign_agent.contracts import SourceRef
from campaign_agent.evidence import Dataset
from campaign_agent.optimize import solve
from campaign_agent.spec import (BookingOption, CommercialTerm, DecisionSpec, ExclusiveGroup, MinEvidence, Obligation, Prohibition,
                        RateConstraint, Selector, SpendCap, compile_spec, coverage_gaps, validate_spec)
from tests import synth

Q = ("Fund the next $100. A shared cap covers ad_1 and ad_2 together: published and effective on 2026-05-02 $90; "
     "published and effective on 2026-05-09 $70. Require at least 12 confirmed outcomes before funding an unproven option. "
     "The account-wide return rate must stay at or below 10%.")


def _ev(tmp_path, tables=None, **req):
    root = synth.build(tmp_path / "ds", tables or synth.base_tables(), [synth.request(**({"question": Q} | req))])
    ds = Dataset(root)
    return ds.case_view(ds.requests("requests.csv")[0])


def rq(quote, field="question"):
    return SourceRef(source_type="request", source_id="case_900", field=field, quote=quote)


def fails(results):
    return {r.check_id for r in results if r.status == "fail"}


def caps():
    return [SpendCap(id="cap_v1", group="shared_1_2", selector=Selector(ad_ids=["ad_1", "ad_2"]), bound_usd="90",
                     published_on="2026-05-02", effective_on="2026-05-02", sources=[rq("published and effective on 2026-05-02 $90")]),
            SpendCap(id="cap_v2", group="shared_1_2", selector=Selector(ad_ids=["ad_1", "ad_2"]), bound_usd="70",
                     published_on="2026-05-09", effective_on="2026-05-09", sources=[rq("published and effective on 2026-05-09 $70")])]


def test_valid_spec_passes_and_dated_shared_cap_applies_latest_version(tmp_path):
    ev = _ev(tmp_path)
    spec = DecisionSpec(case_id="case_900", spend_caps=caps())
    assert not fails(validate_spec(spec, ev))
    plan = solve(compile_spec(spec, ev))
    assert plan.total == 70 and plan.unallocated == 30          # v2 ($70) in force at cutoff 2026-05-10
    assert "cap:cap_v2" in plan.binding


def test_future_effective_cap_version_not_current(tmp_path):
    ev = _ev(tmp_path, question=Q.replace("2026-05-09 $70", "2026-05-11 $70"))
    spec = DecisionSpec(case_id="case_900", spend_caps=[caps()[0], caps()[1].model_copy(update={
        "published_on": "2026-05-09", "effective_on": "2026-05-11",
        "sources": [rq("published and effective on 2026-05-11 $70")]})])
    plan = solve(compile_spec(spec, ev))
    assert plan.total == 90


def test_future_published_cap_rejected(tmp_path):
    ev = _ev(tmp_path, question=Q.replace("2026-05-09 $70", "2026-05-11 $70"))
    bad = caps()[1].model_copy(update={"published_on": "2026-05-11", "effective_on": "2026-05-11",
                                       "sources": [rq("published and effective on 2026-05-11 $70")]})
    assert "temporal.cap.cap_v2" in fails(validate_spec(DecisionSpec(case_id="case_900", spend_caps=[bad]), ev))


def test_quote_must_be_verbatim_and_amount_stated(tmp_path):
    ev = _ev(tmp_path)
    wrong_quote = caps()[0].model_copy(update={"sources": [rq("shared cap of $95")]})
    wrong_amount = caps()[0].model_copy(update={"bound_usd": "95"})
    assert "ref.cap.cap_v1" in fails(validate_spec(DecisionSpec(case_id="case_900", spend_caps=[wrong_quote]), ev))
    assert "fidelity.cap.cap_v1.bound_usd" in fails(validate_spec(DecisionSpec(case_id="case_900", spend_caps=[wrong_amount]), ev))


def test_inverted_comparator_with_correct_quote_detected(tmp_path):
    ev = _ev(tmp_path)
    r = RateConstraint(id="acct", aggregation="portfolio", operator=">=", limit_pct="10",
                       sources=[rq("must stay at or below 10%")])
    assert "fidelity.rate.acct.operator" in fails(validate_spec(DecisionSpec(case_id="case_900", rate_constraints=[r]), ev))


def test_wrong_scope_or_peer_selector_rejected(tmp_path):
    ev = _ev(tmp_path)
    p1 = Prohibition(id="p", selector=Selector(scope_ids=["scope_77"]), reason="x", sources=[rq("Fund the next $100.")])
    p2 = Prohibition(id="q", selector=Selector(ad_ids=["ad_9"]), reason="peer", sources=[rq("Fund the next $100.")])
    f = fails(validate_spec(DecisionSpec(case_id="case_900", prohibitions=[p1, p2]), ev))
    assert {"selector.prohibition.p", "selector.prohibition.q"} <= f


def test_coverage_detects_omitted_binding_constraints(tmp_path):
    ev = _ev(tmp_path)
    gaps = {g["text"] for g in coverage_gaps(DecisionSpec(case_id="case_900"), ev)}
    assert {"$90", "$70", "at least 12", "10%", "2026-05-02"} <= gaps and "$100" not in gaps   # budget is auto-covered
    full = DecisionSpec(case_id="case_900", spend_caps=caps(),
                        min_evidence=[MinEvidence(id="me", selector=Selector(), min_confirmed_outcomes=12,
                                                  sources=[rq("Require at least 12 confirmed outcomes")])],
                        rate_constraints=[RateConstraint(id="acct", aggregation="portfolio", operator="<=", limit_pct="10",
                                                         sources=[rq("must stay at or below 10%")])])
    remaining = {g["text"] for g in coverage_gaps(full, ev)}
    assert not ({"$90", "$70", "at least 12", "10%"} & remaining)


def test_minimum_evidence_threshold_gates_and_nonzero_is_not_proof(tmp_path):
    ev = _ev(tmp_path)   # ad_1 has 10 outcomes, ad_2 has 5
    me = MinEvidence(id="me", selector=Selector(), min_confirmed_outcomes=12, sources=[rq("Require at least 12 confirmed outcomes")])
    plan = solve(compile_spec(DecisionSpec(case_id="case_900", min_evidence=[me]), ev))
    assert plan.allocations == [] and plan.unallocated == 100
    exempt = me.model_copy(update={"exempt_ad_ids": ["ad_1"]})
    assert {a["ad_id"] for a in solve(compile_spec(DecisionSpec(case_id="case_900", min_evidence=[exempt]), ev)).allocations} == {"ad_1"}


def test_portfolio_rate_replaces_per_placement_gate(tmp_path):
    t = synth.base_tables()   # make ad_2 fail individually (3/25=12%) but portfolio passes with ad_1 (1/20)
    t["secondary_reports"][1] = synth.secondary("secondary-report_2", "delivery_2", 3, 25)
    ev = _ev(tmp_path, t)
    per_place = solve(compile_spec(DecisionSpec(case_id="case_900"), ev))
    assert {a["ad_id"] for a in per_place.allocations} == {"ad_1"}
    port = RateConstraint(id="acct", aggregation="portfolio", operator="<=", limit_pct="10", replaces_request_default=True,
                          sources=[rq("must stay at or below 10%")])
    plan = solve(compile_spec(DecisionSpec(case_id="case_900", rate_constraints=[port]), ev))
    alloc = {a["ad_id"]: a["amount"] for a in plan.allocations}
    assert set(alloc) == {"ad_1", "ad_2"}
    # exact aggregate check on projected cohort counts: sum(num - 0.1*den) <= 0
    num = alloc["ad_1"] * 1 / 50 + alloc["ad_2"] * 3 / 40
    den = alloc["ad_1"] * 20 / 50 + alloc["ad_2"] * 25 / 40
    assert num * 100 <= 10 * den


def test_unresolved_material_obligation_fails_closed(tmp_path):
    ev = _ev(tmp_path)
    o = Obligation(id="o1", summary="approval for ad_2 unclear", kind="hard_constraint", resolution="conflict",
                   affects=Selector(ad_ids=["ad_2"]), sources=[rq("Fund the next $100.")])
    plan = solve(compile_spec(DecisionSpec(case_id="case_900", obligations=[o]), ev))
    assert {a["ad_id"] for a in plan.allocations} == {"ad_1"}
    whole = o.model_copy(update={"affects": None})
    model = compile_spec(DecisionSpec(case_id="case_900", obligations=[whole]), ev)
    p2 = solve(model)
    assert p2.allocations == [] and p2.status == "held" and model.blocked[0]["blocks"] == "all"


def test_booking_floor_and_exclusive_choice(tmp_path):
    t = synth.base_tables()
    t["case_scopes"][0]["max_spend_usd"] = t["case_scopes"][1]["max_spend_usd"] = 100.0  # block price must fit the scope cap
    ev = _ev(tmp_path, t, objective="net_value", question="Book one full $100 block: ad_1 at $100 or ad_2 at $100. Contribution $3 per sale for ad_1 and $9 for ad_2.")
    rq2 = lambda q: SourceRef(source_type="request", source_id="case_900", field="question", quote=q)
    spec = DecisionSpec(case_id="case_900", mode="bookings_only",
                        bookings=[BookingOption(id="b1", ad_id="ad_1", scope_id="scope_1", price_usd="100", sources=[rq2("ad_1 at $100")]),
                                  BookingOption(id="b2", ad_id="ad_2", scope_id="scope_2", price_usd="100", sources=[rq2("ad_2 at $100")])],
                        exclusive_groups=[ExclusiveGroup(id="one", option_ids=["b1", "b2"], sources=[rq2("Book one full $100 block")])],
                        terms=[CommercialTerm(id="t1", kind="contribution_per_outcome", ad_ids=["ad_1"], amount_usd="3", sources=[rq2("Contribution $3 per sale for ad_1")]),
                               CommercialTerm(id="t2", kind="contribution_per_outcome", ad_ids=["ad_2"], amount_usd="9", sources=[rq2("$9 for ad_2")])])
    assert not fails(validate_spec(spec, ev))
    model = compile_spec(spec, ev)
    log = {g["option"]: g for g in model.gate_log if "option" in g}
    # ad_1: floor(100*10/50)=20 -> 20*3-100=-40 ; ad_2: floor(100*5/40)=12 -> 12*9-100=8
    assert (log["b1"]["projected_outcomes"], log["b1"]["projected_net"], log["b2"]["projected_outcomes"], log["b2"]["projected_net"]) == (20, "-40", 12, "8")
    plan = solve(model)
    assert [(a["ad_id"], a["amount"]) for a in plan.allocations] == [("ad_2", 100)]


def test_unapproved_term_not_used(tmp_path):
    ev = _ev(tmp_path, objective="net_value", question="Contribution $5 per sale is the next-cycle revision, not approved for the current booking.")
    t = CommercialTerm(id="t", kind="contribution_per_outcome", amount_usd="5", approved_for_current=False,
                       sources=[SourceRef(source_type="request", source_id="case_900", field="question", quote="Contribution $5 per sale")])
    model = compile_spec(DecisionSpec(case_id="case_900", terms=[t]), ev)
    assert all(m.primary_value is None and m.primary_status == "unavailable" for m in model.metrics.values())
    assert solve(model).allocations == []


def test_probes_flag_whole_plan_hold_and_descriptive_prohibition(tmp_path):
    from campaign_agent.spec import RESTRICTIVE
    assert [bool(RESTRICTIVE.search(t)) for t in ["choose the pickup ad", "Boston is closed", "the $0 cap", "$0.5"]] == [False, True, True, False]
    ev = _ev(tmp_path)
    spec = DecisionSpec(case_id="case_900",
                        obligations=[Obligation(id="o", summary="price bookings", kind="hard_constraint", resolution="missing_evidence",
                                                sources=[rq("Fund the next $100.")])],
                        prohibitions=[Prohibition(id="p", selector=Selector(ad_ids=["ad_2"]), reason="descriptive",
                                                  sources=[rq("Fund the next $100.")])])
    warns = {r.check_id for r in validate_spec(spec, ev) if r.status == "warn"}
    assert {"probe.whole_plan_hold.o", "probe.prohibition_language.p"} <= warns
    scoped = spec.model_copy(update={"obligations": [spec.obligations[0].model_copy(update={"affects": Selector(ad_ids=["ad_2"])})]})
    assert "probe.blocking_obligation.o" in {r.check_id for r in validate_spec(scoped, ev) if r.status == "warn"}
