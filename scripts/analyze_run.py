"""Run analysis: allocation match vs worked plans (sample runs only), statuses, unresolved obligations, tool use, usage, throughput."""
import argparse, collections, csv, datetime as dt, glob, json
from pathlib import Path
CODE = Path(__file__).resolve().parents[1]
ap = argparse.ArgumentParser(); ap.add_argument("run"); ap.add_argument("--samples", action="store_true"); a = ap.parse_args()
R = CODE / "runs" / a.run
cases = {}
for p in sorted(glob.glob(str(R / "cases" / "*.json"))):
    c = json.load(open(p, encoding="utf-8")); cases[c["case_id"]] = c
print(f"run {a.run}: {len(cases)} cases; provider(s) {sorted({x for c in cases.values() for x in c['provenance']['providers']})} models {sorted({x for c in cases.values() for x in c['provenance']['resolved_models']})}")
print("status", dict(collections.Counter(c["status"] for c in cases.values())))
if a.samples:
    gold = {r["case_id"]: r for r in csv.DictReader(open(CODE / "dataset" / "sample_output.csv", encoding="utf-8", newline=""))}
    key = lambda al: sorted((x["ad_variant_id"], x["scope"]["scope_id"], float(x["allocation_usd"])) for x in al)
    m = [cid for cid, c in cases.items() if key(c["output_row"]["allocations_json"]) == key(json.loads(gold[cid]["allocations_json"]))
         and float(c["output_row"]["unallocated_budget_usd"]) == float(gold[cid]["unallocated_budget_usd"])]
    print(f"allocation+balance match {len(m)}/{len(cases)}; diff: {sorted(set(cases) - set(m))}")
vals = collections.Counter(); 
for cid, c in cases.items():
    for v in c["validation"]:
        if v["status"] in ("fail", "warn"): vals[(v["status"], v["check_id"].split(".")[0] + "." + ".".join(v["check_id"].split(".")[1:2]))] += 1
print("validation fail/warn", dict(vals))
unres = {cid: [o for o in c["spec"]["obligations"] if o["resolution"] in ("unresolved", "conflict", "missing_evidence", "unsupported")] for cid, c in cases.items()}
print("unresolved obligations:", {cid: [(o["id"], o["resolution"], (o["affects"] and "scoped") or "WHOLE-PLAN") for o in os_] for cid, os_ in unres.items() if os_})
print("media:", dict(collections.Counter(o["origin"].split(":")[0] for c in cases.values() for o in c["media_observations"])),
      "| creative recs", sum(len(c["output_row"]["creative_recommendations_json"]) for c in cases.values()),
      "| allocations", sum(len(c["output_row"]["allocations_json"]) for c in cases.values()),
      "| held/zero-alloc cases", [cid for cid, c in cases.items() if not c["output_row"]["allocations_json"]])
U = [json.loads(l) for l in open(R / "usage.jsonl", encoding="utf-8")]
by = collections.defaultdict(lambda: [0, 0, 0, 0.0, 0, 0])
for u in U:
    b = by[(u["provider"], u["role"])]; b[0] += 1; b[1] += (u["input_tokens"] or 0) + (u["cache_creation_input_tokens"] or 0) + (u["cache_read_input_tokens"] or 0)
    b[2] += u["output_tokens"] or 0; b[3] += u["cost_usd_reported"] or 0; b[4] += u["status"] != "ok"; b[5] += u["latency_ms"] or 0
for k, v in sorted(by.items()): print(f"  {k[0]:24s} {k[1]:11s} attempts={v[0]:4d} in={v[1]:8d} out={v[2]:7d} nonok={v[4]:3d} cost_reported=${v[3]:.2f} mean_lat_s={v[5]/v[0]/1000:.1f}")
ok = [u for u in U if u["status"] == "ok"]
print(f"attempts {len(U)} (non-ok {len(U) - len(ok)}), per case {len(U)/max(1,len(cases)):.1f}; tokens/case {sum((u['input_tokens'] or 0)+(u['output_tokens'] or 0)+(u['cache_creation_input_tokens'] or 0)+(u['cache_read_input_tokens'] or 0) for u in U)/max(1,len(cases)):.0f}")
ts = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
durs, spans = [], []
for f in glob.glob(str(CODE / "traces" / a.run / "case_*.jsonl")):
    if "aborted" in f: continue
    ev = [json.loads(l) for l in open(f, encoding="utf-8")]
    spans.append((ts(ev[0]["ts"]), ts(ev[-1]["ts"]))); durs.append((spans[-1][1] - spans[-1][0]).total_seconds())
if spans:
    wall = (max(e for _, e in spans) - min(s for s, _ in spans)).total_seconds()
    print(f"wall {wall/60:.1f} min; per-case mean {sum(durs)/len(durs):.0f}s max {max(durs):.0f}s; throughput {len(spans)/wall*3600:.0f} cases/h")
tools = collections.Counter()
for f in glob.glob(str(CODE / "traces" / a.run / "case_*.jsonl")):
    for l in open(f, encoding="utf-8"):
        e = json.loads(l)
        if e["type"] == "tool_request": tools[(e["payload"]["tool"], e["payload"].get("origin"))] += 1
print("tool requests", dict(tools))
