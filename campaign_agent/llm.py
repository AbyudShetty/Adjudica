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
from urllib.parse import urlsplit

import jsonschema

from campaign_agent.contracts import UsageRecord, sha256_json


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
    single_pass_interpret = False
    single_pass_synthesis = False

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
                          resolved_model=resolved_model, cache_origin=cache_origin,
                          reasoning_tokens=u.get("reasoning_tokens"))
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
    return ("429" in e or ("rate" in e and "limit" in e) or "overloaded" in e or "529" in e or "usage limit" in e
            or "quota" in e or "too many requests" in e or "try again in" in e or "capacity" in e)


class CLIProvider(Provider):
    """Shared machinery for subprocess providers: response cache (dev only), shared rate gate, per-attempt ledger,
    bounded retries, and total-wait-bounded rate-limit backoff. Subclasses implement `_invoke`."""
    name = "abstract-cli"
    retry_schema_errors = False     # True when the schema is not enforced by the provider (prompt-embedded JSON)

    def __init__(self, model: str, *, timeout_s: int = 300, max_retries: int = 4, cache: Optional[ResponseCache] = None,
                 sink: Optional[UsageSink] = None, exe: Optional[str] = None, gate: Optional[RateGate] = None,
                 rate_limit_backoff_s: float = 60.0, max_rate_limit_wait_s: float = 3600.0):
        self.model, self.timeout_s, self.max_retries, self.cache, self.sink = model, timeout_s, max_retries, cache, sink
        self.exe = exe or self.default_exe()
        self.gate = gate or RateGate()
        self.rate_limit_backoff_s = rate_limit_backoff_s
        self.max_rate_limit_wait_s = max_rate_limit_wait_s   # quota windows observed to clear in minutes to tens of minutes
        self._workdir = Path(tempfile.mkdtemp(prefix="cli_rt_"))   # empty neutral cwd: no project files / instructions

    def default_exe(self) -> str:
        return self.name

    def _invoke(self, system: str, messages: list[Message], schema: dict) -> LLMResult:
        raise NotImplementedError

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
            attempts.append({"attempt_id": aid, "status": res.status, "rate_limited": limited, "error": res.error,   # same status as the usage ledger
                             "latency_ms": lat, "gate_wait_s": round(waited, 1)})
            if self.sink:
                self.sink.record_attempt(case_id=case_id, role=role, provider=self.name, model=self.model, status=res.status,
                                         cache_hit=False, usage=res.usage, attempt_id=aid, latency_ms=lat, retry_index=i,
                                         prompt_sha256=psha, schema_sha256=ssha, resolved_model=res.resolved_model, cache_origin=None)
            if res.status == "ok" or (res.status == "schema_error" and not self.retry_schema_errors):
                break
            if res.status == "schema_error":
                errors += 1
                if errors > self.max_retries:
                    break
                i += 1
                continue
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
        if res.status in ("error", "timeout"):   # a schema_error is returned (caller fails closed); only transport failures raise
            raise ProviderUnavailable(f"{role}: {'rate_limited' if attempts[-1].get('rate_limited') else attempts[-1]['status']} {res.error}")
        if res.status == "ok" and k:
            self.cache.put(k, {"data": res.data, "usage": res.usage, "resolved_model": res.resolved_model})
        return res



class ClaudeCLIProvider(CLIProvider):
    name = "anthropic-claude-cli"

    def __init__(self, model: str = "claude-sonnet-5-5", **kw):
        super().__init__(model, **kw)
        self.child_env = os.environ.copy()
        if not self.child_env.get("ANTHROPIC_BASE_URL"):
            config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
            try:
                route = json.loads((config / "settings.json").read_text(encoding="utf-8-sig"))["env"]["ANTHROPIC_BASE_URL"]
                parsed = urlsplit(route)
                if parsed.scheme in {"http", "https"} and parsed.hostname and not (
                    parsed.username or parsed.password or parsed.query or parsed.fragment
                ):
                    self.child_env["ANTHROPIC_BASE_URL"] = route
            except (OSError, KeyError, ValueError, TypeError, AttributeError):
                pass

    def default_exe(self) -> str:
        return resolve_claude_exe()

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
               "--model", self.model, "--system-prompt-file", str(sysfile), "--setting-sources", "project",
               "--settings", '{"disableAllHooks":true}', "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections"]
        try:
            p = subprocess.run(cmd, input=self._payload(messages), capture_output=True, text=True, encoding="utf-8",
                               timeout=self.timeout_s, cwd=self._workdir, env=self.child_env)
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


