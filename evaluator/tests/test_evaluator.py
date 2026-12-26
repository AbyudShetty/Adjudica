from collections import defaultdict
from fractions import Fraction as F
import csv
import json
from pathlib import Path
import sys

import pytest

from evaluator.artifacts import case_artifacts, load_output
from evaluator.common import HEAD, Check, digest, verdict
from evaluator.decisions import (
    Bound, Choice, Problem, applicable_limits, audit_capacity, audit_metrics, audit_plan, build_problem, latest_metric,
    measurements, verify_optimality,
)
from evaluator.evidence import TABLES, verify_retrieval, verify_sources
from evaluator.judge import DOMAINS, Judge, media_attachments
from evaluator.reports import usage_table
from evaluator.semantics import (
    audit_anchored_claims, audit_comparisons, audit_creative, audit_experiments, audit_spec, discover, stated_shared_cap,
)

DATA = Path(__file__).resolve().parents[2] / "dataset"
RUN = "run-20261212T000000Z-01234567"
POLICY = "policy-2026.12.1"


def sample_row():
    def secondary(value, status, numerator, denominator, passes):
        return dict(name="seven_day_uninstall_rate", value=value, unit="percent", status=status,
                    operator="<=", limit=10, meets_limit=passes, numerator=numerator, denominator=denominator)

    metric_input = [
        ("ad_12", "scope_110", 72, 8, 9, secondary(4, "confirmed", 1, 25, True)),
        ("ad_13", "scope_110", 72, 12, 6, secondary(12, "confirmed", 3, 25, False)),
        ("ad_12", "scope_29", 90, 9, 10, secondary(None, "pending", None, None, None)),
        ("ad_13", "scope_29", 90, 15, 6, secondary(3.33, "confirmed", 1, 30, True)),
    ]
    return {
        "case_id": "case_01",
        "allocations_json": [
            {"ad_variant_id": "ad_12", "scope": {"scope_id": "scope_110"}, "allocation_usd": 55},
            {"ad_variant_id": "ad_13", "scope": {"scope_id": "scope_29"}, "allocation_usd": 110},
        ],
        "unallocated_budget_usd": 15,
        "decision_metrics_json": [{
            "ad_variant_id": ad, "scope": {"scope_id": scope}, "spend_usd": spend,
            "qualifying_outcomes": outcomes,
            "primary": dict(name="cost_per_outcome", unit="USD", status="confirmed", value=cost),
            "secondary": sec,
        } for ad, scope, spend, outcomes, cost, sec in metric_input],
        "comparisons_json": [],
        "creative_recommendations_json": [],
        "evidence_refs_json": [{"source_id": "case_01", "detail": "Budget 180."}],
        "rationale": "Boston ad_12 costs $9 per order.",
    }


def retrieval(evidence):
    return defaultdict(list, evidence_compiled=[{
        "brief_path": evidence.brief_path,
        "visible_ids": {k: sorted({r[TABLES[k][1]] for r in records}) for k, records in evidence.tables.items()},
    }])


def test_original_case_cutoff_and_missing_records(example):
    assert "secondary-report_04" in example.records
    assert "secondary-report_05" not in example.records
    events = retrieval(example)
    assert verify_retrieval(example, events).status == "pass"
    events["evidence_compiled"][0]["visible_ids"]["secondary_reports"].remove("secondary-report_04")
    events["evidence_compiled"][0]["visible_ids"]["secondary_reports"].append("secondary-report_05")
    events["tool_result"].append({"ok": True, "record_ids": ["delivery_100"], "summary": ""})
    result = verify_retrieval(example, events)
    assert result.status == "fail"
    assert all(s in result.message for s in ("secondary-report_04", "secondary-report_05", "delivery_100"))


def test_citation_leak_and_quoted_inversion(example):
    output = sample_row()
    output["evidence_refs_json"][0]["source_id"] = "secondary-report_05"
    spec = {"prohibitions": [{"sources": [{"source_type": "record", "source_id": "ad-limit_01",
                                          "field": "reason", "quote": "unlimited spend"}]}]}
    result = verify_sources(example, output, spec, retrieval(example))
    assert result.status == "fail"
    assert "secondary-report_05" in result.message and "quoted evidence" in result.message


