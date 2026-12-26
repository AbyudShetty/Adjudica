"""Inference transports for the independent judge."""

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import base64
import os
import re
import shutil
import signal
import subprocess
from urllib.parse import urlsplit

from .common import canonical, strict_json


@dataclass
class Reply:
    result: object
    usage: dict = field(default_factory=dict)
    diagnostics: dict = field(default_factory=dict)


class InferenceError(Exception):
    def __init__(self, category, *, retryable=False, diagnostics=None, retry_after=None, usage=None):
        super().__init__(category)
        self.category = category
        self.retryable = retryable
        self.diagnostics = diagnostics or {}
        self.retry_after = retry_after
        self.usage = usage or {}


def classify(text, http_status=None):
    """Recognize provider errors without persisting raw output or account data."""
    text = text.casefold()
    if http_status in {401, 403} or re.search(r"\b(?:401|403)\b|authentication|not logged in|invalid api key", text):
        return "authentication"
    if "insufficient_quota" in text or "billing" in text and "error" in text:
        return "quota"
    if http_status == 429 or re.search(r"\b429\b|rate.limit|too many requests|usage limit", text):
        return "rate_limit"
    if http_status in {400, 404, 422} or re.search(r"unknown option|invalid model|invalid schema", text):
        return "configuration"
    if http_status in {408, 409, 500, 502, 503, 504, 529} or re.search(
        r"service unavailable|overloaded|bad gateway|internal server error|\b(?:502|503|504|529)\b", text
    ):
        return "service"
    if re.search(r"timeout|timed out", text):
        return "timeout"
    if re.search(r"connection refused|connection reset|econnrefused|enotfound|network|dns|socket", text):
        return "connection"
    return "invocation"


TRANSIENT = {"rate_limit", "service", "timeout", "connection"}


def process_tree_stop(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    proc.wait(timeout=5)


@dataclass
class ProcessResult:
    stdout: str
    stderr: str
    exit_code: int | None
    timed_out: bool

    @property
    def diagnostics(self):
        return {
            "exit_code": self.exit_code, "timed_out": self.timed_out,
            "stdout_bytes": len(self.stdout.encode("utf-8")), "stderr_bytes": len(self.stderr.encode("utf-8")),
        }


def invoke(argv, payload, directory, timeout, env=None):
    directory = Path(directory)
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    input_path = directory / "stdin"
    input_path.write_bytes(payload.encode("utf-8"))
    # File-backed stdin/stdout ensure a child retaining handles cannot keep communicate blocked.
    try:
        with input_path.open("rb") as stdin, (directory / "stdout").open("w+b") as stdout, (
            directory / "stderr"
        ).open("w+b") as stderr:
            proc = subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, cwd=directory, env=env, **flags)
            timed_out = False
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                process_tree_stop(proc)
            except BaseException:
                process_tree_stop(proc)
                raise
            stdout.seek(0)
            stderr.seek(0)
            return ProcessResult(stdout.read().decode("utf-8", errors="replace"),
                                 stderr.read().decode("utf-8", errors="replace"),
                                 proc.returncode, timed_out)
    except OSError as exc:
        raise InferenceError("process_start", diagnostics={"os_error": exc.errno, "provider_invocation": False}) from exc


def transport_error(process, text="", diagnostics=None):
    info = dict(process.diagnostics, **(diagnostics or {}))
    # Auth/rate-limit events that preceded a shutdown timeout remain the better diagnosis.
    category = classify(text or process.stderr)
    if process.timed_out and category == "invocation":
        category = "timeout"
    return InferenceError(category, retryable=category in TRANSIENT, diagnostics=info)


def image_data(image):
    return base64.b64encode(image.contents).decode("ascii")


