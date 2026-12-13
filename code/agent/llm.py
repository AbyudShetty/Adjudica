"""Provider-independent inference interface.

Capabilities: schema-constrained JSON, application-controlled tools (the model returns tool requests; the
application dispatches them from a restricted registry), optional images, normalized usage.
Adapters: ClaudeCLIProvider (live; `claude -p`, all built-in tools disabled, user/project settings, MCP and
slash commands isolated) and FixtureProvider (offline tests). Credentials stay external to the repo.

Every inference ATTEMPT (including retries and cache hits) gets an immutable attempt_id that appears in both
usage.jsonl and the llm_call trace event, with prompt/schema hashes, resolved model and cache origin.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from agent.contracts import UsageRecord, sha256_json


class ProviderUnavailable(RuntimeError):
    """Transient provider failure (rate limit, timeout, transport) after retries: the case must not be checkpointed."""


@dataclass
class Message:
    text: str
    images: list[Path] = field(default_factory=list)   # local image files (jpg/png)


@dataclass
class LLMResult:
    data: Optional[dict]
    status: str                    # ok | error | schema_error | timeout | rate_limited
    usage: dict
    cache_hit: bool
    raw: Optional[str] = None
    error: Optional[str] = None
    attempts: list[dict] = field(default_factory=list)   # [{attempt_id, status, error, latency_ms}]
    prompt_sha256: Optional[str] = None
    schema_sha256: Optional[str] = None
    resolved_model: Optional[str] = None


@dataclass
class Capabilities:
    structured_output: bool
    images: bool
    tool_calls: str                # "application"
    usage_reporting: bool


def payload_hashes(system: str, messages: list[Message], schema: dict) -> tuple[str, str]:
    msgs = [{"text": m.text, "images": [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in m.images]} for m in messages]
    return sha256_json({"system": system, "messages": msgs}), sha256_json(schema)


class Provider:
    name = "abstract"
    model = ""

    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    def complete(self, system: str, messages: list[Message], schema: dict, *, role: str, case_id: Optional[str]) -> LLMResult:
        raise NotImplementedError


class UsageSink:
    """Thread-safe writer for usage.jsonl: one UsageRecord per attempt, keyed by an immutable attempt_id."""

    def __init__(self, path: Optional[Path], run_id: str):
        self.path, self.run_id, self._lock = path, run_id, threading.Lock()

    def record_attempt(self, *, case_id, role, provider, model, status, cache_hit, usage, attempt_id, latency_ms,
                       retry_index, prompt_sha256, schema_sha256, resolved_model, cache_origin) -> None:
        u = usage or {}
        rec = UsageRecord(run_id=self.run_id, case_id=case_id, role=role, provider=provider, model=model,
                          call_id=attempt_id, attempt_id=attempt_id, status=status, cache_hit=cache_hit,
                          input_tokens=u.get("input_tokens"), output_tokens=u.get("output_tokens"),
                          cache_creation_input_tokens=u.get("cache_creation_input_tokens"),
                          cache_read_input_tokens=u.get("cache_read_input_tokens"), cost_usd_reported=u.get("cost_usd"),
                          latency_ms=latency_ms, retries=retry_index, prompt_sha256=prompt_sha256, schema_sha256=schema_sha256,
                          resolved_model=resolved_model, cache_origin=cache_origin)
        if self.path:
            with self._lock, open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(rec.model_dump_json(by_alias=True) + "\n")


class RateGate:
    """Process-wide pacing shared by all threads: minimum spacing between call starts and a global cooldown
    after a rate-limit response (so concurrent workers back off together instead of hammering the limit)."""

    def __init__(self, min_interval_s: float = 0.0):
        self.min_interval_s, self._lock, self._next_start, self.cooldown_until = min_interval_s, threading.Lock(), 0.0, 0.0
        self.rate_limit_events = 0

    def wait(self) -> float:
        with self._lock:
            now = time.time()
            start = max(now, self._next_start, self.cooldown_until)
            self._next_start = start + self.min_interval_s
        delay = start - time.time()
        if delay > 0:
            time.sleep(delay)
        return max(0.0, delay)

    def rate_limited(self, seconds: float) -> None:
        with self._lock:
            self.rate_limit_events += 1
            self.cooldown_until = max(self.cooldown_until, time.time() + seconds)


class ResponseCache:
    """Development-only response cache (never shipped; see ADR D9)."""

    def __init__(self, root: Optional[Path]):
        self.root = root
        if root:
            root.mkdir(parents=True, exist_ok=True)

    def key(self, provider: str, model: str, prompt_sha: str, schema_sha: str) -> str:
        return sha256_json({"p": provider, "m": model, "prompt": prompt_sha, "schema": schema_sha})

    def get(self, k: str) -> Optional[dict]:
        p = self.root / f"{k}.json" if self.root else None
        return json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else None

    def put(self, k: str, v: dict) -> None:
        if self.root:
            tmp = self.root / f"{k}.tmp"
            tmp.write_text(json.dumps(v), encoding="utf-8")
            tmp.replace(self.root / f"{k}.json")


def resolve_claude_exe() -> str:
    """Native CLI binary (avoids cmd.exe re-parsing JSON args on Windows). Override with CLAUDE_CLI_EXE."""
    if os.environ.get("CLAUDE_CLI_EXE"):
        return os.environ["CLAUDE_CLI_EXE"]
    found = shutil.which("claude") or "claude"
    native = Path(found).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    return str(native) if native.exists() else found


def is_rate_limit(err: Optional[str]) -> bool:
    e = (err or "").lower()
    return "429" in e or ("rate" in e and "limit" in e) or "overloaded" in e or "529" in e


class ClaudeCLIProvider(Provider):
    name = "anthropic-claude-cli"

    def __init__(self, model: str = "claude-sonnet-5-5", *, timeout_s: int = 300, max_retries: int = 4,
                 cache: Optional[ResponseCache] = None, sink: Optional[UsageSink] = None, exe: Optional[str] = None,
                 gate: Optional[RateGate] = None, rate_limit_backoff_s: float = 60.0, max_rate_limit_wait_s: float = 3600.0):
        self.model, self.timeout_s, self.max_retries, self.cache, self.sink = model, timeout_s, max_retries, cache, sink
        self.exe = exe or resolve_claude_exe()
        self.gate = gate or RateGate()
        self.rate_limit_backoff_s = rate_limit_backoff_s
        self.max_rate_limit_wait_s = max_rate_limit_wait_s   # quota windows observed to clear in minutes to tens of minutes
        self._workdir = Path(tempfile.mkdtemp(prefix="cc_rt_"))   # neutral cwd: no project CLAUDE.md / settings

    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=True, images=True, tool_calls="application", usage_reporting=True)

    def _payload(self, messages: list[Message]) -> str:
        content: list[dict] = []
        for m in messages:
            content.append({"type": "text", "text": m.text})
            for p in m.images:
                mt = "image/png" if str(p).lower().endswith(".png") else "image/jpeg"
                content.append({"type": "image", "source": {"type": "base64", "media_type": mt,
                                                            "data": base64.b64encode(Path(p).read_bytes()).decode()}})
        return json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"

    def _invoke(self, system: str, messages: list[Message], schema: dict) -> LLMResult:
        sysfile = self._workdir / f"sys_{hashlib.sha256(system.encode()).hexdigest()[:16]}.md"
        if not sysfile.exists():
            sysfile.write_text(system, encoding="utf-8")
        cmd = [self.exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--json-schema", json.dumps(schema, separators=(",", ":")), "--tools", "", "--no-session-persistence",
               "--model", self.model, "--system-prompt-file", str(sysfile), "--setting-sources", "",
               "--strict-mcp-config", "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections"]
        try:
            p = subprocess.run(cmd, input=self._payload(messages), capture_output=True, text=True, encoding="utf-8",
                               timeout=self.timeout_s, cwd=self._workdir)
        except subprocess.TimeoutExpired:
            return LLMResult(None, "timeout", {}, False, error="timeout")
        result = None
        for line in p.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "result":
                result = ev
        if result is None:
            return LLMResult(None, "error", {}, False, raw=p.stdout[-2000:], error=(p.stderr or "no result event")[-500:])
        u = result.get("usage") or {}
        resolved = ",".join((result.get("modelUsage") or {}).keys()) or None
        usage = {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                 "cache_creation_input_tokens": u.get("cache_creation_input_tokens"),
                 "cache_read_input_tokens": u.get("cache_read_input_tokens"), "cost_usd": result.get("total_cost_usd")}
        data = result.get("structured_output")
        if result.get("is_error") or not isinstance(data, dict):
            err = str(result.get("api_error_status") or result.get("subtype"))
            st = "error" if result.get("is_error") else "schema_error"
            return LLMResult(None, st, usage, False, raw=str(result.get("result"))[:2000], error=err, resolved_model=resolved)
        return LLMResult(data, "ok", usage, False, resolved_model=resolved)

    def complete(self, system, messages, schema, *, role, case_id) -> LLMResult:
        psha, ssha = payload_hashes(system, messages, schema)
        k = self.cache.key(self.name, self.model, psha, ssha) if self.cache else None
        if k and (hit := self.cache.get(k)):
            aid = f"att-{uuid.uuid4().hex[:16]}"
            if self.sink:
                self.sink.record_attempt(case_id=case_id, role=role, provider=self.name, model=self.model, status="ok", cache_hit=True,
                                         usage=hit["usage"], attempt_id=aid, latency_ms=0, retry_index=0, prompt_sha256=psha,
                                         schema_sha256=ssha, resolved_model=hit.get("resolved_model"), cache_origin="dev_cache")
            return LLMResult(hit["data"], "ok", hit["usage"], True, prompt_sha256=psha, schema_sha256=ssha,
                             resolved_model=hit.get("resolved_model"),
                             attempts=[{"attempt_id": aid, "status": "ok", "cache_origin": "dev_cache"}])
        attempts, res, i, limited_wait, errors = [], None, 0, 0.0, 0
        while True:
            waited = self.gate.wait()
            aid, t0 = f"att-{uuid.uuid4().hex[:16]}", time.time()
            res = self._invoke(system, messages, schema)
            lat = int((time.time() - t0) * 1000)
            limited = res.status == "error" and is_rate_limit(res.error)
            attempts.append({"attempt_id": aid, "status": "rate_limited" if limited else res.status, "error": res.error,
                             "latency_ms": lat, "gate_wait_s": round(waited, 1)})
            if self.sink:
                self.sink.record_attempt(case_id=case_id, role=role, provider=self.name, model=self.model, status=res.status,
                                         cache_hit=False, usage=res.usage, attempt_id=aid, latency_ms=lat, retry_index=i,
                                         prompt_sha256=psha, schema_sha256=ssha, resolved_model=res.resolved_model, cache_origin=None)
            if res.status in ("ok", "schema_error"):
                break
            if limited:   # rate limits: global cooldown, bounded by total wait (not by attempt count)
                limited_wait += waited
                cool = min(900.0, self.rate_limit_backoff_s * 2 ** min(i, 6))
                if limited_wait + cool > self.max_rate_limit_wait_s:
                    break
                self.gate.rate_limited(cool)
            else:         # other transient errors: bounded attempts
                errors += 1
                if errors > self.max_retries:
                    break
                time.sleep(min(60, 3 * 2 ** errors))
            i += 1
        res.attempts, res.prompt_sha256, res.schema_sha256 = attempts, psha, ssha
        if res.status not in ("ok", "schema_error"):
            raise ProviderUnavailable(f"{role}: {attempts[-1]['status']} {res.error}")
        if res.status == "ok" and k:
            self.cache.put(k, {"data": res.data, "usage": res.usage, "resolved_model": res.resolved_model})
        return res


class FixtureProvider(Provider):
    """Offline test double: `responder(role, case_id, messages) -> dict` (no network, no credentials)."""
    name = "fixture"
    model = "fixture"

    def __init__(self, responder: Callable[[str, Optional[str], list[Message]], dict], sink: Optional[UsageSink] = None):
        self.responder, self.sink, self.calls = responder, sink, []

    def capabilities(self) -> Capabilities:
        return Capabilities(True, True, "application", False)

    def complete(self, system, messages, schema, *, role, case_id) -> LLMResult:
        self.calls.append((role, case_id, messages))
        psha, ssha = payload_hashes(system, messages, schema)
        aid = f"att-{uuid.uuid4().hex[:16]}"
        if self.sink:
            self.sink.record_attempt(case_id=case_id, role=role, provider=self.name, model=self.model, status="ok", cache_hit=False,
                                     usage={}, attempt_id=aid, latency_ms=0, retry_index=0, prompt_sha256=psha, schema_sha256=ssha,
                                     resolved_model="fixture", cache_origin=None)
        return LLMResult(self.responder(role, case_id, messages), "ok", {}, False, prompt_sha256=psha, schema_sha256=ssha,
                         resolved_model="fixture", attempts=[{"attempt_id": aid, "status": "ok"}])
