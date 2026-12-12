"""Provider-independent inference interface.

Capabilities: schema-constrained JSON, application-controlled tools (the model returns tool requests; the
application dispatches them from a restricted registry), optional images, normalized usage.
Adapters: ClaudeCLIProvider (live; `claude -p`, all built-in tools disabled, user/project settings, MCP and
slash commands isolated) and FixtureProvider (offline tests). Credentials stay external to the repo.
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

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
    status: str                    # ok | error | schema_error | timeout
    usage: dict
    cache_hit: bool
    raw: Optional[str] = None
    error: Optional[str] = None


@dataclass
class Capabilities:
    structured_output: bool
    images: bool
    tool_calls: str                # "application"
    usage_reporting: bool


class Provider:
    name = "abstract"
    model = ""

    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    def complete(self, system: str, messages: list[Message], schema: dict, *, role: str, case_id: Optional[str]) -> LLMResult:
        raise NotImplementedError


class UsageSink:
    """Thread-safe writer for usage.jsonl (UsageRecord lines)."""

    def __init__(self, path: Optional[Path], run_id: str):
        self.path, self.run_id, self._lock, self._n = path, run_id, threading.Lock(), {}

    def record(self, *, case_id, role, provider, model, res: LLMResult, retries: int, latency_ms: int) -> str:
        with self._lock:
            k = (case_id, role)
            self._n[k] = self._n.get(k, 0) + 1
            call_id = f"{case_id}:{role}:{self._n[k]}"
            u = res.usage or {}
            rec = UsageRecord(run_id=self.run_id, case_id=case_id, role=role, provider=provider, model=model, call_id=call_id,
                              status=res.status, cache_hit=res.cache_hit, input_tokens=u.get("input_tokens"),
                              output_tokens=u.get("output_tokens"), cache_creation_input_tokens=u.get("cache_creation_input_tokens"),
                              cache_read_input_tokens=u.get("cache_read_input_tokens"), cost_usd_reported=u.get("cost_usd"),
                              latency_ms=latency_ms, retries=retries)
            if self.path:
                with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                    f.write(rec.model_dump_json(by_alias=True) + "\n")
            return call_id


class ResponseCache:
    """Development-only response cache (never shipped; see ADR D9)."""

    def __init__(self, root: Optional[Path]):
        self.root = root
        if root:
            root.mkdir(parents=True, exist_ok=True)

    def key(self, provider: str, model: str, system: str, messages: list[Message], schema: dict) -> str:
        msgs = [{"text": m.text, "images": [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in m.images]} for m in messages]
        return sha256_json({"p": provider, "m": model, "s": system, "msgs": msgs, "schema": schema})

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


class ClaudeCLIProvider(Provider):
    name = "anthropic-claude-cli"

    def __init__(self, model: str = "claude-sonnet-5-5", *, timeout_s: int = 300, max_retries: int = 4,
                 cache: Optional[ResponseCache] = None, sink: Optional[UsageSink] = None, exe: Optional[str] = None):
        self.model, self.timeout_s, self.max_retries, self.cache, self.sink = model, timeout_s, max_retries, cache, sink
        self.exe = exe or resolve_claude_exe()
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
        usage = {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                 "cache_creation_input_tokens": u.get("cache_creation_input_tokens"),
                 "cache_read_input_tokens": u.get("cache_read_input_tokens"), "cost_usd": result.get("total_cost_usd"),
                 "model_usage": list((result.get("modelUsage") or {}).keys())}
        data = result.get("structured_output")
        if result.get("is_error") or not isinstance(data, dict):
            return LLMResult(None, "schema_error" if not result.get("is_error") else "error", usage, False,
                             raw=str(result.get("result"))[:2000], error=str(result.get("api_error_status") or result.get("subtype")))
        return LLMResult(data, "ok", usage, False, raw=None)

    def complete(self, system, messages, schema, *, role, case_id) -> LLMResult:
        k = self.cache.key(self.name, self.model, system, messages, schema) if self.cache else None
        if k and (hit := self.cache.get(k)):
            res = LLMResult(hit["data"], "ok", hit["usage"], True)
            if self.sink:
                self.sink.record(case_id=case_id, role=role, provider=self.name, model=self.model, res=res, retries=0, latency_ms=0)
            return res
        t0, res, attempt = time.time(), None, 0
        for attempt in range(self.max_retries + 1):
            res = self._invoke(system, messages, schema)
            if res.status in ("ok", "schema_error"):
                break
            if attempt < self.max_retries:   # longer backoff for rate limits
                time.sleep(min(120, (20 if "429" in str(res.error) else 3) * 2 ** attempt))
        lat = int((time.time() - t0) * 1000)
        if self.sink:
            self.sink.record(case_id=case_id, role=role, provider=self.name, model=self.model, res=res, retries=attempt, latency_ms=lat)
        if res.status in ("error", "timeout"):
            raise ProviderUnavailable(f"{role}: {res.status} {res.error}")
        if res.status == "ok" and k:
            self.cache.put(k, {"data": res.data, "usage": res.usage})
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
        res = LLMResult(self.responder(role, case_id, messages), "ok", {}, False)
        if self.sink:
            self.sink.record(case_id=case_id, role=role, provider=self.name, model=self.model, res=res, retries=0, latency_ms=0)
        return res