class ExternalProvider:
    name = "external-judge-command"
    revision = "external/1"

    def __init__(self, argv):
        self.argv = argv

    @property
    def identity(self):
        return [self.name, self.revision, self.argv]

    def infer(self, request, images, timeout):
        packet = dict(request, attachments=[
            dict(image.description(), base64=image_data(image), media_type=image.media_type) for image in images
        ])
        with TemporaryDirectory(prefix="campaign-judge-") as directory:
            proc = invoke(self.argv, canonical(packet), directory, timeout)
        if proc.timed_out or proc.exit_code:
            raise transport_error(proc)
        try:
            response = strict_json(proc.stdout)
            if not isinstance(response, dict):
                raise ValueError("non-object envelope")
        except ValueError as exc:
            raise InferenceError("invalid_response", diagnostics=proc.diagnostics) from exc
        if isinstance(response.get("error"), dict):
            error = response["error"]
            category = classify(str(error.get("category", "")), error.get("status"))
            if error.get("category") in TRANSIENT | {"authentication", "quota", "configuration"}:
                category = error["category"]
            raise InferenceError(category, retryable=category in TRANSIENT, retry_after=error.get("retry_after"),
                                 usage=response.get("usage"), diagnostics=proc.diagnostics)
        return Reply(response.get("result"), response.get("usage"), proc.diagnostics)


def claude_command(executable=None):
    if executable:
        return [str(Path(executable).resolve())]
    entry = shutil.which("claude.exe") or shutil.which("claude")
    if entry:
        prefix = Path(entry).parent / "node_modules" / "@anthropic-ai" / "claude-code"
        real = prefix / "node_modules" / "@anthropic-ai" / "claude-code-win32-x64" / "claude.exe"
        for candidate in (real, prefix / "bin" / "claude.exe", Path(entry)):
            if candidate.is_file() and (os.name != "nt" or candidate.suffix.casefold() == ".exe"):
                return [str(candidate)]
    raise ValueError("Claude requires a native CLI binary. Set --claude-executable.")


