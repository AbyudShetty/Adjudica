from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
from pathlib import Path
import sys
import time

import httpx
from openai import OpenAI
import pytest

from evaluation.common import verdict
from evaluation.judge import DOMAINS, MONEY_POLICY, Judge, parse_retry_after
from evaluation.judge_state import JudgeState
from evaluation.providers import (
    ClaudeProvider, InferenceError, OpenAIProvider, ProcessResult, Reply, claude_reply, invoke,
)

SCHEMA = {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"]}


class FixtureProvider:
    name = "test-provider"
    identity = [name, "test"]

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def infer(self, request, images, timeout):
        self.calls.append((request, images, timeout))
        result = self.outcomes.pop(0)
        if isinstance(result, InferenceError):
            raise result
        return result


def judge(provider, tmp_path, *, refresh=False, model="fixture-model", attempts=3):
    return Judge(None, model, "run-test", provider=provider, attempts=attempts, backoff=0,
                 state=JudgeState(tmp_path, resume=not refresh))


def test_retries_only_transient_and_persists_unique_attempts(tmp_path):
    provider = FixtureProvider(
        InferenceError("rate_limit", retryable=True, diagnostics={"http_status": 429}),
        Reply({"ready": True}, {"input_tokens": 18, "output_tokens": 2}),
    )
    runtime = judge(provider, tmp_path)
    assert runtime.call("case_01", "inventory", "Prompt", SCHEMA, {}, []) == {"ready": True}
    first, second = runtime.state.attempts()
    assert [x["outcome"] for x in (first, second)] == ["rate_limit", "ok"]
    assert len({x["usage"]["call_id"] for x in (first, second)}) == 2
    assert first["usage"]["input_tokens"] is None
    assert second["usage"]["input_tokens"] == 18
    assert second["usage"]["retries"] == 1
    assert first["diagnostics"]["http_status"] == 429


def test_non_transient_schema_error_preserves_usage(tmp_path):
    provider = FixtureProvider(Reply({"ready": "oops"}, {"input_tokens": 20, "output_tokens": 4}))
    runtime = judge(provider, tmp_path)
    with pytest.raises(ValueError, match="schema_error after 1 attempt"):
        runtime.call("case_01", "inventory", "Prompt", SCHEMA, {}, [])
    receipt, = runtime.state.attempts()
    assert receipt["usage"]["output_tokens"] == 4
    assert receipt["diagnostics"]["schema_keyword"] == "type"
    assert not (tmp_path / "results").exists()


def test_auth_failure_marks_remaining_work_unassessed_without_more_calls(tmp_path):
    provider = FixtureProvider(InferenceError("authentication"))
    runtime = judge(provider, tmp_path)
    with pytest.raises(ValueError, match="authentication after 1 attempt"):
        runtime.call("case_01", "inventory", "Prompt", SCHEMA, {}, [])
    with pytest.raises(ValueError, match="provider unavailable.*authentication"):
        runtime.call("case_02", "inventory", "Prompt", SCHEMA, {}, [])
    assert len(runtime.usage) == 1


def test_resume_partial_case_and_invalidate_changed_payload(tmp_path):
    first = judge(FixtureProvider(Reply({"ready": True}), InferenceError("authentication")), tmp_path)
    first.call("case_01", "inventory", "Blind", SCHEMA, {"raw": "data"}, [])
    with pytest.raises(ValueError, match="authentication after 1 attempt"):
        first.call("case_01", "assess", "Judge", SCHEMA, {"row": 1}, [])
    provider = FixtureProvider(Reply({"ready": False}), Reply({"ready": True}))
    resumed = judge(provider, tmp_path)
    assert resumed.call("case_01", "inventory", "Blind", SCHEMA, {"raw": "data"}, [])["ready"] is True
    assert resumed.call("case_01", "assess", "Judge", SCHEMA, {"row": 1}, [])["ready"] is False
    assert resumed.call("case_01", "assess", "Judge", SCHEMA, {"row": 2}, [])["ready"] is True
    assert len(provider.calls) == 2
    assert len(resumed.usage) == 4
    assert len({r["call_id"] for r in resumed.usage}) == 4
    assert sum(activity["resumed"] for activity in resumed.state.activities) == 1
    assert all(not row["cache_hit"] for row in resumed.usage)


def test_interruption_receipt_and_explicit_refresh(tmp_path):
    broken = FixtureProvider()
    runtime = judge(broken, tmp_path)
    with pytest.raises(IndexError):
        runtime.call("case_01", "assess", "Judge", SCHEMA, {}, [])
    interrupted, = runtime.state.attempts()
    assert interrupted["finished_at"] is None
    assert interrupted["outcome"] == "interrupted_or_running"
    assert interrupted["usage"].get("latency_ms") is None
    finish = judge(FixtureProvider(Reply({"ready": True})), tmp_path)
    finish.call("case_01", "assess", "Judge", SCHEMA, {}, [])
    refresh = judge(FixtureProvider(Reply({"ready": False})), tmp_path, refresh=True)
    assert refresh.call("case_01", "assess", "Judge", SCHEMA, {}, []) == {"ready": False}
    assert len(refresh.state.attempts()) == 3


def test_claude_cli_inherits_routing_only_when_settings_are_isolated(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({
        "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9999/example", "PRIVATE_SETTING": "test private value"},
        "hooks": {"PreToolUse": [{"test": "ignore"}]},
    }), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.delenv("PRIVATE_SETTING", raising=False)

    def fake_invoke(argv, payload, directory, timeout, env):
        assert argv[argv.index("--setting-sources") + 1] == "project"
        assert json.loads(argv[argv.index("--settings") + 1])["disableAllHooks"] is True
        assert "--tools=" in argv and "--strict-mcp-config" in argv
        assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9999/example"
        assert "PRIVATE_SETTING" not in env and "127.0.0.1" not in payload
        result = {"type": "result", "subtype": "success", "structured_output": {"ready": True}}
        return ProcessResult(json.dumps(result), "", 0, False)

    monkeypatch.setattr("evaluation.providers.invoke", fake_invoke)
    reply = ClaudeProvider(["cli"]).infer(
        {"instruction": "", "body": {}, "model": "fixture", "schema": SCHEMA}, [], 10
    )
    assert reply.result == {"ready": True}
    assert reply.diagnostics["route_source"] == "user_settings_endpoint_only"
    assert "127.0.0.1" not in json.dumps(reply.diagnostics)


def test_claude_keeps_terminal_success_and_usage_after_shutdown_timeout():
    stdout = "\n".join(json.dumps(x) for x in (
        {"type": "system", "subtype": "init"},
        {"type": "result", "subtype": "success", "structured_output": {"ready": True},
         "usage": {"input_tokens": 7}, "duration_api_ms": 1000},
    ))
    result = claude_reply(ProcessResult(stdout, "", 1, True))
    assert result.result["ready"]
    assert result.diagnostics["timed_out"] and result.diagnostics["terminal_observed"]
    assert result.usage["input_tokens"] == 7


def test_claude_classifies_provider_error_preceding_timeout_without_raw_body():
    stdout = json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True,
                         "errors": ["429 Too many requests example-private-payload"]})
    with pytest.raises(InferenceError) as caught:
        claude_reply(ProcessResult(stdout, "", 1, True))
    assert caught.value.category == "rate_limit"
    assert caught.value.retryable
    assert "example-private-payload" not in json.dumps(caught.value.diagnostics)


