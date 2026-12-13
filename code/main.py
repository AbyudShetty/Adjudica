"""Campaign budget agent: one command per run.

  python code/main.py run --requests sample [--cases case_01,case_34] [--provider claude-cli|none] [--model M]
  python code/main.py run --requests scored --allow-scored          # full scored run -> <repo>/output.csv
  python code/main.py run --resume <run_id> ...                     # continue a run from its checkpoints
  python code/main.py smoke                                         # provider capability smoke test
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

CODE = Path(__file__).resolve().parent
sys.path.insert(0, str(CODE))

from agent.agent import load_checkpoint, run_case, save_case  # noqa: E402
from agent.contracts import RunManifest, new_run_id, sha256_file, utc_now  # noqa: E402
from agent.evidence import DATASET_DIR, Dataset  # noqa: E402
from agent.llm import ClaudeCLIProvider, Message, ProviderUnavailable, RateGate, ResponseCache, UsageSink  # noqa: E402
from agent.output import write_csv  # noqa: E402

REPO = CODE.parent
FILES = {"sample": "sample_marketing_requests.csv", "scored": "marketing_requests.csv"}


def make_provider(args, run_dir: Path, run_id: str):
    if args.provider == "none":
        return None
    cache = ResponseCache(REPO / ".cache" / "llm") if args.dev_cache else None   # dev-only, never packaged
    return ClaudeCLIProvider(args.model, cache=cache, sink=UsageSink(run_dir / "usage.jsonl", run_id), timeout_s=args.timeout,
                             gate=RateGate(args.min_interval), rate_limit_backoff_s=args.rate_limit_backoff,
                             max_rate_limit_wait_s=args.max_rate_limit_wait)


def cmd_run(args) -> int:
    if args.requests == "scored" and not args.allow_scored:
        print("refusing scored run without --allow-scored", file=sys.stderr)
        return 2
    ds = Dataset()
    reqs = ds.requests(FILES[args.requests])
    if args.cases:
        want = set(args.cases.split(","))
        reqs = [r for r in reqs if r.case_id in want]
    run_id = args.resume or new_run_id()
    run_dir = CODE / "runs" / run_id
    cases_dir, trace_dir = run_dir / "cases", CODE / "traces" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if not (run_dir / "manifest.json").exists():
        inputs = {str(p.relative_to(DATASET_DIR.parent)).replace("\\", "/"): sha256_file(p)
                  for p in sorted(DATASET_DIR.rglob("*")) if p.is_file()}   # includes media assets (contracts/1.1)
        prompts = {p.name: sha256_file(p) for p in sorted((CODE / "prompts").glob("*.md"))}
        man = RunManifest(run_id=run_id, created_at=utc_now(), input_fingerprints=inputs, prompt_fingerprints=prompts,
                          model_config={"provider": args.provider, "model": args.model, "concurrency": args.concurrency},
                          requests_file=FILES[args.requests], case_ids=[r.case_id for r in reqs])
        (run_dir / "manifest.json").write_text(man.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    provider = make_provider(args, run_dir, run_id)
    todo = []
    for r in reqs:
        p = cases_dir / f"{r.case_id}.json"
        if p.exists() and load_checkpoint(p) is None:
            print(f"  {r.case_id}: corrupt checkpoint, re-running", flush=True)
            p.replace(p.with_suffix(".corrupt"))
        if not p.exists():
            todo.append(r)
    print(f"{run_id}: {len(reqs)} cases, {len(todo)} to run", flush=True)

    stop = threading.Event()   # circuit breaker: provider unavailable -> stop starting new cases

    def one(req):
        if stop.is_set():
            return req.case_id, "skipped (provider unavailable)"
        try:
            res = run_case(ds, req, provider, run_id, trace_dir, run_dir / "work")
        except ProviderUnavailable:
            stop.set()
            raise
        save_case(res, cases_dir)
        return req.case_id, res.status

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futs = {pool.submit(one, r): r.case_id for r in todo}
        for f in as_completed(futs):
            try:
                cid, st = f.result()
                print(f"  {cid}: {st}", flush=True)
            except Exception as e:  # keep the run going; the case stays without a checkpoint and is retried on resume
                print(f"  {futs[f]}: EXCEPTION {type(e).__name__}: {e}", flush=True)
    rows, missing = [], []
    for r in reqs:
        p = cases_dir / f"{r.case_id}.json"
        body = load_checkpoint(p) if p.exists() else None
        if body is not None:
            rows.append(body["output_row"])
        else:
            missing.append(r.case_id)
    if missing:
        print(f"incomplete: {len(missing)} cases without results; rerun with --resume {run_id}", file=sys.stderr)
        return 1
    write_csv(rows, run_dir / "output.csv")
    if args.requests == "scored":
        write_csv(rows, REPO / "output.csv")
    print(f"wrote {run_dir / 'output.csv'} ({len(rows)} rows)")
    return 0


def cmd_smoke(args) -> int:
    run_dir = CODE / "runs" / "smoke"
    run_dir.mkdir(parents=True, exist_ok=True)
    p = ClaudeCLIProvider(args.model, sink=UsageSink(run_dir / "usage.jsonl", "smoke"), timeout_s=args.timeout, gate=RateGate(0))
    caps = p.capabilities()
    schema = {"type": "object", "properties": {"sum": {"type": "integer"}, "items": {"type": "array", "items": {"type": "string"}}},
              "required": ["sum", "items"]}
    img = next((DATASET_DIR / "media" / "dunkin").glob("*.jpg"))
    t = p.complete("Return JSON only.", [Message("sum = 2+3; items = up to 3 food items visible in the image.", [img])], schema,
                   role="smoke", case_id=None)
    print(json.dumps({"exe": p.exe, "capabilities": caps.__dict__, "status": t.status, "data": t.data, "usage": t.usage}, indent=2))
    return 0 if t.status == "ok" else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--requests", choices=FILES, default="sample")
    r.add_argument("--cases")
    r.add_argument("--provider", choices=["claude-cli", "none"], default="claude-cli")
    r.add_argument("--model", default="claude-sonnet-5-5")
    r.add_argument("--concurrency", type=int, default=3)
    r.add_argument("--timeout", type=int, default=300)
    r.add_argument("--min-interval", type=float, default=2.0, help="seconds between model call starts (shared across workers)")
    r.add_argument("--rate-limit-backoff", type=float, default=60.0, help="initial global cooldown after a 429 (doubles per retry)")
    r.add_argument("--max-rate-limit-wait", type=float, default=3600.0, help="total seconds a call may wait out rate limits before the run stops")
    r.add_argument("--resume")
    r.add_argument("--allow-scored", action="store_true")
    r.add_argument("--dev-cache", action="store_true", help="development response cache under .cache/ (never packaged)")
    s = sub.add_parser("smoke")
    s.add_argument("--model", default="claude-sonnet-5-5")
    s.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()
    return {"run": cmd_run, "smoke": cmd_smoke}.get(a.cmd, lambda _: ap.print_help() or 2)(a)


if __name__ == "__main__":
    sys.exit(main())
