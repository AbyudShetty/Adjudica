"""End-to-end agent path. FIXTURE-BACKED (FixtureProvider, no network): these are not live-model executions."""
import csv
import json

from campaign_agent.agent import run_case
from campaign_agent.evidence import DATASET_DIR
from campaign_agent.llm import FixtureProvider
from campaign_agent.output import read_csv, write_csv

GOLD = {r["case_id"]: r for r in csv.DictReader(open(DATASET_DIR / "sample_output.csv", encoding="utf-8", newline=""))}
Q01 = "Divide the $180 using the completed Boston comparison"


def fact_id(table: str, statistic: str, **entity) -> str:
    """Find a fact id in the rendered FACT TABLE by statistic and entity values (how a model would read it)."""
    for line in table.splitlines():
        parts = [p.strip() for p in line.split(" | ")]
        if len(parts) >= 3 and parts[2] == statistic and all(f'"{k}": "{v}"' in parts[1] for k, v in entity.items()):
            return parts[0]
    raise KeyError((statistic, entity))


MEDIA_OBS = {"observation_text": "Hand holding a phone with on-screen text 'Order ahead in the app' (frames 3-5).",
             "features": [{"feature": "phone shot", "present": "yes", "frames": [3, 4]}], "visible_text": ["Order ahead in the app"],
             "uncertainty": "sparse frames"}


