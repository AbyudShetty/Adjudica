"""Durable, per-payload checkpoints and inference-attempt receipts."""

from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4
import json
import os

from .common import canonical, digest, strict_json


def timestamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def atomic_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with pending.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(canonical(obj) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


class JudgeState:
    def __init__(self, root=None, *, resume=True):
        self.root = Path(root) if root is not None else None
        self.resume = resume
        self.lock = Lock()
        self.keys = set()
        self.new_attempts = {}
        self.checkpoints = {}
        self.activities = []
        self.warnings = set()

    def key(self, provider, run_id, case_id, request, images):
        return digest({
            "checkpoint_version": "judge-state/1", "provider": provider,
            "run_id": run_id, "case_id": case_id, "request": request, "media": images,
        })

    def load(self, key):
        with self.lock:
            self.keys.add(key)
        if not self.resume:
            return None
        if key in self.checkpoints:
            return self.checkpoints[key]
        if self.root is None:
            return None
        try:
            record = strict_json((self.root / "results" / f"{key}.json").read_text(encoding="utf-8"))
            if record.get("key") == key and record.get("result_sha256") == digest(record.get("result")):
                return record
            raise ValueError("bad checkpoint digest")
        except FileNotFoundError:
            return None
        except (AttributeError, OSError, ValueError):
            with self.lock:
                self.warnings.add(f"Invalid checkpoint ignored: {key}")
            return None

    def finish_phase(self, key, case_id, phase, output, media, *, resumed):
        record = {"key": key, "case_id": case_id, "phase": phase, "result": output,
                  "result_sha256": digest(output), "media": media}
        if not resumed and self.root:
            atomic_json(self.root / "results" / f"{key}.json", record)
        with self.lock:
            self.checkpoints[key] = record
            self.activities.append({"key": key, "case_id": case_id, "phase": phase, "resumed": resumed})

    def begin(self, key, row):
        row = dict(row, key=key, started_at=timestamp(), finished_at=None, outcome="interrupted_or_running")
        with self.lock:
            self.keys.add(key)
        self.write_attempt(row)
        return row

    def finish(self, attempt, usage, outcome, diagnostics):
        row = dict(attempt, usage=usage, finished_at=timestamp(), outcome=outcome, diagnostics=diagnostics)
        self.write_attempt(row)

    def write_attempt(self, row):
        attempt_id = row["usage"]["call_id"].rsplit(":", 1)[-1]
        if self.root:
            atomic_json(self.root / "attempts" / row["key"] / f"{attempt_id}.json", row)
        with self.lock:
            self.new_attempts[row["usage"]["call_id"]] = row

    def attempts(self):
        rows = self.new_attempts.copy()
        if self.root:
            for key in sorted(self.keys):
                for path in (self.root / "attempts" / key).glob("*.json"):
                    try:
                        item = strict_json(path.read_text(encoding="utf-8"))
                        if item["key"] != key or not item["usage"]["call_id"].endswith(":" + path.stem):
                            raise ValueError("receipt identity mismatch")
                        rows[item["usage"]["call_id"]] = item
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        self.warnings.add(f"Unreadable attempt receipt: {path.name}")
        return sorted(rows.values(), key=lambda row: (row["started_at"], row["usage"]["call_id"]))

    def audits(self):
        return [dict(record, input_sha256=key) for key, record in sorted(self.checkpoints.items())]