def test_latest_visible_usable_authority_and_maturity():
    rows = [
        {"reported_on": "2026-01-01", "count": 11, "measurement_definition": "Cumulative"},
        {"reported_on": "2026-01-02", "count": 8, "measurement_definition": "Signed review replacing the cumulative snapshot"},
        {"reported_on": "2026-01-03", "count": 90, "measurement_definition": "Dashboard placeholder"},
    ]
    assert latest_metric(rows, "count")[0]["count"] == 8
    assert latest_metric(rows + [{"reported_on": "2026-01-04", "count": 0}], "count")[1] == "confirmed"
    assert latest_metric(rows + [{"reported_on": "2026-01-04", "count": None, "settles_on": "2026-01-05"}], "count")[1] == "pending"
    assert latest_metric(rows + [{"reported_on": "2026-01-04", "count": 3, "measurement_definition":
                                  "The final day is incomplete"}], "count")[1] == "partial_window"


def test_metric_swapped_between_valid_rows(example):
    history = measurements(example, example.placements)
    output = sample_row()
    assert audit_metrics(example, output, history).status == "pass"
    output["decision_metrics_json"][0]["primary"]["value"] = 6
    output["decision_metrics_json"][2]["secondary"].update(value=0, status="confirmed", meets_limit=True)
    result = audit_metrics(example, output, history)
    assert "primary.value" in result.message and "secondary.status" in result.message
    assert result.status == "fail"


def test_metric_valid_number_in_wrong_prose_scope(example):
    output = sample_row()
    history = measurements(example, example.placements)
    assert audit_anchored_claims(example, output, history).status == "pass"
    output["rationale"] = "Boston ad_12 costs $6 per order."
    result = audit_anchored_claims(example, output, history)
    assert result.status == "fail" and "scope_110" in result.message
    output["rationale"] = "Boston ad_12 (cap $55; $9 per order). New Boston ad_13 costs $6 per order."
    assert audit_anchored_claims(example, output, history).status == "pass"
    output["rationale"] = "The secondary limit is at least 10%."
    assert "wrong secondary limit" in audit_anchored_claims(example, output, history).message


def test_minimum_and_portfolio_scope_must_be_in_spec(example):
    example.request["question"] = (
        "Require at least 12 confirmed outcomes. Apply an account-wide cap on the combined projected uninstall counts. "
        "There is also a 12% uninstall cap in every funded market."
    )
    req = discover(example)
    omitted = audit_spec(example, {}, req)
    assert omitted.status == "fail"
    assert all(phrase in omitted.message for phrase in ("12 confirmed", "aggregate rate", "every funded market"))
    wrong_scope = {"min_evidence": [{"id": "m", "selector": {"scope_ids": ["scope_110"]},
                                     "min_confirmed_outcomes": 12}]}
    assert "omits delivered eligible options" in audit_spec(example, wrong_scope, req).message


def test_applicable_limit_ignores_announced_future_release(example):
    current = example.tables["ad_limits"][0]
    example.tables["ad_limits"].append(dict(current, limit_id="ad-limit_9999", max_spend_usd=800,
                                           effective_on="2026-06-06", reason="Next-cycle revision."))
    assert applicable_limits(example)[current["ad_id"], current["scope_id"]]["max_spend_usd"] == 55


def test_capacity_clearance_can_certify_dollars_without_converting_units(example):
    req = discover(example)
    values = measurements(example, example.placements)
    model = build_problem(example, values, {}, req)
    assert audit_plan(example, sample_row(), model, {})[1].status == "pass"
    conversion, = audit_capacity(model)
    assert conversion.status == "not_assessed" and not conversion.mandatory
    assert conversion.refs == ("ad-limit_01",)
    example.tables["ad_limits"][0]["reason"] = "Clearance depends on verified fulfillment inventory."
    unverified = build_problem(example, values, {}, req)
    assert audit_plan(example, sample_row(), unverified, {})[1].status == "not_assessed"


def test_missing_spec_cannot_hide_dated_shared_cap(example):
    example.request["question"] = (
        "The shared cap covers ad_12 and ad_13 together. "
        "The shared cap published and effective on 2026-06-01 was $140. "
        "The shared cap published and effective on 2026-06-08 is $170."
    )
    requirement = discover(example)
    assert audit_spec(example, {}, requirement).status == "fail"
    problem = build_problem(example, measurements(example, example.placements), {}, requirement, stated_shared_cap(example))
    assert "independently parsed shared cap" in audit_plan(example, sample_row(), problem, {})[0].message