def resolve_codex_exe() -> str:
    """Native Codex binary (the npm shim is a .cmd). Override with CODEX_CLI_EXE."""
    if os.environ.get("CODEX_CLI_EXE"):
        return os.environ["CODEX_CLI_EXE"]
    found = shutil.which("codex") or "codex"
    root = Path(found).parent / "node_modules" / "@openai" / "codex" / "node_modules" / "@openai" / "codex-win32-x64" / "vendor"
    for cand in root.glob("*/bin/codex.exe") if root.exists() else []:
        return str(cand)
    return found


# Codex is an agent with a shell. Only these item types may appear in a production inference turn.
CODEX_ALLOWED_ITEMS = {"agent_message", "reasoning", "error"}
CODEX_ALLOWED_MCP = {"list_mcp_resources", "list_mcp_resource_templates"}   # harmless metadata listings it issues unprompted


class CodexCLIProvider(CLIProvider):
    """`codex exec` backend (ChatGPT-account login, model gpt-6.2-sol). The provider-enforced output schema is strict-mode
    only (every property required, no free-form objects), which our IR cannot satisfy, so the JSON Schema is embedded in
    the prompt and the reply is validated with jsonschema here (schema_error + bounded re-ask on violation).
    Tool use is disabled (shell off, empty cwd) and any tool-like event fails the attempt: media/evidence reach the model
    only through application-controlled tool results and attached images."""
    name = "openai-codex-cli"
    retry_schema_errors = True

    def __init__(self, model: str = "gpt-6.2-sol", *, reasoning_effort: str = "medium", **kw):
        super().__init__(model, **kw)
        self.reasoning_effort = reasoning_effort

    def default_exe(self) -> str:
        return resolve_codex_exe()

    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=False, images=True, tool_calls="application", usage_reporting=True)

    def _prompt(self, system: str, messages: list[Message], schema: dict) -> tuple[str, list[Path]]:
        images = [p for m in messages for p in m.images]
        body = "\n\n".join(m.text for m in messages)
        note = (f"\n\n[Attached images, in order: {', '.join(Path(p).name for p in images)}]" if images else "")
        text = ("<SYSTEM_INSTRUCTIONS>\n" + system + "\n</SYSTEM_INSTRUCTIONS>\n\n"
                "You are a pure JSON function. Do not use any tool, shell, file, browser or search; do not read local files; "
                "everything you need is in this message. Reply with exactly ONE JSON object and nothing else (no prose, no code fence) "
                "that is valid against this JSON Schema:\n" + json.dumps(schema, separators=(",", ":")) +
                "\n\n<INPUT>\n" + body + note + "\n</INPUT>\n")
        return text, images

    def _invoke(self, system: str, messages: list[Message], schema: dict) -> LLMResult:
        text, images = self._prompt(system, messages, schema)
        cmd = [self.exe, "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules", "-s", "read-only",
               "--json", "-C", str(self._workdir), "-m", self.model,
               "-c", f'model_reasoning_effort="{self.reasoning_effort}"', "-c", "features.shell_tool=false",
               "-c", "features.unified_exec=false", "-c", "features.apps=false", "-c", "features.image_generation=false",
               "-c", 'web_search="disabled"', "-c", 'approval_policy="never"']
        for p in images:
            cmd += ["-i", str(p)]
        cmd.append("-")
        try:
            p = subprocess.run(cmd, input=text, capture_output=True, text=True, encoding="utf-8", timeout=self.timeout_s, cwd=self._workdir)
        except subprocess.TimeoutExpired:
            return LLMResult(None, "timeout", {}, False, error="timeout")
        final, usage, err, violations, mcp_listings, failed, completed = None, {}, None, [], 0, False, False
        for line in p.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            t, it = ev.get("type"), ev.get("item") or {}
            if t == "turn.failed":
                failed = True
                err = str((ev.get("error") or {}).get("message"))[:500]
            elif t == "error" and err is None:
                err = str(ev.get("message"))[:500]
            elif t == "turn.completed":
                completed = True
                u = ev.get("usage") or {}
                usage = {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                         "cache_read_input_tokens": u.get("cached_input_tokens"),
                         "cache_creation_input_tokens": u.get("cache_write_input_tokens"), "cost_usd": None,
                         "reasoning_tokens": u.get("reasoning_output_tokens")}
            elif t == "item.completed":
                it_type = it.get("type")
                if it_type == "mcp_tool_call":
                    if it.get("tool") in CODEX_ALLOWED_MCP:
                        mcp_listings += 1
                    else:
                        violations.append(f"mcp_tool_call:{it.get('server')}.{it.get('tool')}")
                elif it_type not in CODEX_ALLOWED_ITEMS:
                    violations.append(str(it_type))
                elif it_type == "agent_message" and it.get("phase", "final_answer") == "final_answer":
                    final = it.get("text")
        resolved = self.model
        if violations:   # never accept a turn in which the agent used tools: it may have seen data outside the evidence boundary
            return LLMResult(None, "error", usage, False, raw=",".join(violations), error=f"tool_use_violation: {violations[:5]}",
                             resolved_model=resolved)
        if failed or not completed:   # only an explicitly completed turn is a result; a failed turn wins over any earlier message
            return LLMResult(None, "error", usage, False, raw=p.stdout[-1500:], error=err or (p.stderr or "codex turn did not complete")[-300:],
                             resolved_model=resolved)
        if err is not None and final is None:
            return LLMResult(None, "error", usage, False, raw=p.stdout[-1500:], error=err, resolved_model=resolved)
        if final is None:
            return LLMResult(None, "error", usage, False, raw=p.stdout[-1500:], error=(p.stderr or "no final message")[-300:], resolved_model=resolved)
        txt = final.strip()
        if txt.startswith("```"):
            txt = txt.strip("`")
            txt = txt[txt.index("{"):] if "{" in txt else txt
        try:
            data = json.loads(txt)
            jsonschema.validate(data, schema)
        except (ValueError, jsonschema.ValidationError) as e:
            return LLMResult(None, "schema_error", usage, False, raw=final[:2000], error=str(e)[:300], resolved_model=resolved)
        return LLMResult(data, "ok", usage, False, resolved_model=resolved)


