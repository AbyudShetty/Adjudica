"""CopilotCLIProvider event handling, offline (subprocess faked)."""
import json
import types
from pathlib import Path

import pytest

import campaign_agent.llm as llm
from campaign_agent.llm import CopilotCLIProvider, Message, ProviderUnavailable, RateGate

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"], "additionalProperties": False}


def events(*evs):
    return "\n".join(json.dumps(e) for e in evs) + "\n"


def assistant(content, *, model="mai-code-2-flash", tool_requests=None):
    return {"type": "assistant.message", "data": {"model": model, "content": content, "toolRequests": tool_requests or []}}


def usage_doc():
    return {"modelMetrics": {"mai-code-2-flash": {"usage": {"inputTokens": 100, "outputTokens": 7, "cacheReadTokens": 40,
                                                            "cacheWriteTokens": 3, "reasoningTokens": 2}}}}


def provider(monkeypatch, outputs, *, returncode=0, **kw):
    seq = list(outputs)

    def fake_run(cmd, **kwargs):
        if "--usage-output-file" in cmd:
            p = Path(cmd[cmd.index("--usage-output-file") + 1])
            p.write_text(json.dumps(usage_doc()), encoding="utf-8")
        return types.SimpleNamespace(stdout=seq.pop(0), stderr="", returncode=returncode)

    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    return CopilotCLIProvider(gate=RateGate(0), exe="copilot-fake", rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.1, **kw)


def test_ok_json_and_usage_mapping(monkeypatch):
    p = provider(monkeypatch, [events(assistant('{"n": 3}'))])
    r = p.complete("sys", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert r.status == "ok" and r.data == {"n": 3} and r.resolved_model == "mai-code-2-flash"
    assert r.usage["cache_read_input_tokens"] == 40 and r.usage["reasoning_tokens"] == 2 and r.usage["cost_usd"] is None


def test_tool_use_is_violation(monkeypatch):
    tr = [{"name": "powershell"}]
    p = provider(monkeypatch, [events(assistant("", tool_requests=tr))] * 2, max_retries=0)
    with pytest.raises(ProviderUnavailable) as e:
        p.complete("sys", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert "tool_use_violation" in str(e.value)


def test_schema_error_reasked(monkeypatch):
    p = provider(monkeypatch, [events(assistant('{"n": "x"}')), events(assistant('{"n": 5}'))], max_retries=2)
    assert p.complete("sys", [Message("x")], SCHEMA, role="smoke", case_id=None).data == {"n": 5}