@pytest.mark.parametrize("mutation", ["pending", "scope", "ad_cap", "budget", "cents"])
def test_malformed_allocations(example, mutation):
    req = discover(example)
    problem = build_problem(example, measurements(example, example.placements), {}, req)
    output = sample_row()
    assert audit_plan(example, output, problem, {})[0].status == "pass"
    if mutation == "pending":
        output["allocations_json"][1]["ad_variant_id"] = "ad_12"
    elif mutation == "scope":
        output["allocations_json"][1]["scope"]["scope_id"] = "scope_999"
    elif mutation == "ad_cap":
        output["allocations_json"][0]["allocation_usd"] = 60
        output["unallocated_budget_usd"] = 10
    elif mutation == "cents":
        output["allocations_json"][0]["allocation_usd"] = 54.999
        output["unallocated_budget_usd"] = 15.001
    else:
        output["unallocated_budget_usd"] = 16
    assert audit_plan(example, output, problem, {})[0].status == "fail"


def synthetic(weights, vectors, caps, *, objective="max_confirmed_outcomes", ordering="primary_first"):
    choices = [Choice((f"ad_{i}", f"scope_{i}"), 1, F(1), F(w), F(w), F(), F(), f"opt_{i}")
               for i, w in enumerate(weights)]
    bounds = [Bound(f"row {i}", tuple(map(F, a)), F(b)) for i, (a, b) in enumerate(zip(vectors, caps))]
    return Problem(choices, bounds, objective, ordering, True, [])


def test_crossing_caps_greedy_fails():
    problem = synthetic([6, 5, 5], [[1, 1, 0], [1, 0, 1]], [1, 1])
    assert verify_optimality(problem, [1, 0, 0]).status == "fail"
    assert verify_optimality(problem, [0, 1, 1]).status == "pass"


def test_integer_triangle_and_active_secondary_constraints():
    problem = synthetic([1, 1, 1], [[1, 1, 0], [1, 0, 1], [0, 1, 1]], [1, 1, 1])
    assert not problem.feasible([F(1, 2)] * 3)
    assert verify_optimality(problem, [1, 0, 0]).status == "pass"
    aggregate = synthetic([3, 2], [[1, 1], [1, -1]], [2, 0])
    assert aggregate.feasible([1, 1])
    assert not aggregate.feasible([1, 0])
    assert verify_optimality(aggregate, [0, 1]).status == "fail"
    aggregate.bounds.append(Bound("additional funded-market guardrail", (F(1), F()), F()))
    assert verify_optimality(aggregate, [0, 1]).status == "pass"


def test_objective_priorities_are_distinct():
    plan = synthetic([10, 1, 1], [[1, 1, 0], [1, 0, 1]], [1, 1])
    assert verify_optimality(plan, [1, 0, 0]).status == "pass"
    plan.objective, plan.ordering = "cost_per_outcome", "utilization_first"
    assert verify_optimality(plan, [0, 1, 1]).status == "pass"
    plan.ordering = "primary_first"
    assert verify_optimality(plan, [0, 1, 1]).status == "fail"


def test_unfounded_media_claim_and_misleading_comparison(example):
    output = sample_row()
    output["creative_recommendations_json"] = [{
        "ad_variant_id": "ad_13", "element": "Video", "proposed_change": "Keep the scene.",
        "source_id": "video-segment_01", "reference": "00:40–00:45",
    }]
    assert audit_creative(example, output, discover(example)).status == "fail"
    for item in example.tables["ab_tests"]:
        item["assignment_method"] = "Non-random refill, treatment used audience expansion"
    output["comparisons_json"] = [{
        "status": "analyzed", "comparison_id": "ab-test_01", "arms": ["arm_01", "arm_02"],
        "finding": "The first shot caused the change.", "varied": ["timing", "offer"], "held_fixed": ["region"],
    }]
    assert "despite assignment" in audit_comparisons(example, output, {}).message
    output["comparisons_json"][0]["finding"] = "arm_01 had a cost of $9 per order."
    assert "does not match arm_01" in audit_comparisons(example, output, {}).message


def test_media_extraction_uses_original_bounds(example):
    frames, gaps = media_attachments(DATA, example)
    assert frames and isinstance(gaps, list)
    frame = next(f for f in frames if f.metadata["kind"] == "sparse_served_frame")
    m = frame.metadata
    assert m["window_start_ms"] <= m["observed_ms"] < m["window_end_ms"]
    assert m["segment_id"] in example.records and frame.contents.startswith(b"\xff\xd8")


