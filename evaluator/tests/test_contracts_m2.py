from fractions import Fraction as F
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

import pytest

from evaluator.decisions import build_problem, measurements, submitted_vector
from evaluator.providers import InferenceError, ProcessResult, codex_reply
from evaluator.receipts import claim_checks, media_receipts, reconcile_attempts, report_selection
from evaluator.semantics import discover
from test_evaluator import sample_row


def test_counterfactual_and_request_threshold_are_distinct(example):
    row = sample_row()
    row["rationale"] = "Boston ad_12 has a 10% return limit."
    row["evidence_refs_json"] = [{"source_id": "secondary-report_02", "detail": "One more gives 8%."}]
    claims = [{
        "field": "evidence[0].detail", "fact_id": "F1",
        "entity": {"ad_id": "ad_12", "scope_id": "scope_110"},
        "value": 8, "statistic": "secondary_rate_if_numerator_plus_1_pct", "unit": "percent",
        "basis": "derived", "sources": ["secondary-report_02"],
    }, {
        "field": "rationale", "fact_id": "F2", "entity": {"case": "case_01", "operator": "<="},
        "value": 10, "statistic": "secondary_limit_pct", "unit": "percent", "basis": "request", "sources": ["case_01"],
    }]
    events = {"claims": [{"receipts": claims}]}
    result = {"claims": claims}
    hist = measurements(example, example.placements)
    assert claim_checks(example, row, {}, result, events, hist)[0].status == "pass"
    claims[0]["statistic"] = "secondary_rate_pct"
    assert claim_checks(example, row, {}, result, events, hist)[0].status == "fail"
    claims[0]["statistic"] = "secondary_rate_if_numerator_plus_1_pct"
    claims[1]["entity"]["operator"] = ">="
    assert claim_checks(example, row, {}, result, events, hist)[0].status == "fail"


def test_report_selection_requires_every_delivery_series(example):
    assert report_selection(example, {"report_selection": {}, "pooling_policy": "same cohort"}).status == "fail"


def test_usage_checks_status_source_and_duplicate_attempts():
    row = {"call_id": "att-0123456789abcdef", "attempt_id": "att-0123456789abcdef",
           "role": "media", "status": "ok", "cache_hit": False, "case_id": "case_01",
           "prompt_sha256": "a" * 64, "schema_sha256": "b" * 64}
    links = {row["attempt_id"]: {"case_id": "case_01", "role": "media", "status": "ok"}}
    assert reconcile_attempts([row], links) == ([], [])
    assert reconcile_attempts([row, row], links)[0]
    assert reconcile_attempts([dict(row, role="interpret")], links)[0]


def test_booking_vector_respects_each_placement_and_overlap(example):
    example.request["objective"] = "max_confirmed_outcomes"
    example.request["question"] = "Choose the best whole booking without prorating."
    def component(ad, scope, spend, outcomes):
        return {"ad_id": ad, "scope_id": scope, "spend_usd": spend,
                "signed_outcomes": outcomes, "signed_numerator": 1, "signed_denominator": 20}
    a = component("ad_12", "scope_110", "45", 9)
    b = component("ad_13", "scope_29", "50", 10)
    bundle = {"id": "bundle", "price_usd": "95", "projection": "signed_counts",
              "components": [a, b], "overlaps_with": ["single"]}
    single = {"id": "single", "price_usd": "45", "projection": "signed_counts", "components": [a]}
    spec = {"mode": "bookings_only", "bookings": [bundle, single]}
    problem = build_problem(example, measurements(example, example.placements), spec, discover(example))
    assert len(problem.choices) == 2 and problem.feasible([1, 0])
    assert not problem.feasible([1, 1])
    output = sample_row()
    for entry, amount in zip(output["allocations_json"], (45, 50)):
        entry["allocation_usd"] = amount
    assert submitted_vector(output, problem, {"selected_options": [{"option_id": "bundle"}]}) == ([F(1), F(0)], {})
    output["allocations_json"][1]["allocation_usd"] = 49
    assert submitted_vector(output, problem, {"selected_options": [{"option_id": "bundle"}]})[1]


def test_codex_terminal_schema_usage_and_tool_rejection():
    events = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": '{"ready":true}'}},
        {"type": "turn.completed", "usage": {"input_tokens": 22, "cached_input_tokens": 10, "output_tokens": 5}},
    ]
    def reply(events):
        return codex_reply(ProcessResult("\n".join(map(json.dumps, events)), "", 0, False))
    response = reply(events)
    assert response.result == {"ready": True}
    assert response.usage["input_tokens"] == 12 and response.usage["cache_read_input_tokens"] == 10
    with pytest.raises(InferenceError, match="unexpected_tool_activity"):
        reply([{"type": "item.started", "item": {"type": "command_execution"}}, *events])


