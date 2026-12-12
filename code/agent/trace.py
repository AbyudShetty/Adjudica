"""Append-only per-case trace writer (TraceEvent JSONL, see docs/contracts.md §5)."""
from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

from agent.contracts import TraceEvent, utc_now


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
            path.write_text("", encoding="utf-8")

    def emit(self, type_: str, payload: dict) -> None:
        self.seq += 1
        ev = TraceEvent(run_id=self.run_id, case_id=self.case_id, seq=self.seq, ts=utc_now(), type=type_, payload=_jsonable(payload))
        line = ev.model_dump_json(by_alias=True)
        self.events.append(json.loads(line))
        if self.path:
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line + "\n")
