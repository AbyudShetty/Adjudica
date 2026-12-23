"""Exact output serialization (UTF-8, LF, compact single-line JSON arrays) and deterministic row parts."""
from __future__ import annotations

import csv
import io
import json
import math
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

from campaign_agent.contracts import OUTPUT_HEADER, Request
from campaign_agent.metrics import F, PairMetric, money_out, round2


def num_out(x: Optional[Fraction]) -> Optional[float | int]:
    if x is None:
        return None
    r = round2(x)
    return int(r) if r == int(r) and x.denominator == 1 else r


def metric_row(req: Request, m: PairMetric) -> dict:
    unit = "count" if req.objective == "max_confirmed_outcomes" else "USD"
    return {
        "ad_variant_id": m.ad_id,
        "scope": {"scope_id": m.scope_id},
        "spend_usd": round2(m.spend),
        "qualifying_outcomes": m.outcomes,
        "primary": {"name": req.objective, "value": num_out(m.primary_value) if req.objective == "max_confirmed_outcomes" else round2(m.primary_value),
                    "unit": unit, "status": m.primary_status},
        "secondary": {"name": req.secondary_metric, "value": round2(m.secondary_pct), "unit": "percent",
                      "status": m.secondary_status, "operator": req.secondary_operator,
                      "limit": num_out(F(req.secondary_limit_pct)), "meets_limit": m.meets_limit,
                      "numerator": m.numerator, "denominator": m.denominator},
    }


def allocation_rows(plan) -> list[dict]:
    return [{"ad_variant_id": a["ad_id"], "scope": {"scope_id": a["scope_id"]}, "allocation_usd": money_out(a["amount"])}
            for a in plan.allocations]


def dumps(obj: Any) -> str:
    def bad(o):
        raise TypeError(f"not JSON serializable: {type(o)}")
    s = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=bad)
    assert "\n" not in s
    return s


def to_csv_record(row: dict) -> list[str]:
    for k in ("allocations_json", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json"):
        v = row[k]
        assert isinstance(v, list) and all(isinstance(e, dict) for e in v), f"{k} must be an array of objects"
    u = row["unallocated_budget_usd"]
    assert isinstance(u, (int, float)) and not (isinstance(u, float) and math.isnan(u))
    return [row["case_id"], dumps(row["allocations_json"]), str(u), dumps(row["decision_metrics_json"]),
            dumps(row["creative_recommendations_json"]), dumps(row["comparisons_json"]),
            dumps(row["evidence_refs_json"]), row["rationale"].replace("\r", " ").replace("\n", " ").strip()]


def write_csv(rows: list[dict], path: Path) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(OUTPUT_HEADER)
    for r in rows:
        w.writerow(to_csv_record(r))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(buf.getvalue().encode("utf-8"))
    tmp.replace(path)


def read_csv(path: Path) -> list[dict]:
    raw = path.read_bytes()
    assert b"\r\n" not in raw, "CRLF found"
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"), newline="")))
    return rows