def resolve_agy_exe() -> str:
    """Antigravity CLI binary. Override with AGY_CLI_EXE."""
    if os.environ.get("AGY_CLI_EXE"):
        return os.environ["AGY_CLI_EXE"]
    return shutil.which("agy") or "agy"


def resolve_copilot_exe() -> str:
    """GitHub Copilot CLI binary. Override with COPILOT_CLI_EXE."""
    if os.environ.get("COPILOT_CLI_EXE"):
        return os.environ["COPILOT_CLI_EXE"]
    return shutil.which("copilot") or "copilot"


class AntigravityCLIProvider(CLIProvider):
    """`agy -p` backend (model gemini-4-hydrogen-low). Runs in an isolated empty cwd with slash commands disabled
    and `--sandbox` enabled. Prompt-embedded JSON Schema is validated with jsonschema."""
    name = "antigravity-cli"
    retry_schema_errors = True

    def __init__(self, model: str = "gemini-4-hydrogen-low", **kw):
        super().__init__(model, **kw)

    def default_exe(self) -> str:
        return resolve_agy_exe()

    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=False, images=False, tool_calls="application", usage_reporting=True)

    def _prompt(self, system: str, messages: list[Message], schema: dict) -> str:
        body = "\n\n".join(m.text for m in messages)
        return ("<SYSTEM_INSTRUCTIONS>\n" + system + "\n</SYSTEM_INSTRUCTIONS>\n\n"
                "You are a pure JSON function. Do not use any tool, shell, file, browser or search; do not read local files; "
                "everything you need is in this message. Reply with exactly ONE JSON object and nothing else (no prose, no code fence) "
                "that is valid against this JSON Schema:\n" + json.dumps(schema, separators=(",", ":")) +
                "\n\n<INPUT>\n" + body + "\n</INPUT>\n")

    def _invoke(self, system: str, messages: list[Message], schema: dict) -> LLMResult:
        text = self._prompt(system, messages, schema)
        payload = json.dumps({"event": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}) + "\n"
        cmd = [self.exe, "-p=", "--input-format", "stream-json", "--output-format", "stream-json",
               "--model", self.model, "--disable-slash-commands", "--sandbox"]
        try:
            p = subprocess.run(cmd, input=payload, capture_output=True, text=True, encoding="utf-8",
                               timeout=self.timeout_s, cwd=self._workdir)
        except subprocess.TimeoutExpired:
            return LLMResult(None, "timeout", {}, False, error="timeout")
        env = None
        for line in p.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("event") == "result" and isinstance(ev.get("result"), dict):
                env = ev["result"]
        if env is None:
            return LLMResult(None, "error", {}, False, raw=p.stdout[-1500:],
                             error=(p.stderr or "no result event")[-300:], resolved_model=self.model)
        u = env.get("usage") or {}
        usage = {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                 "cache_read_input_tokens": u.get("cache_read_tokens"),
                 "cache_creation_input_tokens": None, "cost_usd": None,
                 "reasoning_tokens": u.get("thinking_tokens")}
        if env.get("status") != "SUCCESS":
            return LLMResult(None, "error", usage, False, raw=p.stdout[-1500:],
                             error=str(env.get("error") or env.get("status") or p.stderr)[:300],
                             resolved_model=self.model)
        final = env.get("response") or ""
        txt = final.strip()
        if txt.startswith("```"):
            txt = txt.strip("`")
            txt = txt[txt.index("{"):] if "{" in txt else txt
        try:
            data = json.loads(txt)
            jsonschema.validate(data, schema)
        except (ValueError, jsonschema.ValidationError) as e:
            return LLMResult(None, "schema_error", usage, False, raw=final[:2000], error=str(e)[:300],
                             resolved_model=self.model)
        return LLMResult(data, "ok", usage, False, resolved_model=self.model)