class ClaudeProvider:
    name = "anthropic-claude-cli"
    revision = "claude/2"

    def __init__(self, argv, effort="low", settings_source="project"):
        self.argv = argv
        self.effort = effort
        self.settings_source = settings_source
        self.route, self.route_source = claude_route()

    @property
    def identity(self):
        stamp = None
        try:
            binary = Path(self.argv[0]).stat()
            stamp = [binary.st_size, binary.st_mtime_ns]
        except OSError:
            pass
        route_hash = sha256(self.route.encode()).hexdigest() if self.route else None
        return [self.name, self.revision, self.argv, stamp, self.effort, self.settings_source, route_hash]

    def infer(self, request, images, timeout):
        content = [{"type": "text", "text": request["instruction"] + "\n\n" + canonical(request["body"])}]
        for image in images:
            content.extend([
                {"type": "text", "text": canonical(image.description())},
                {"type": "image", "source": {"type": "base64", "media_type": image.media_type,
                                             "data": image_data(image)}},
            ])
        argv = [*self.argv, "-p", "--model", request["model"], "--tools=", "--no-session-persistence",
                "--setting-sources", self.settings_source, "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--settings", '{"disableAllHooks":true}',
                "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections",
                "--effort", self.effort, "--json-schema", canonical(request["schema"]),
                "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
        payload = canonical({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        env = os.environ.copy()
        if self.route:
            env["ANTHROPIC_BASE_URL"] = self.route
        with TemporaryDirectory(prefix="campaign-judge-") as directory:
            proc = invoke(argv, payload, directory, timeout, env=env)
        return claude_reply(proc, route_source=self.route_source)


def claude_route():
    explicit = os.environ.get("ANTHROPIC_BASE_URL")
    if explicit:
        return explicit, "process_environment"
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    try:
        settings = strict_json((directory / "settings.json").read_text(encoding="utf-8-sig"))
        url = (settings.get("env") or {}).get("ANTHROPIC_BASE_URL")
        if isinstance(url, str):
            parsed = urlsplit(url)
            if parsed.scheme in {"http", "https"} and parsed.hostname and not (
                parsed.username or parsed.password or parsed.query or parsed.fragment
            ):
                return url, "user_settings_endpoint_only"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None, "cli_default"


def claude_reply(proc, *, route_source=None):
    events, invalid = [], 0
    for line in proc.stdout.splitlines():
        try:
            event = strict_json(line)
            if isinstance(event, dict):
                events.append(event)
            else:
                invalid += 1
        except ValueError:
            invalid += 1
    final = next((event for event in reversed(events) if event.get("type") == "result"), {})
    info = {
        "events": len(events), "non_json_lines": invalid, "terminal_observed": bool(final),
        "event_types": sorted({e["type"] for e in events if isinstance(e.get("type"), str)}),
        "provider_duration_ms": final.get("duration_api_ms"),
        "resolved_models": sorted((final.get("modelUsage") or {}).keys()),
        "route_source": route_source,
        "rate_limit_event_count": sum(e.get("type") == "rate_limit_event" for e in events),
    }
    usage = dict(final.get("usage") or {}, cost_usd_reported=final.get("total_cost_usd"))
    if final.get("subtype") == "success" and not final.get("is_error") and final.get("structured_output") is not None:
        return Reply(final["structured_output"], usage, dict(proc.diagnostics, **info))
    if final.get("subtype") == "success" and not final.get("is_error"):
        raise InferenceError("schema_error", diagnostics=dict(proc.diagnostics, **info), usage=usage)
    if final or proc.timed_out or proc.exit_code:
        errors = [e for e in events if e.get("type") in {"result", "error"} or e.get("error")]
        evidence = (canonical(errors) if errors else "") + "\n" + proc.stderr
        error = transport_error(proc, evidence, info)
        error.usage = usage
        raise error
    raise InferenceError("missing_terminal_event", diagnostics=dict(proc.diagnostics, **info), usage=usage)


class OpenAIProvider:
    name = "openai-responses"
    revision = "openai/1"

    def __init__(self, client_factory=None):
        self.client_factory = client_factory

    @property
    def identity(self):
        # Explicit first-party API route. Never key a checkpoint on the secret.
        return [self.name, self.revision]

    def infer(self, request, images, timeout):
        from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

        if self.client_factory is None and not os.environ.get("OPENAI_API_KEY"):
            raise InferenceError("authentication", diagnostics={
                "credential_source": "OPENAI_API_KEY absent", "provider_invocation": False,
            })
        content = [{"type": "input_text", "text": canonical(request["body"])}]
        for image in images:
            content.extend([
                {"type": "input_text", "text": canonical(image.description())},
                {"type": "input_image", "image_url": f"data:{image.media_type};base64,{image_data(image)}",
                 "detail": "high"},
            ])
        try:
            factory = self.client_factory or OpenAI
            with factory(base_url="https://api.openai.com/v1", max_retries=0, timeout=timeout) as client:
                response = client.responses.create(
                    model=request["model"], instructions=request["instruction"], store=False,
                    input=[{"role": "user", "content": content}],
                    text={"format": {"type": "json_schema", "name": "campaign_evaluation", "strict": True,
                                     "schema": request["schema"]}},
                )
        except APITimeoutError as exc:
            raise InferenceError("timeout", retryable=True) from exc
        except APIConnectionError as exc:
            raise InferenceError("connection", retryable=True) from exc
        except APIStatusError as exc:
            code = getattr(exc, "code", None)
            category = classify(str(code or ""), exc.status_code)
            raise InferenceError(category, retryable=category in TRANSIENT,
                                 diagnostics={"http_status": exc.status_code, "request_id": exc.request_id},
                                 retry_after=exc.response.headers.get("retry-after")) from exc
        info = {"response_id": response.id, "response_status": response.status,
                "resolved_models": [response.model]}
        raw = response.usage
        usage = {}
        if raw:
            cached = raw.input_tokens_details.cached_tokens if raw.input_tokens_details else None
            usage = {"input_tokens": raw.input_tokens - (cached or 0), "output_tokens": raw.output_tokens,
                     "cache_creation_input_tokens": 0, "cache_read_input_tokens": cached}
        if response.status != "completed":
            raise InferenceError("incomplete_response", diagnostics=info, usage=usage)
        try:
            return Reply(strict_json(response.output_text), usage, info)
        except ValueError as exc:
            raise InferenceError("schema_error", diagnostics=info, usage=usage) from exc


def codex_command(executable=None):
    if executable:
        return [str(Path(executable).resolve())]
    entry = shutil.which("codex.exe") or shutil.which("codex")
    if entry:
        path = Path(entry)
        if os.name == "nt" and path.suffix.lower() != ".exe":
            root = path.parent / "node_modules" / "@openai" / "codex"
            path = next(iter(sorted(root.glob("node_modules/@openai/codex-*/vendor/*/bin/codex.exe"))), path)
        if os.name != "nt" or path.suffix.lower() == ".exe":
            return [str(path)]
    raise ValueError("Codex needs a native CLI binary. Set --codex-executable.")


class CodexProvider:
    name = "openai-codex-cli"
    revision = "codex/3"   # 2: judge runs with hooks and plugins disabled; older receipts are not reused

    def __init__(self, argv, effort="low"):
        self.argv, self.effort = argv, effort

    @property
    def identity(self):
        stat = Path(self.argv[0]).stat()
        return [self.name, self.revision, self.argv, stat.st_mtime_ns, self.effort]

    def infer(self, request, images, timeout):
        with TemporaryDirectory(prefix="campaign-codex-judge-") as directory:
            root = Path(directory)
            schema = root / "schema.json"
            schema.write_text(canonical(request["schema"]), encoding="utf-8")
            argv = [*self.argv, "-a", "never", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
                    "--sandbox", "read-only", "--disable", "hooks", "--disable", "plugins",   # user hooks inject unrelated notices into the judge
                    "--model", request["model"], "--output-schema", str(schema),
                    "-c", f'model_reasoning_effort="{self.effort}"', "-c", "web_search=\"disabled\"",
                    "-c", "mcp_servers={}"]
            for index, image in enumerate(images):
                path = root / f"image-{index}.jpg"
                path.write_bytes(image.contents)
                argv.extend(("--image", str(path)))
            prompt = ("Return one schema-conformant response using only the supplied packet and images. "
                      "Do not call tools or read files. Images are in the order of the attachment metadata.\n\n"
                      + request["instruction"] + "\n\n" + canonical({
                          "body": request["body"], "attachments": [image.description() for image in images],
                      }))
            return codex_reply(invoke([*argv, "-"], prompt, root, timeout))


def codex_reply(proc):
    events = []
    for line in proc.stdout.splitlines():
        try:
            event = strict_json(line)
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            continue
    completed = next((e for e in reversed(events) if e.get("type") == "turn.completed"), None)
    items = [e.get("item", {}) for e in events if e.get("type") in {"item.started", "item.completed"}]
    info = dict(proc.diagnostics, event_count=len(events), terminal_observed=bool(completed))
    if not completed:
        failure = " ".join(canonical(e) for e in events if e.get("type") in {"error", "turn.failed"})
        raise transport_error(proc, failure + "\n" + proc.stderr, info)
    raw = completed.get("usage", {})
    inp, cached = raw.get("input_tokens"), raw.get("cached_input_tokens")
    usage = {"input_tokens": inp - cached if inp is not None and cached is not None else inp,
             "cache_read_input_tokens": cached, "output_tokens": raw.get("output_tokens"),
             "cache_creation_input_tokens": 0 if inp is not None else None}
    if any(i.get("type") not in {"agent_message", "reasoning"} for i in items):
        raise InferenceError("unexpected_tool_activity", diagnostics=info, usage=usage)
    final = next((e.get("item", {}).get("text") for e in reversed(events) if e.get("type") == "item.completed"
                  and e.get("item", {}).get("type") == "agent_message"), None)
    try:
        return Reply(strict_json(final), usage, info)
    except (ValueError, TypeError) as exc:
        raise InferenceError("schema_error", diagnostics=info, usage=usage) from exc