def responder_factory():
    state = {"interpret": 0, "synth": 0}

    def respond(role, case_id, messages):
        text = messages[0].text
        if role == "media":
            return MEDIA_OBS
        if not text.startswith("FACT TABLE"):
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
        table = text.split("CONTEXT")[0]
        v_rate = fact_id(table, "arm_secondary_rate_pct", arm_id="arm_01")
        t_rate = fact_id(table, "arm_secondary_rate_pct", arm_id="arm_02")
        lim = fact_id(table, "secondary_limit_pct")
        funnel = fact_id(table, "funnel_count", delivery_id="delivery_01")   # an install count (funnel), from outcome-report_01
        return {"creative_recommendations": [
                    {"ad_variant_id": "ad_13", "element": "video opening", "proposed_change": "Open on the phone shot.",
                     "reference": "00:03–00:04", "source_id": "video-segment_02"},
                    {"ad_variant_id": "ad_13", "element": "opening", "proposed_change": "Show the barista first.", "reference": "00:41–00:44"}],
                "comparisons": [{"status": "analyzed", "comparison_id": "ab-test_01", "arms": ["arm_01", "arm_02"], "varied": ["attachment"],
                                 "held_fixed": ["copy"],
                                 "finding": f"arm_01 video uninstalls {{{{{v_rate}}}}} missed the {{{{{lim}}}}} limit; arm_02 text passed at {{{{{t_rate}}}}}."},
                                {"status": "analyzed", "comparison_id": "ab-test_777", "arms": ["arm_01"], "varied": ["x"], "held_fixed": [],
                                 "finding": "fabricated"}],
                "evidence_refs": [{"source_id": "ab-test_01", "detail": "Boston comparison"},
                                  {"source_id": "secondary-report_05", "detail": "future"},
                                  # funnel fact cited against the QUALIFYING report of a different series -> source-binding violation
                                  {"source_id": "outcome-report_02", "detail": f"{{{{{funnel}}}}} qualifying orders"}],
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
    # synthesis enforcement: fabricated comparison removed; finding rendered from facts with claim receipts
    assert [c["comparison_id"] for c in row["comparisons_json"]] == ["ab-test_01"]
    assert row["comparisons_json"][0]["finding"] == "arm_01 video uninstalls 12% missed the 10% limit; arm_02 text passed at 4%."
    stats = {(c["statistic"], c["entity"].get("arm_id")) for c in res.claims if c["field"] == "comparison[0].finding"}
    assert stats == {("arm_secondary_rate_pct", "arm_01"), ("arm_secondary_rate_pct", "arm_02"), ("secondary_limit_pct", None)}
    # future id dropped; funnel fact cited for a qualifying report rejected (the core ref for outcome-report_02 is used instead)
    refs = {e["source_id"]: e["detail"] for e in row["evidence_refs_json"]}
    assert "secondary-report_05" not in refs and "qualifying orders" not in refs.get("outcome-report_02", "")
    # literal-number rationale replaced by deterministic, fact-rendered text
    assert "999" not in row["rationale"] and "77" not in row["rationale"] and "$110" in row["rationale"]
    # visual grounding: the timestamp outside every recorded window is dropped; the grounded one carries its observation id
    recs = row["creative_recommendations_json"]
    assert [r["reference"] for r in recs] == ["00:03–00:04"] and recs[0]["media_observation_ids"]
    # evidence obligation: model never inspected -> application inspected the delivered window, with a structured receipt
    obs = res.media_observations[recs[0]["media_observation_ids"][0]]
    assert obs["origin"].startswith("application:") and obs["delivery_id"] == "delivery_03" and obs["requested_window_ms"] == [0, 10000]   # segment end 10005 clamped to the 10.0 s asset
    assert obs["frames"] and all({"frame_id", "requested_ms", "decoded_ms"} <= set(f) for f in obs["frames"]) and obs["assets"][0]["sha256"]
    trace = [json.loads(l) for l in (tmp_path / "traces" / "case_01.jsonl").read_text(encoding="utf-8").splitlines()]
    types = [e["type"] for e in trace]
    assert types[0] == "case_start" and types[-1] == "case_end" and "media_observation" in types and "claims" in types
    assert sum(1 for e in trace if e["type"] == "tool_request" and e["payload"]["origin"] == "model") == 3
    # every llm_call carries immutable attempt ids and payload hashes
    calls = [e["payload"] for e in trace if e["type"] == "llm_call"]
    assert calls and all(c["attempt_ids"] and c["prompt_sha256"] and c["schema_sha256"] for c in calls)
    # post-cutoff record (secondary-report_05, published 06-08 > as_of 06-05) never reaches model-facing context
    first_interpret = prov.calls[0][2][0].text
    first_facts = next(c[2][0].text for c in prov.calls if c[2][0].text.startswith("FACT TABLE"))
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
    from campaign_agent.llm import ProviderUnavailable

    class Down(FixtureProvider):
        def complete(self, *a, **k):
            raise ProviderUnavailable("interpret: error 429")
    with pytest.raises(ProviderUnavailable):
        run_case(ds, sample_requests["case_01"], Down(lambda *a: {}), "run-test", tmp_path / "t", tmp_path / "w")


def test_ordering_probe_only_when_plans_differ(ds, sample_requests):
    from campaign_agent.interpret import ordering_probe
    from campaign_agent.spec import DecisionSpec, Objective
    ev = ds.case_view(sample_requests["case_28"])
    pf = DecisionSpec(case_id="case_28", objective=Objective(ordering="primary_first"))
    assert [r.check_id for r in ordering_probe(pf, ev)] == ["probe.objective_ordering"]
    ev1 = ds.case_view(sample_requests["case_04"])            # one fundable placement: orderings agree
    assert ordering_probe(DecisionSpec(case_id="case_04"), ev1) == []


def test_claim_receipts_address_emitted_positions(ds, sample_requests, tmp_path):
    """Dropped model items compact the output lists; a receipt's field index must follow the emitted position."""
    import re
    base = responder_factory()

    def respond(role, case_id, messages):
        out = base(role, case_id, messages)
        if "evidence_refs" in out:
            funnel = fact_id(messages[0].text.split("CONTEXT")[0], "funnel_count", delivery_id="delivery_01")
            out = out | {"evidence_refs": [{"source_id": "secondary-report_05", "detail": "future"},   # invisible: dropped, shifts the rest
                                           {"source_id": "outcome-report_01", "detail": f"{{{{{funnel}}}}} installs"}]}
        return out

    res = run_case(ds, sample_requests["case_01"], FixtureProvider(respond), "run-test", tmp_path / "traces", tmp_path / "work")
    refs = res.row["evidence_refs_json"]
    receipts = [c for c in res.claims if c["field"].startswith("evidence[")]
    assert receipts, "the funnel claim should be receipted"
    for c in receipts:
        position = int(re.match(r"evidence\[(\d+)\]\.detail", c["field"]).group(1))
        assert refs[position]["source_id"] in c["sources"], (c["field"], refs[position]["source_id"])
