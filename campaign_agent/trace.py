"""Append-only per-case trace writer (TraceEvent JSONL, see docs/contracts.md §5)."""
from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

from campaign_agent.contracts import TraceEvent, utc_now


def _jsonable(o: Any) -> Any:
    if isinstance(o, Fraction):
        return str(o)
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_jsonable(v) for v in o]
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json", by_alias=True)
    return o


class Tracer:
    def __init__(self, run_id: str, case_id: Optional[str], path: Optional[Path]):
        self.run_id, self.case_id, self.path, self.seq, self.events = run_id, case_id, path, 0, []
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size:   # an aborted attempt (e.g. provider outage): keep it for audit
                n = len(list(path.parent.glob(f"{path.stem}.aborted-*.jsonl"))) + 1
                path.replace(path.with_name(f"{path.stem}.aborted-{n}.jsonl"))
            path.write_text("", encoding="utf-8")

    def emit(self, type_: str, payload: dict) -> None:
        self.seq += 1
        ev = TraceEvent(run_id=self.run_id, case_id=self.case_id, seq=self.seq, ts=utc_now(), type=type_, payload=_jsonable(payload))
        line = ev.model_dump_json(by_alias=True)
        self.events.append(json.loads(line))
        if self.path:
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line + "\n")


def llm_event(provider, res, **extra) -> dict:
    """llm_call payload (contracts/1.1): attempt ids shared with usage.jsonl, payload hashes, resolved model, cache origin."""
    return {**extra, "call_id": res.attempts[-1]["attempt_id"] if res.attempts else None,
            "provider": getattr(provider, "name", None), "model": getattr(provider, "model", None),
            "resolved_model": res.resolved_model, "status": res.status, "cache_hit": res.cache_hit,
            "attempt_ids": [a["attempt_id"] for a in res.attempts], "attempts": res.attempts,
            "prompt_sha256": res.prompt_sha256, "schema_sha256": res.schema_sha256, "usage": res.usage}