def test_process_timeout_with_file_backed_io_retains_partial_data(tmp_path):
    start = time.monotonic()
    proc = invoke([sys.executable, "-c", "import time; print('first event', flush=True); time.sleep(30)"],
                  "unused", tmp_path, 1)
    assert proc.timed_out and "first event" in proc.stdout
    assert time.monotonic() - start < 10


def test_openai_responses_transport_credentials_and_cached_usage(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    request = {"instruction": "Test", "model": "example", "schema": SCHEMA, "body": {"case": "test"}}
    with pytest.raises(InferenceError, match="authentication"):
        OpenAIProvider().infer(request, [], 10)

    def mock(request):
        body = json.loads(request.content)
        assert body["store"] is False
        assert body["text"]["format"]["schema"] == SCHEMA
        assert body["model"] == "example"
        return httpx.Response(200, json={
            "id": "resp_fixture", "object": "response", "created_at": 1, "status": "completed",
            "model": "example-version", "output": [
                {"id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
                 "content": [{"type": "output_text", "text": '{"ready":true}', "annotations": []}]}
            ],
            "usage": {"input_tokens": 20, "input_tokens_details": {"cached_tokens": 6},
                      "output_tokens": 5, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 25},
        })

    def factory(**kwargs):
        return OpenAI(api_key="test-only", http_client=httpx.Client(transport=httpx.MockTransport(mock)), **kwargs)

    result = OpenAIProvider(client_factory=factory).infer(request, [], 10)
    assert result.result == {"ready": True}
    assert result.usage["input_tokens"] == 14 and result.usage["cache_read_input_tokens"] == 6
    assert result.diagnostics["resolved_models"] == ["example-version"]


def test_structured_not_assessed_is_still_a_failed_verdict(example, tmp_path):
    provider = FixtureProvider(
        Reply({"obligations": [{"requirement": "check cap", "refs": ["ad-limit_01"]}], "uncertainties": []}),
        Reply({"checks": [{"domain": key, "status": "not_assessed" if key == "creative_and_footage" else "pass",
                            "reason": "fixture reason", "refs": ["case_01"]} for key in DOMAINS]}),
    )
    runtime = judge(provider, tmp_path)
    results = runtime.assess(example, {}, {"case_id": "case_01"}, [], [])
    assert verdict(results) == "FAIL"
    assert len(runtime.state.audits()) == 2
    assert provider.calls[0][0]["body"]["monetary_policy"] == MONEY_POLICY
    assert provider.calls[1][0]["body"]["evidence"]["monetary_policy"] == MONEY_POLICY


def test_retry_after_supports_http_date():
    assert parse_retry_after("2.5") == 2.5
    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True)
    assert 7 < parse_retry_after(future) <= 10