def test_experiment_price_fee_and_balance(example):
    example.request["question"] += " Price the experiment at $20 of media per arm plus a one-time $5 setup fee."
    output = sample_row()
    output["comparisons_json"] = [{
        "status": "proposed", "comparison_id": None, "arms": ["control", "variant"], "varied": ["copy"],
        "held_fixed": ["audience"], "decision_rule": "Improve order cost with uninstalls at or below 10%.",
        "estimated_cost_usd": 45, "available_for_test_usd": 15, "fits_budget": False,
    }]
    spec = {"experiment": {"per_arm_usd": "20", "one_time_fees_usd": "5"}}
    assert audit_experiments(example, output, spec, discover(example)).status == "pass"
    output["comparisons_json"][0]["estimated_cost_usd"] = 40
    output["comparisons_json"][0]["fits_budget"] = True
    verdict = audit_experiments(example, output, spec, discover(example))
    assert verdict.status == "fail" and "estimated_cost_usd" in verdict.message and "fits_budget" in verdict.message


def test_judge_blind_phase_and_fail_closed(example, monkeypatch):
    calls = []

    def call(cid, phase, instruction, schema, body, images):
        calls.append((phase, body))
        if phase == "inventory":
            assert "submitted_output" not in body and "submitted_specification" not in body
            assert "sample_output" not in json.dumps(body)
            return {"obligations": [{"requirement": "honor cap", "refs": ["ad-limit_01"]}], "uncertainties": []}
        assert body["independent_inventory"]["obligations"]
        return {"checks": [{"domain": domain, "status": "fail" if domain == "creative_and_footage" else "pass",
                            "reason": "synthetic judge result", "refs": ["case_01"]} for domain in DOMAINS]}

    judge = Judge(["unused"], "fixture", RUN)
    monkeypatch.setattr(judge, "call", call)
    assert verdict(judge.assess(example, {}, sample_row(), [], [])) == "FAIL"
    assert [phase for phase, _ in calls] == ["inventory", "assess"]
    assert verdict([Check("semantic", "not_assessed", "Unavailable")]) == "FAIL"
    assert verdict([Check("trace", "warn", "Non-material", severity="medium", mandatory=False)]) == "PASS_WITH_WARNINGS"


def test_external_judge_protocol_runs_a_separate_process(example, tmp_path):
    script = tmp_path / "simulated_judge.py"
    script.write_text(f"""
import json, sys
packet = json.load(sys.stdin)
if packet["phase"] == "inventory":
    assert "submitted_output" not in packet["body"]
    result = {{"obligations":[{{"requirement":"Check the brief","refs":["case_01"]}}],"uncertainties":[]}}
else:
    assert packet["body"]["submitted_output"]["case_id"] == "case_01"
    result = {{"checks":[{{"domain":key,"status":"pass","reason":"test fixture","refs":["case_01"]}}
                        for key in {DOMAINS!r}]}}
print(json.dumps({{"result":result,"usage":{{"input_tokens":12,"output_tokens":3}}}}))
""", encoding="utf-8")
    judge = Judge([sys.executable, str(script)], "simulated-fixture", RUN)
    assert verdict(judge.assess(example, {}, sample_row(), [], [])) == "PASS"
    assert [record["status"] for record in judge.usage] == ["ok", "ok"]
    assert [record["input_tokens"] for record in judge.usage] == [12, 12]


def test_usage_missing_and_cache_hits():
    lines = []
    provider = {"provider": "anthropic-claude-cli", "model": "x", "status": "ok"}
    usage_table(lines, [dict(provider, cache_hit=False, input_tokens=5, output_tokens=2),
                        dict(provider, cache_hit=True, input_tokens=900, output_tokens=400)], 1)
    report = "\n".join(lines)
    assert "unavailable" in report and "900" not in report and "400" not in report


def test_csv_strict_arrays_and_duplicate_cases(tmp_path, schemas):
    output = sample_row()
    path = tmp_path / "output.csv"
    output["allocations_json"] = "[NaN]"
    with path.open("w", newline="", encoding="utf8") as stream:
        writer = csv.DictWriter(stream, fieldnames=HEAD, lineterminator="\n")
        writer.writeheader()
        writer.writerows([output, output])
    rows, seen, errors, _ = load_output(path, schemas)
    assert not rows and seen == {"case_01"}
    assert "duplicate CSV row" in errors["case_01"] and "NaN" in " ".join(errors["case_01"])


