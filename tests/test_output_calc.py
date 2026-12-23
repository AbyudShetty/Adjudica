import json
from fractions import Fraction

import pytest

from campaign_agent.contracts import OUTPUT_HEADER
from campaign_agent.metrics import calc_limit_count, calc_rate_with_delta, calc_test_cost, round2, run_calculator
from campaign_agent.output import read_csv, write_csv


def row(**kw):
    base = dict(case_id="case_1", allocations_json=[{"ad_variant_id": "ad_1", "scope": {"scope_id": "s"}, "allocation_usd": 55}],
                unallocated_budget_usd=15, decision_metrics_json=[], creative_recommendations_json=[],
                comparisons_json=[{"status": "proposed", "comparison_id": None, "arms": ["a", "b"], "varied": ["x"], "held_fixed": ["y"]}],
                evidence_refs_json=[{"source_id": "case_1", "detail": "Café “quoted”, with commas"}],
                rationale='Use ad_1, not "ad_2",\nbecause…')
    return base | kw


def test_csv_exact_header_lf_utf8_compact(tmp_path):
    p = tmp_path / "out.csv"
    write_csv([row()], p)
    raw = p.read_bytes()
    assert raw.decode("utf-8").splitlines()[0] == ",".join(OUTPUT_HEADER)
    assert b"\r\n" not in raw and raw.endswith(b"\n")
    back = read_csv(p)[0]
    assert json.loads(back["comparisons_json"])[0]["comparison_id"] is None
    assert back["allocations_json"] == '[{"ad_variant_id":"ad_1","scope":{"scope_id":"s"},"allocation_usd":55}]'
    assert "\n" not in back["rationale"] and back["unallocated_budget_usd"] == "15"


def test_csv_rejects_non_array_and_nan(tmp_path):
    with pytest.raises(AssertionError):
        write_csv([row(comparisons_json={"status": "x"})], tmp_path / "a.csv")
    with pytest.raises(ValueError):
        write_csv([row(evidence_refs_json=[{"source_id": "x", "detail": float("nan")}])], tmp_path / "b.csv")


def test_rounding_and_calculators():
    assert round2(Fraction(82, 16)) == 5.12 and round2(Fraction(1, 30) * 100) == 3.33
    assert calc_rate_with_delta(1, 16, d_num=1)["value"] == 12.5          # one more return in same cohort
    assert calc_rate_with_delta(47, 50, d_num=-1)["value"] == 92.0         # one verified project fails
    assert calc_limit_count(24, "<=", 6)["value"] == 1                     # max late orders tolerable at 6% of 24
    assert calc_limit_count(50, ">=", 94)["value"] == 47
    t = calc_test_cost(2, 25, 0, 30)
    assert (t["estimated_cost_usd"], t["fits_budget"], t["shortfall_usd"], t["per_arm_affordable_usd"]) == (50.0, False, 20.0, 15.0)
    assert run_calculator("nope", {})["error"].startswith("unknown")
