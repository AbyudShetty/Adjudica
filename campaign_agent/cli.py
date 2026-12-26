"""Campaign budget agent: one command per run.

  python -m campaign_agent run --requests sample [--cases case_01,case_34] [--provider claude-cli|codex-cli|copilot-cli|antigravity-cli|none] [--model M]
  python -m campaign_agent run --requests scored --allow-scored          # full request set -> <repo>/output.csv
  python -m campaign_agent run --resume <run_id> ...                     # continue a run from its checkpoints
  python -m campaign_agent smoke                                         # provider capability smoke test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]   # repository root

from campaign_agent.agent import code_fingerprint, load_checkpoint, run_case, save_case
from campaign_agent.contracts import RunManifest, new_run_id, sha256_file, utc_now
from campaign_agent.evidence import DATASET_DIR, Dataset
from campaign_agent.llm import AntigravityCLIProvider, ClaudeCLIProvider, CodexCLIProvider, CopilotCLIProvider, Message, ProviderUnavailable, RateGate, ResponseCache, UsageSink
from campaign_agent.output import write_csv

REPO = CODE
FILES = {"sample": "sample_marketing_requests.csv", "scored": "marketing_requests.csv"}


DEFAULT_MODEL = {"claude-cli": "claude-sonnet-5-5", "codex-cli": "gpt-6.2-sol", "antigravity-cli": "gemini-4-hydrogen-low",
                 "copilot-cli": "auto"}


TEXT_ONLY = {"antigravity-cli"}   # providers that cannot inspect images (kept in sync with capabilities() by a test)


def make_provider(args, run_dir: Path, run_id: str):
    if args.provider == "none":
        return None
    cache = ResponseCache(REPO / ".cache" / "llm") if args.dev_cache else None   # dev-only, never packaged
    ledger = "usage.jsonl" if not args.worker_label else f"usage.{args.worker_label}.jsonl"
    kw = dict(cache=cache, sink=UsageSink(run_dir / ledger, run_id), timeout_s=args.timeout,
              gate=RateGate(args.min_interval), rate_limit_backoff_s=args.rate_limit_backoff,
              max_rate_limit_wait_s=args.max_rate_limit_wait)
    model = args.model or DEFAULT_MODEL[args.provider]
    if args.provider == "codex-cli":
        return CodexCLIProvider(model, reasoning_effort=args.reasoning_effort, **kw)
    if args.provider == "copilot-cli":
        return CopilotCLIProvider(model, reasoning_effort=args.reasoning_effort, **kw)
    if args.provider == "antigravity-cli":
        return AntigravityCLIProvider(model, **kw)
    return ClaudeCLIProvider(model, **kw)


def environment() -> dict:
    """Interpreter and package versions recorded in every manifest (reproducibility, not part of resume identity)."""
    out = {"python": platform.python_version(), "platform": platform.platform()}
    for pkg in ("numpy", "scipy", "pydantic", "opencv-python-headless", "jsonschema"):
        try:
            out[pkg] = version(pkg)
        except PackageNotFoundError:
            out[pkg] = None
    return out


def run_identity(args, reqs_file: str) -> dict:
    """What must be identical for a resume to continue a run (checkpoint provenance)."""
    return {"provider": args.provider, "model": args.model or DEFAULT_MODEL.get(args.provider),
            "reasoning_effort": args.reasoning_effort if args.provider in {"codex-cli", "copilot-cli"} else None,
            "code_sha256": code_fingerprint(), "requests_file": reqs_file,
            "route_sha256": hashlib.sha256((os.environ.get("ANTHROPIC_BASE_URL") or "").encode()).hexdigest()[:16],   # a different API route is a different run
            "prompt_fingerprints": {p.name: sha256_file(p) for p in sorted((CODE / "prompts").glob("*.md"))}}


def cmd_run(args) -> int:
    if args.requests == "scored" and not args.allow_scored:
        print("refusing scored run without --allow-scored", file=sys.stderr)
        return 2
    if args.provider in TEXT_ONLY and not args.allow_text_only:
        print(f"refusing: {args.provider} cannot inspect images, so media-dependent cases would be held or ungrounded. "
              "Use an image-capable provider, or pass --allow-text-only for text-only experiments.", file=sys.stderr)
        return 2
    if args.provider == "copilot-cli" and (args.model or DEFAULT_MODEL["copilot-cli"]) == "auto":
        print("warning: copilot-cli model is 'auto'; the model can differ between calls. Pin one with --model.", file=sys.stderr)
    ds = Dataset()
    reqs = ds.requests(FILES[args.requests])
    if args.cases:
        want = set(args.cases.split(","))
        reqs = [r for r in reqs if r.case_id in want]
    if args.cases_file:
        want = set(json.loads(Path(args.cases_file).read_text(encoding="utf-8"))["case_ids"])
        reqs = [r for r in reqs if r.case_id in want]
    run_id = args.resume or new_run_id()
    run_dir = CODE / "runs" / run_id
    cases_dir, trace_dir = run_dir / "cases", CODE / "traces" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    inputs = {str(p.relative_to(DATASET_DIR.parent)).replace("\\", "/"): sha256_file(p)
              for p in sorted(DATASET_DIR.rglob("*")) if p.is_file()}   # includes media assets (contracts/1.1)
    ident = run_identity(args, FILES[args.requests]) | {"dataset_sha256": hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()}
    if (run_dir / "manifest.json").exists():
        old = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        prev = old.get("model_config", {}).get("identity")
        diff = sorted(k for k in ident if (prev or {}).get(k) != ident[k]) if prev is not None else ["identity missing from manifest"]
        if set(old.get("case_ids") or []) != {r.case_id for r in reqs}:
            diff.append("case selection")   # a silent subset change would rewrite the CSV from a different case set
        if diff and not args.allow_identity_change:
            print(f"refusing to resume {run_id}: run identity differs ({', '.join(diff)}). Start a new run, or pass "
                  "--allow-identity-change to accept mixed provenance (each checkpoint records its own).", file=sys.stderr)
            return 2
        if diff:   # an accepted override leaves a run-level record the evaluator and reviewers can see
            with (run_dir / "identity_transitions.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": utc_now(), "differs": diff, "old": prev, "now": ident, "old_cases": old.get("case_ids"),
                                    "now_cases": [r.case_id for r in reqs]}) + chr(10))
    if not (run_dir / "manifest.json").exists():
        prompts = {p.name: sha256_file(p) for p in sorted((CODE / "prompts").glob("*.md"))}
        man = RunManifest(run_id=run_id, created_at=utc_now(), input_fingerprints=inputs, prompt_fingerprints=prompts,
                          model_config={"provider": args.provider, "model": args.model or DEFAULT_MODEL.get(args.provider), "concurrency": args.concurrency,
                        "identity": ident, "environment": environment()},
                          requests_file=FILES[args.requests], case_ids=[r.case_id for r in reqs])
        (run_dir / "manifest.json").write_text(man.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    provider = None if args.finalize else make_provider(args, run_dir, run_id)
    todo = []
    for r in reqs:
        p = cases_dir / f"{r.case_id}.json"
        if p.exists() and load_checkpoint(p) is None:
            print(f"  {r.case_id}: corrupt checkpoint, re-running", flush=True)
            p.replace(p.with_suffix(".corrupt"))
        if not p.exists():
            todo.append(r)
    if args.limit is not None:   # spend control: do at most N pending cases now, resume the rest in a later quota window
        todo = todo[:args.limit]
    print(f"{run_id}: {len(reqs)} cases, {len(todo)} to run", flush=True)
    if args.finalize and todo:
        print(f"cannot finalize: {len(todo)} cases still need checkpoints", file=sys.stderr)
        return 1
    if args.worker_label:
        configuration = run_dir / f"worker.{args.worker_label}.json"
        if configuration.exists():
            old = json.loads(configuration.read_text(encoding="utf-8"))
            if old["identity"] != ident or old["case_ids"] != [r.case_id for r in reqs]:
                print("worker configuration changed; use a new worker label", file=sys.stderr)
                return 2
        else:
            configuration.write_text(json.dumps({"identity": ident, "case_ids": [r.case_id for r in reqs],
                "concurrency": args.concurrency, "min_interval": args.min_interval, "started_at": utc_now()}, indent=2),
                encoding="utf-8")

    stop = threading.Event()   # circuit breaker: provider unavailable -> stop starting new cases

    def one(req):
        if stop.is_set():
            return req.case_id, "skipped (provider unavailable)"
        if load_checkpoint(cases_dir / f"{req.case_id}.json") is not None:
            return req.case_id, "already complete"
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
    full = args.requests == "scored" and not args.cases and not args.cases_file and len(rows) == len(ds.requests(FILES["scored"]))
    if full:   # only a complete run may write the root output.csv; pilots and subsets stay under runs/
        write_csv(rows, REPO / "output.csv")
    elif args.requests == "scored":
        print("subset of scored requests: root output.csv NOT written (pilot output stays in the run directory)")
    print(f"wrote {run_dir / 'output.csv'} ({len(rows)} rows)")
    return 0


def cmd_smoke(args) -> int:
    run_dir = CODE / "runs" / "smoke"
    run_dir.mkdir(parents=True, exist_ok=True)
    model = args.model or DEFAULT_MODEL[args.provider]
    kw = dict(sink=UsageSink(run_dir / "usage.jsonl", "smoke"), timeout_s=args.timeout, gate=RateGate(0))
    p = (CodexCLIProvider(model, **kw) if args.provider == "codex-cli"
         else CopilotCLIProvider(model, **kw) if args.provider == "copilot-cli"
         else AntigravityCLIProvider(model, **kw) if args.provider == "antigravity-cli"
         else ClaudeCLIProvider(model, **kw))
    caps = p.capabilities()
    schema = {"type": "object", "properties": {"sum": {"type": "integer"}, "items": {"type": "array", "items": {"type": "string"}}},
              "required": ["sum", "items"]}
    imgs = [next((DATASET_DIR / "media" / "dunkin").glob("*.jpg"))] if caps.images else []
    prompt = ("sum = 2+3; items = up to 3 food items visible in the image." if caps.images
              else "sum = 2+3; items = [\"coffee\", \"donut\"].")
    t = p.complete("Return JSON only.", [Message(prompt, imgs)], schema, role="smoke", case_id=None)
    print(json.dumps({"exe": p.exe, "capabilities": caps.__dict__, "status": t.status, "data": t.data, "usage": t.usage}, indent=2))
    return 0 if t.status == "ok" else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--requests", choices=FILES, default="sample")
    r.add_argument("--cases")
    r.add_argument("--provider", choices=["claude-cli", "codex-cli", "copilot-cli", "antigravity-cli", "none"], default="claude-cli")
    r.add_argument("--model", default=None, help="default per provider: claude-sonnet-5-5 / gpt-6.2-sol / auto")
    r.add_argument("--reasoning-effort", default="medium", help="codex-cli and copilot-cli")
    r.add_argument("--cases-file", help="JSON with a case_ids list (e.g. a pilot selection)")
    r.add_argument("--allow-identity-change", action="store_true")
    r.add_argument("--concurrency", type=int, default=3)
    r.add_argument("--timeout", type=int, default=300)
    r.add_argument("--min-interval", type=float, default=2.0, help="seconds between model call starts (shared across workers)")
    r.add_argument("--rate-limit-backoff", type=float, default=60.0, help="initial global cooldown after a 429 (doubles per retry)")
    r.add_argument("--max-rate-limit-wait", type=float, default=3600.0, help="total seconds a call may wait out rate limits before the run stops")
    r.add_argument("--limit", type=int, default=None, help="run at most N pending cases, then stop (resume later with --resume)")
    r.add_argument("--resume")
    r.add_argument("--worker-label", choices=["reserve", "recovery", "repairs"], help="Keep a concurrent worker's authentic usage ledger separate")
    r.add_argument("--finalize", action="store_true", help="Assemble the full CSV from existing verified checkpoints without inference")
    r.add_argument("--allow-scored", action="store_true")
    r.add_argument("--allow-text-only", action="store_true", help="permit a provider that cannot inspect images")
    r.add_argument("--dev-cache", action="store_true", help="development response cache under .cache/ (never packaged)")
    s = sub.add_parser("smoke")
    s.add_argument("--provider", choices=["claude-cli", "codex-cli", "copilot-cli", "antigravity-cli"], default="claude-cli")
    s.add_argument("--model", default=None)
    s.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()
    return {"run": cmd_run, "smoke": cmd_smoke}.get(a.cmd, lambda _: ap.print_help() or 2)(a)


if __name__ == "__main__":
    sys.exit(main())
