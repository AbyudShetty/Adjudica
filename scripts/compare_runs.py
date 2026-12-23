"""Compare two runs of the same cases: allocation maps, balances, interpreted constraint inventory, unresolved obligations."""
import glob, json, sys
from pathlib import Path
CODE = Path(__file__).resolve().parents[1]

def load(run):
    out = {}
    for p in glob.glob(str(CODE / "runs" / run / "cases" / "*.json")):
        c = json.load(open(p, encoding="utf-8")); out[c["case_id"]] = c
    return out

def alloc(c): return sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in c["output_row"]["allocations_json"])
def inv(c):
    s = c["spec"]
    return {k: len(s[k]) for k in ("spend_caps", "prohibitions", "min_evidence", "rate_constraints", "terms", "bookings", "exclusive_groups", "capacity_limits", "assessments") if s.get(k)} | \
           {"unresolved": len([o for o in s["obligations"] if o["resolution"] in ("unresolved", "conflict", "missing_evidence", "unsupported")]),
            "experiment": bool(s.get("experiment")), "ordering": s["objective"]["ordering"], "mode": s["mode"]}

a, b = load(sys.argv[1]), load(sys.argv[2])
common = sorted(set(a) & set(b), key=lambda c: int(c.split("_")[1]))
same = [c for c in common if alloc(a[c]) == alloc(b[c]) and a[c]["output_row"]["unallocated_budget_usd"] == b[c]["output_row"]["unallocated_budget_usd"]]
print(f"common {len(common)}; identical allocation+balance {len(same)}; differ {sorted(set(common)-set(same), key=lambda c:int(c.split('_')[1]))}")
for c in common:
    ia, ib = inv(a[c]), inv(b[c])
    if c not in same or ia != ib:
        print(f"== {c} [{a[c]['status']} vs {b[c]['status']}]")
        if c not in same: print("   A", alloc(a[c]), a[c]["output_row"]["unallocated_budget_usd"], "\n   B", alloc(b[c]), b[c]["output_row"]["unallocated_budget_usd"])
        if ia != ib: print("   spec A", ia, "\n   spec B", ib)
