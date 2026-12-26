"""Measured inference consumption for a run, with a labelled projection for a larger run.

  python scripts/usage_summary.py <run_id> [--project 500] [--workers 3]

Reads runs/<run_id>/usage*.jsonl (every attempt, including failed ones) and the case checkpoints.
Measured numbers come from the ledger; the projection scales the per-case means and is an estimate.
"""
import argparse
import collections
import glob
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))] if values else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--project", type=int, default=500, help="cases in the projected run")
    ap.add_argument("--workers", type=int, default=3, help="concurrency assumed for the wall-clock projection")
    a = ap.parse_args()
    run = ROOT / "runs" / a.run
    rows = [json.loads(line) for f in sorted(glob.glob(str(run / "usage*.jsonl"))) for line in open(f, encoding="utf-8") if line.strip()]
    cases = {Path(p).stem for p in glob.glob(str(run / "cases" / "*.json"))}
    n = max(1, len(cases))
    by_role = collections.defaultdict(list)
    for r in rows:
        by_role[r["role"]].append(r)
    tin = lambda r: (r["input_tokens"] or 0) + (r["cache_creation_input_tokens"] or 0) + (r["cache_read_input_tokens"] or 0)
    print(f"MEASURED  run {a.run}: {len(cases)} cases, {len(rows)} attempts ({len(rows) / n:.1f} per case)")
    print(f"{'role':12s}{'attempts':>9s}{'non-ok':>8s}{'in tok':>11s}{'out tok':>9s}{'reason':>8s}{'lat p50 s':>10s}{'p95 s':>7s}")
    for role, rs in sorted(by_role.items()):
        lat = [(r["latency_ms"] or 0) / 1000 for r in rs]
        print(f"{role:12s}{len(rs):9d}{sum(r['status'] != 'ok' for r in rs):8d}{sum(tin(r) for r in rs):11d}"
              f"{sum(r['output_tokens'] or 0 for r in rs):9d}{sum(r.get('reasoning_tokens') or 0 for r in rs):8d}"
              f"{statistics.median(lat):10.1f}{pct(lat, .95):7.1f}")
    tot_in, tot_out = sum(tin(r) for r in rows), sum(r["output_tokens"] or 0 for r in rows)
    repairs = sum(1 for r in rows if r["role"] == "repair")
    retried = sum(1 for r in rows if (r.get("retries") or 0) > 0 or r["status"] != "ok")
    cost = [r["cost_usd_reported"] for r in rows if r.get("cost_usd_reported") is not None]
    print(f"per case: calls {len(rows) / n:.1f}, input tokens {tot_in / n:,.0f}, output tokens {tot_out / n:,.0f}, "
          f"repair calls {repairs / n:.2f}, retried-or-failed attempts {retried / n:.2f}")
    print("provider-reported cost: " + (f"${sum(cost):.2f} over {len(cost)} attempts" if cost else "not reported"))
    unknown = sum(1 for r in rows if r["status"] != "ok" and r["input_tokens"] is None and r["output_tokens"] is None)
    if unknown:   # a killed/timed-out call reports no usage, so every token and cost total above is a lower bound
        print(f"WARNING: {unknown} non-ok attempts report no usage; token and cost totals are a LOWER BOUND.")
    busy = sum((r["latency_ms"] or 0) for r in rows) / 1000
    print(f"model time per case {busy / n:.0f}s (sum of call latencies; wall clock is lower with concurrency)")
    k = a.project
    print(f"\nESTIMATE  {k} cases from the per-case means above (not measured):")
    print(f"  calls ~{len(rows) / n * k:,.0f}; input tokens ~{tot_in / n * k:,.0f}; output tokens ~{tot_out / n * k:,.0f}")
    print(f"  wall clock at {a.workers} workers, ignoring rate limits: ~{busy / n * k / a.workers / 3600:.1f} h")


if __name__ == "__main__":
    main()