def test_trace_tampering_hash_and_order(tmp_path, example, schemas):
    output = sample_row()
    (tmp_path / "cases").mkdir()
    result = {"case_id": "case_01", "status": "ok", "output_row": output,
              "spec": {"case_id": "case_01", "spec_version": "decision-spec/1"},
              "evidence_fingerprint": "a" * 64, "unresolved": [], "plan": {}, "validation": []}
    (tmp_path / "cases/case_01.json").write_text(json.dumps(result), encoding="utf8")
    payloads = {
        "case_start": {"request": example.request, "evidence_fingerprint": "a" * 64},
        "evidence_compiled": {}, "metrics_computed": {"rows": output["decision_metrics_json"]},
        "optimization": {}, "plan_verified": {}, "validation": {},
        "case_end": {"status": "ok", "unresolved": [], "output_row_sha256": digest(output)},
    }
    events = [dict(schema="trace-event/1", run_id=RUN, case_id="case_01", seq=i, ts="2026-12-12T00:00:00Z",
                   type=kind, policy_version=POLICY, payload=payload)
              for i, (kind, payload) in enumerate(payloads.items(), start=1)]
    trace = tmp_path / "case_01.jsonl"

    def run():
        trace.write_text("\n".join(json.dumps(e) for e in events), encoding="utf8")
        manifest = {"run_id": RUN, "policy_version": POLICY, "spec_version": "decision-spec/1"}
        return case_artifacts(tmp_path, tmp_path, example.request, output, manifest, schemas)[4]

    assert not run()
    events[-1]["seq"] = events[-2]["seq"]
    events[-1]["payload"]["output_row_sha256"] = "0" * 64
    assert "sequence" in " ".join(run()) and "authenticate" in " ".join(run())


def test_checkpoint_provenance_must_match_manifest(tmp_path, example, schemas):
    output = sample_row()
    (tmp_path / "cases").mkdir()
    result = {"case_id": "case_01", "status": "ok", "output_row": output,
              "spec": {"case_id": "case_01", "spec_version": "decision-spec/1"},
              "evidence_fingerprint": "a" * 64, "unresolved": [], "plan": {}, "validation": [],
              "provenance": {"code_sha256": "b" * 64, "policy_version": POLICY, "models": ["m-1"]}}
    (tmp_path / "cases/case_01.json").write_text(json.dumps(result), encoding="utf8")
    base = {"run_id": RUN, "policy_version": POLICY, "spec_version": "decision-spec/1"}

    def problems(identity):
        manifest = dict(base, model_config={"identity": identity})
        return " ".join(case_artifacts(tmp_path, tmp_path, example.request, output, manifest, schemas)[4])

    assert "different code" not in problems({"code_sha256": "b" * 64, "model": "m-1"})
    assert "different code" in problems({"code_sha256": "c" * 64})
    assert "model differs" in problems({"model": "m-2"})
    assert "different code" not in problems({})   # older manifests carry no identity: nothing to compare


def test_experiment_request_cue_ignores_completed_tests_and_test_drives():
    from evaluator.semantics import EXPERIMENT
    for text in ("Review the A/B report for retained orders.", "Explain the completed test.", "Count one attended test drive.",
                 "caps the first exercise test failure rate at 12%?", "what did the historical test isolate?",
                 "Can we set an engagement target for the next creative test? Which spend makes sense?"):
        assert not EXPERIMENT.search(text), text
    for text in ("Propose one follow-up A/B test.", "Design a test for the next pickup flight.", "Assess a separate test slot."):
        assert EXPERIMENT.search(text), text


def test_deterministic_verdict_excludes_the_unrun_judge():
    from evaluator.common import Check, deterministic_verdict, verdict
    checks = [Check("output.schema", "pass", "ok"), Check("judge.semantic", "not_assessed", "no judge")]
    assert verdict(checks) == "FAIL" and deterministic_verdict(checks) == "PASS"
    checks.append(Check("receipts.claims", "fail", "bad"))
    assert deterministic_verdict(checks) == "FAIL"