class CopilotCLIProvider(CLIProvider):
    """`copilot -p` backend with strict no-tools policy and prompt-embedded JSON Schema validation.

    The provider runs in non-interactive headless mode, disables repository custom instructions, and records
    usage from `--usage-output-file` for authentic token/accounting fields.
    """
    name = "github-copilot-cli"
    retry_schema_errors = True
    single_pass_interpret = True
    single_pass_synthesis = True

    def __init__(self, model: str = "auto", *, reasoning_effort: str = "medium", **kw):
        super().__init__(model, **kw)
        self.reasoning_effort = reasoning_effort

    def default_exe(self) -> str:
        return resolve_copilot_exe()

    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=False, images=True, tool_calls="application", usage_reporting=True)

    def _prompt(self, system: str, messages: list[Message], schema: dict) -> str:
        images = [p for m in messages for p in m.images]
        body = "\n\n".join(m.text for m in messages)
        note = (f"\n\n[Attached images, in order: {', '.join(Path(p).name for p in images)}]" if images else "")
        return ("<SYSTEM_INSTRUCTIONS>\n" + system + "\n</SYSTEM_INSTRUCTIONS>\n\n"
                "You are a pure JSON function. Do not use any tool, shell, file, browser or search; do not read local files; "
                "everything you need is in this message. Reply with exactly ONE JSON object and nothing else (no prose, no code fence) "
                "that is valid against this JSON Schema:\n" + json.dumps(schema, separators=(",", ":")) +
                "\n\n<INPUT>\n" + body + note + "\n</INPUT>\n")

    def _invoke(self, system: str, messages: list[Message], schema: dict) -> LLMResult:
        text = self._prompt(system, messages, schema)
        usage_path = self._workdir / f"usage_{uuid.uuid4().hex}.json"
        cmd = [self.exe, "-p", text, "--silent", "--output-format", "json", "--stream", "off",
               "--no-custom-instructions", "--no-ask-user", "--disable-builtin-mcps",
               "--reasoning-effort", self.reasoning_effort, "--usage-output-file", str(usage_path)]
        if self.model:
            cmd += ["--model", self.model]
        for p in [x for m in messages for x in m.images]:
            cmd += ["--attachment", str(p)]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=self.timeout_s, cwd=self._workdir)
        except subprocess.TimeoutExpired:
            return LLMResult(None, "timeout", {}, False, error="timeout")
        final, resolved, err, violations, failed = "", None, None, [], False
        for line in p.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "assistant.message":
                data = ev.get("data") or {}
                resolved = data.get("model") or resolved
                reqs = data.get("toolRequests") or []
                if reqs:
                    violations.extend(str(r.get("name")) for r in reqs)
                final += data.get("content") or ""
            elif ev.get("type") in {"error", "turn.failed", "session.error"} and err is None:
                failed = True
                data = ev.get("data") or {}
                err = str(data.get("message") or data.get("error") or ev.get("message") or ev.get("error"))[:500]
        usage = {}
        if usage_path.exists():
            try:
                doc = json.loads(usage_path.read_text(encoding="utf-8"))
                mm = doc.get("modelMetrics") or {}
                md = mm.get(resolved) or next(iter(mm.values()), {})
                u = md.get("usage") or {}
                usage = {"input_tokens": u.get("inputTokens"), "output_tokens": u.get("outputTokens"),
                         "cache_read_input_tokens": u.get("cacheReadTokens"),
                         "cache_creation_input_tokens": u.get("cacheWriteTokens"), "cost_usd": None,
                         "reasoning_tokens": u.get("reasoningTokens")}
            except (OSError, ValueError, TypeError):
                usage = {}
        if violations:
            return LLMResult(None, "error", usage, False, raw=",".join(violations),
                             error=f"tool_use_violation: {violations[:5]}", resolved_model=resolved or self.model)
        if p.returncode != 0 or failed or not final.strip():   # a message from a process that exited non-zero is not a result
            return LLMResult(None, "error", usage, False, raw=p.stdout[-1500:],
                             error=(err or p.stderr or "copilot command failed")[-500:], resolved_model=resolved or self.model)
        txt = final.strip()
        if txt.startswith("```"):
            txt = txt.strip("`")
            txt = txt[txt.index("{"):] if "{" in txt else txt
        try:
            data = json.loads(txt)
            jsonschema.validate(data, schema)
        except (ValueError, jsonschema.ValidationError) as e:
            return LLMResult(None, "schema_error", usage, False, raw=final[:2000], error=str(e)[:300],
                             resolved_model=resolved or self.model)
        return LLMResult(data, "ok", usage, False, resolved_model=resolved or self.model)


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
