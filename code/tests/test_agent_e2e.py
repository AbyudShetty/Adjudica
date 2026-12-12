"""End-to-end agent path. FIXTURE-BACKED (FixtureProvider, no network): these are not live-model executions."""
import csv
import json

from agent.agent import run_case
from agent.evidence import DATASET_DIR
from agent.llm import FixtureProvider
from agent.output import read_csv, write_csv

GOLD = {r["case_id"]: r for r in csv.DictReader(open(DATASET_DIR / "sample_output.csv", encoding="utf-8", newline=""))}
Q01 = "Divide the $180 using the completed Boston comparison"


def responder_factory():
    state = {"interpret": 0, "synth": 0}

    def respond(role, case_id, messages):
        if role in ("interpret", "repair") and "FACTS SHEET" not in messages[0].text:
            state["interpret"] += 1
            if state["interpret"] == 1:
                return {"action": "tool_requests", "tool_requests": [
                    {"tool": "calc", "args": {"name": "rate_with_delta", "args": {"num": 1, "den": 30, "d_num": 1}}},
                    {"tool": "get_record", "args": {"record_id": "outcome-report_99999"}},     # not visible -> error
                    {"tool": "get_record", "args": {"record_id": "ad-limit_01"}}]}
            spec = {
                "obligations": [{"id": "o_div", "summary": "divide budget", "kind": "objective",
                                 "sources": [{"source_type": "request", "source_id": case_id, "field": "question", "quote": Q01}]}],
                # invalid: quote not in the request and amount not stated -> must fail closed (block ad_12 in Boston)
                "spend_caps": [{"id": "bogus", "group": "g", "selector": {"ad_ids": ["ad_12"], "scope_ids": ["scope_110"]},
                                "bound_usd": "999", "sources": [{"source_type": "request", "source_id": case_id,
                                                                 "field": "question", "quote": "cap of $999"}]}],
                "deliverables": [{"id": "d1", "kind": "test_proposal", "description": "opening-shot test"}],
            }
            return {"action": "final", "spec": spec}
        state["synth"] += 1
        return {"creative_recommendations": [{"ad_variant_id": "ad_13", "element": "video opening", "proposed_change": "Open on the phone shot.",
                                              "reference": "00:03–00:04", "source_id": "video-segment_02"}],
                "comparisons": [{"status": "analyzed", "comparison_id": "ab-test_01", "arms": ["arm_01", "arm_02"], "varied": ["attachment"],
                                 "held_fixed": ["copy"], "finding": "Video 12.0% uninstalls missed the 10% limit; text passed at 4.0%."},
                                {"status": "analyzed", "comparison_id": "ab-test_777", "arms": ["arm_01"], "varied": ["x"], "held_fixed": [],
                                 "finding": "fabricated"}],
                "evidence_refs": [{"source_id": "ab-test_01", "detail": "Boston comparison"}, {"source_id": "secondary-report_05", "detail": "future"}],
                "rationale": "Spend $999 because it returns 77 orders."}
    return respond


def test_fixture_agent_path_fails_closed_and_enforces_claims(ds, sample_requests, tmp_path):
    prov = FixtureProvider(responder_factory())
    res = run_case(ds, sample_requests["case_01"], prov, "run-test", tmp_path / "traces", tmp_path / "work")
    row = res.row
    # bogus cap failed validation twice -> unresolved obligation blocking ad_12/scope_110 (not silently dropped)
    assert any(o.id == "unresolved:bogus" and o.resolution == "unresolved" for o in res.spec.obligations)
    assert all(not (a["ad_variant_id"] == "ad_12" and a["scope"]["scope_id"] == "scope_110") for a in row["allocations_json"])
    assert row["allocations_json"] == [{"ad_variant_id": "ad_13", "scope": {"scope_id": "scope_29"}, "allocation_usd": 110}]
    assert row["unallocated_budget_usd"] == 70 and res.status == "degraded"
    # synthesis enforcement: fabricated comparison removed, future/unknown evidence id dropped, unsupported rationale replaced
    assert [c["comparison_id"] for c in row["comparisons_json"]] == ["ab-test_01"]
    assert "secondary-report_05" not in {e["source_id"] for e in row["evidence_refs_json"]}
    assert "999" not in row["rationale"] and "77" not in row["rationale"]
    # tool dispatch went through the restricted registry and the trace is complete
    ev_types = [json.loads(l)["type"] for l in (tmp_path / "traces" / "case_01.jsonl").read_text(encoding="utf-8").splitlines()]
    assert ev_types[0] == "case_start" and ev_types[-1] == "case_end" and ev_types.count("tool_request") == 3
    # post-cutoff record (secondary-report_05, published 06-08 > as_of 06-05) never reaches model-facing context
    first_interpret = prov.calls[0][2][0].text
    first_facts = next(c[2][0].text for c in prov.calls if c[2][0].text.startswith("FACTS SHEET"))
    assert "secondary-report_05" not in first_interpret and "secondary-report_05" not in first_facts
    assert "secondary-report_04" in first_interpret   # the visible pending version is present


def test_deterministic_agent_all_samples_through_csv(ds, sample_requests, tmp_path):
    rows = [run_case(ds, r, None, "run-test", None, tmp_path).row for r in sample_requests.values()]
    write_csv(rows, tmp_path / "out.csv")
    back = {r["case_id"]: r for r in read_csv(tmp_path / "out.csv")}
    assert len(back) == 37
    for cid, g in GOLD.items():
        key = lambda js: sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(js))
        assert key(back[cid]["allocations_json"]) == key(g["allocations_json"]), cid
        assert float(back[cid]["unallocated_budget_usd"]) == float(g["unallocated_budget_usd"]), cid


def test_transient_provider_failure_is_not_checkpointed(ds, sample_requests, tmp_path):
    import pytest
    from agent.llm import ProviderUnavailable

    class Down(FixtureProvider):
        def complete(self, *a, **k):
            raise ProviderUnavailable("interpret: error 429")
    with pytest.raises(ProviderUnavailable):
        run_case(ds, sample_requests["case_01"], Down(lambda *a: {}), "run-test", tmp_path / "t", tmp_path / "w")


def test_ordering_probe_only_when_plans_differ(ds, sample_requests):
    from agent.interpret import ordering_probe
    from agent.spec import DecisionSpec, Objective
    ev = ds.case_view(sample_requests["case_28"])
    pf = DecisionSpec(case_id="case_28", objective=Objective(ordering="primary_first"))
    assert [r.check_id for r in ordering_probe(pf, ev)] == ["probe.objective_ordering"]
    ev1 = ds.case_view(sample_requests["case_04"])            # one fundable placement: orderings agree
    assert ordering_probe(DecisionSpec(case_id="case_04"), ev1) == []