def test_media_rejects_wrong_delivery_and_unknown_frame(example):
    dataset = Path(__file__).resolve().parents[2] / "dataset"
    asset = example.catalog["ad_13"]["media_path"]
    obs_id = "media-obs:0123456789ab"
    obs = {
        "observation_id": obs_id, "schema": "media-observation/1", "ad_id": "ad_13",
        "delivery_id": "delivery_02", "basis": "requested_window", "purpose": "creative_claim",
        "assets": [{"path": asset, "sha256": sha256((dataset / asset).read_bytes()).hexdigest()}],
        "extraction_status": "ok", "observation_status": "ok", "requested_window_ms": [0, 1000],
        "video_duration_ms": 10000, "contact_sheet_sha256": "a" * 64,
        "model_attempt_ids": ["att-0123456789abcdef"], "provider": "fixture", "model": "fixture",
        "frames": [{"frame_id": obs_id + "#f1", "index": 1, "requested_ms": 80, "decoded_ms": 80}],
        "features": [{"feature": "product", "present": "yes", "frames": [2]}],
    }
    events = defaultdict(list, media_observation=[{"observation": obs}])
    result = media_receipts(dataset, example, sample_row(), {}, {"media_observations": [obs]}, events)
    assert result.status == "fail"
    assert "delivery does not belong" in result.message and "unrecorded frame" in result.message


def test_clause_split_separates_sentences_that_end_in_a_number():
    from evaluator.receipts import split_clauses
    text = "ad_21 costs $4.67 and ad_23 costs $6.22. ad_23 in scope_295 is not funded; its rate is 10.17%."
    parts = split_clauses(text)
    assert parts[0] == "ad_21 costs $4.67 and ad_23 costs $6.22" and "scope_295" in parts[1]
    assert "$4.67" in parts[0]   # the decimal point inside a number is not a boundary


def test_comparison_clause_naming_the_other_placement_is_not_a_misbinding(example):
    row = sample_row()
    ent = lambda ad, sc: {"ad_id": ad, "scope_id": sc}
    claims = [{"field": "rationale", "fact_id": "F1", "entity": ent("ad_13", "scope_29"), "value": 110, "statistic": "allocation_usd",
               "unit": "USD", "basis": "plan", "sources": ["case_01"]},
              {"field": "rationale", "fact_id": "F2", "entity": ent("ad_12", "scope_110"), "value": 55, "statistic": "allocation_usd",
               "unit": "USD", "basis": "plan", "sources": ["case_01"]}]
    events, result = {"claims": [{"receipts": claims}]}, {"claims": claims}
    hist = measurements(example, example.placements)
    row["rationale"] = "It gets $110, against $55 for ad_12 in scope_110."          # comparison: both values receipted
    first = claim_checks(example, row, {}, result, events, hist)[0]
    assert first.status == "pass", first.message
    row["rationale"] = "The plan gives ad_12 in scope_110 $110."                    # the funded value attached to the wrong ad
    assert claim_checks(example, row, {}, result, events, hist)[0].status == "fail"


def test_funnel_claim_from_a_placeholder_report_is_checked_against_its_recorded_value(example):
    delivery = example.tables["deliveries"][0]
    report = {"report_id": "outcome-report_999", "delivery_id": delivery["delivery_id"], "event": "dashboard_display_count", "stage": "funnel",
              "count": 0, "reported_on": "2026-01-01", "settles_on": None,
              "measurement_definition": "Dashboard placeholder. The signed qualifying outcome report controls the decision."}
    example.tables["outcome_reports"].append(report)
    row = sample_row()
    row["rationale"] = "The dashboard display count is 0."
    claim = {"field": "rationale", "fact_id": "F1", "statistic": "funnel_count", "value": 0, "unit": "count", "basis": "observed",
             "entity": {"event": "dashboard_display_count", "stage": "funnel", "ad_id": delivery["ad_id"], "scope_id": delivery["scope_id"],
                        "delivery_id": delivery["delivery_id"]},
             "sources": ["outcome-report_999"]}
    events, result = {"claims": [{"receipts": [claim]}]}, {"claims": [claim]}
    hist = measurements(example, example.placements)
    first = claim_checks(example, row, {}, result, events, hist)[0]
    assert first.status == "pass", first.message
    claim["value"] = 7
    row["rationale"] = "The dashboard display count is 7."
    assert claim_checks(example, row, {}, result, events, hist)[0].status == "fail"


def test_codex_judge_runs_without_user_hooks_or_plugins(monkeypatch, tmp_path):
    from evaluator import providers
    seen = {}
    monkeypatch.setattr(providers, "invoke", lambda argv, prompt, root, timeout: seen.update(argv=argv) or (_ for _ in ()).throw(RuntimeError("stop")))
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    request = {"schema": {"type": "object"}, "model": "m", "instruction": "i", "body": {}}
    with pytest.raises(RuntimeError):
        providers.CodexProvider([str(exe)]).infer(request, [], 5)
    argv = seen["argv"]
    assert argv[argv.index("--disable") + 1] == "hooks" and "plugins" in argv and "read-only" in argv