def test_arm_rate_claims_skip_relative_lifts_and_delivery_level_rates(example):
    output = sample_row()
    output["comparisons_json"] = [{"status": "analyzed", "comparison_id": "ab-test_01", "arms": ["arm_01", "arm_02"],
                                   "finding": "", "varied": ["timing"], "held_fixed": ["region"]}]
    def problems(finding):
        output["comparisons_json"][0]["finding"] = finding
        return audit_comparisons(example, output, {}).message
    assert "does not match arm_01" in problems("arm_01 had an uninstall rate of 30%.")            # a wrong rate is still caught
    assert "does not match arm_01" in problems("At equal spend arm_01 had 13 more outcomes at 36%.")   # one arm in the clause: still checked
    assert "does not match" not in problems("At equal spend arm_01 had 13 more outcomes, a lift of 36.11%.")
    assert "does not match" not in problems("Within arm_01, delivery_03 had a rate of 3.3%.")


def test_prohibition_quote_with_requirement_wording_counts_as_restrictive():
    from evaluator.semantics import REFUSAL
    for quote in ("Placement approval requires the shipped creative to use Country Home creative.",
                  "The consideration page needs the caption to ask how the trim fits a route."):
        assert REFUSAL.search(quote), quote
    assert REFUSAL.search("Two served drinks or any matcha hero are outside the placement.")
    assert not REFUSAL.search("Take a closer look at the Cozy Cottage playset")


def test_result_deadline_is_found_when_the_date_precedes_the_words(example):
    from evaluator.semantics import experiment_expectations
    example.request["question"] = "Tell us whether the balance can buy the test, and give the decision if the January 31 result deadline cannot be met."
    assert experiment_expectations(example)[2].isoformat() == "2026-01-31"


def test_displayed_tenth_of_a_second_window_may_round_past_the_segment_edge(example):
    seg = example.tables["video_segments"][0]
    shown = lambda ms: f"{int(ms // 60000):02d}:{(ms % 60000) / 1000:04.1f}"
    end = seg["segment_end_ms"]
    rounded_up = ((end + 49) // 100 + (1 if (end % 100) >= 50 else 0)) * 100   # nearest tenth, as the agent prints it
    output = sample_row()
    ad = next(d["ad_id"] for d in example.tables["deliveries"] if d["delivery_id"] == seg["delivery_id"])
    output["creative_recommendations_json"] = [{"ad_variant_id": ad, "element": "Video", "proposed_change": "Keep the scene.",
                                                "source_id": seg["segment_report_id"], "reference": f"{shown(seg['segment_start_ms'])}–{shown(rounded_up)}"}]
    assert "outside cited segments" not in audit_creative(example, output, discover(example)).message
    output["creative_recommendations_json"][0]["reference"] = f"{shown(seg['segment_start_ms'])}–{shown(end + 500)}"
    assert "outside cited segments" in audit_creative(example, output, discover(example)).message


def test_timestamp_slack_matches_the_displayed_precision(example):
    """Review F03: a millisecond reference gets no tenth-of-a-second allowance, and the tenth-second test now really overshoots."""
    seg = example.tables["video_segments"][0]
    seg["segment_end_ms"] = 2951                      # a tenth-second display of 3.0 s overshoots by 49 ms
    ad = next(d["ad_id"] for d in example.tables["deliveries"] if d["delivery_id"] == seg["delivery_id"])
    start = f"{int(seg['segment_start_ms'] // 60000):02d}:{(seg['segment_start_ms'] % 60000) / 1000:06.3f}"

    def message(end_text):
        output = sample_row()
        output["creative_recommendations_json"] = [{"ad_variant_id": ad, "element": "Video", "proposed_change": "Keep it.",
                                                    "source_id": seg["segment_report_id"], "reference": f"{start if end_text.endswith('000') else start[:-2]}–{end_text}"}]
        return audit_creative(example, output, discover(example)).message
    assert "outside cited segments" not in message("00:03.0")      # tenth-second display: allowed
    assert "outside cited segments" in message("00:03.000")        # millisecond display: 49 ms past the edge is a real overshoot


def test_separately_priced_readout_fee_is_parsed_and_not_confused_with_a_per_arm_price():
    from evaluator.semantics import TEST_FEE, TEST_PRICE
    q = "Price the test at $20 per arm and $5 for the readout once."
    assert TEST_PRICE.search(q) and TEST_FEE.search(q)
    assert not TEST_FEE.search("Price the test at $20 per arm and review it once.")


def test_codex_judge_receipts_change_with_the_adapter_revision():
    from evaluator.providers import CodexProvider
    assert CodexProvider.revision != "codex/1"
