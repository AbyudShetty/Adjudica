"""CodexCLIProvider event handling, offline (the subprocess is faked; see test_media.py for the opt-in live smoke)."""
import json
import types

import pytest

import campaign_agent.llm as llm
from campaign_agent.llm import CodexCLIProvider, Message, ProviderUnavailable, RateGate

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"], "additionalProperties": False}


def events(*evs):
    return "\n".join(json.dumps(e) for e in evs) + "\n"


def msg(text):
    return {"type": "item.completed", "item": {"id": "i", "type": "agent_message", "text": text, "phase": "final_answer"}}


DONE = {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 40, "cache_write_input_tokens": 0,
                                           "output_tokens": 7, "reasoning_output_tokens": 3}}


def provider(monkeypatch, outputs, **kw):
    seq = list(outputs)
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=seq.pop(0), stderr="", returncode=0))
    return CodexCLIProvider(gate=RateGate(0), exe="codex-fake", rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.1, **kw)


def test_ok_with_fenced_json_and_usage_mapping(monkeypatch):
    p = provider(monkeypatch, [events(msg('```json\n{"n": 3}\n```'), DONE)])
    r = p.complete("sys", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert r.status == "ok" and r.data == {"n": 3} and r.resolved_model == "gpt-6.2-sol"
    assert r.usage["cache_read_input_tokens"] == 40 and r.usage["reasoning_tokens"] == 3 and r.usage["cost_usd"] is None


def test_tool_use_is_a_violation_and_never_accepted(monkeypatch):
    cmd = {"type": "item.completed", "item": {"id": "c", "type": "command_execution", "command": "Get-Content secret"}}
    p = provider(monkeypatch, [events(cmd, msg('{"n": 1}'), DONE)] * 3, max_retries=1)
    with pytest.raises(ProviderUnavailable) as e:
        p.complete("sys", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert "tool_use_violation" in str(e.value)


def test_harmless_mcp_listing_tolerated_other_mcp_rejected(monkeypatch):
    ok = {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "codex", "tool": "list_mcp_resources"}}
    bad = {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "codex_apps", "tool": "read_document"}}
    p = provider(monkeypatch, [events(ok, msg('{"n": 2}'), DONE)])
    assert p.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None).data == {"n": 2}
    p2 = provider(monkeypatch, [events(bad, msg('{"n": 2}'), DONE)] * 2, max_retries=0)
    with pytest.raises(ProviderUnavailable):
        p2.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None)


def test_schema_violation_is_reasked_then_returned_as_schema_error(monkeypatch):
    p = provider(monkeypatch, [events(msg('{"n": "x"}'), DONE), events(msg('{"n": 5}'), DONE)], max_retries=2)
    assert p.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None).data == {"n": 5}
    p2 = provider(monkeypatch, [events(msg('not json'), DONE)] * 3, max_retries=1)
    r = p2.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert r.status == "schema_error" and len(r.attempts) == 2          # fails closed in the caller; not a provider outage


def test_usage_limit_is_rate_limited_not_retried_blindly(monkeypatch):
    fail = {"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again in 3 hours."}}
    p = provider(monkeypatch, [events(fail)] * 20)
    with pytest.raises(ProviderUnavailable) as e:
        p.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert "rate_limited" in str(e.value)


def test_unsupported_model_is_a_plain_error(monkeypatch):
    fail = {"type": "turn.failed", "error": {"message": "The 'gpt-5.5' model is not supported when using Codex with a ChatGPT account."}}
    p = provider(monkeypatch, [events(fail)] * 4, max_retries=1)
    with pytest.raises(ProviderUnavailable) as e:
        p.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None)
    assert "rate_limited" not in str(e.value)


def test_a_failed_turn_after_a_valid_message_is_never_an_ok_result(monkeypatch):
    """Review D07: schema-valid final JSON followed by turn.failed (connection dropped) was returned as ok."""
    failed = {"type": "turn.failed", "error": {"message": "connection dropped"}}
    p = provider(monkeypatch, [events(msg('{"n": 9}'), failed)] * 3, max_retries=1)
    with pytest.raises(ProviderUnavailable):
        p.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None)
    seq = [types.SimpleNamespace(stdout=events(msg('{"n": 9}')), stderr="boom", returncode=1)] * 3   # exit 1, no turn.completed
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: seq[0])
    q = CodexCLIProvider(gate=RateGate(0), exe="codex-fake", rate_limit_backoff_s=0.01, max_rate_limit_wait_s=0.1, max_retries=1)
    with pytest.raises(ProviderUnavailable):
        q.complete("s", [Message("x")], SCHEMA, role="smoke", case_id=None)
