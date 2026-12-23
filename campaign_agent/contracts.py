"""Shared external contracts (see docs/contracts.md).

The independent evaluator must NOT import this module; it uses the exported JSON Schemas in
contracts/schemas/ (regenerate with `python -m campaign_agent.contracts`).
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

CONTRACT_VERSION = "contracts/1.1"
POLICY_VERSION = "policy-2026.12.2"
SPEC_VERSION = "decision-spec/1"

OUTPUT_HEADER = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]
STATUS = Literal["confirmed", "pending", "unavailable", "partial_window", "projected"]
OBJECTIVES = Literal["cost_per_outcome", "max_confirmed_outcomes", "net_value"]


# ---------- request ----------
class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    campaign_id: str
    question: str
    as_of: str
    decision_deadline: str
    budget_usd: str            # decimal text, parsed exactly downstream
    objective: OBJECTIVES
    success_event: str
    outcome_value_usd: Optional[str] = None
    incentive_cost_usd: Optional[str] = None
    secondary_metric: str
    secondary_operator: Literal["<=", ">="]
    secondary_limit_pct: str

    @classmethod
    def from_csv_row(cls, row: dict) -> "Request":
        return cls(**{k: (v if v != "" else None) for k, v in row.items()})


# ---------- provenance ----------
class SourceRef(BaseModel):
    """Points at the exact evidence behind a claim. `quote` must be a verbatim substring of `field`."""
    model_config = ConfigDict(extra="forbid")
    source_type: Literal["request", "brief", "record", "media", "calc"]
    source_id: str                      # case_01 | campaign_03 | outcome-report_02 | media-obs:<hash> | calc:<id>
    field: Optional[str] = None         # question | reason | measurement_definition | assignment_method | ...
    quote: Optional[str] = None


# ---------- output row (cell payloads) ----------
class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class ScopeRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str


class AllocationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ad_variant_id: str
    scope: ScopeRef
    allocation_usd: float | int


class PrimaryOut(_Open):
    name: str
    value: Optional[float | int]
    unit: str
    status: STATUS


class SecondaryOut(PrimaryOut):
    operator: Literal["<=", ">="]
    limit: float | int
    meets_limit: Optional[bool]


class DecisionMetricOut(_Open):
    ad_variant_id: str
    scope: ScopeRef
    primary: PrimaryOut
    secondary: SecondaryOut


class CreativeRecOut(_Open):
    ad_variant_id: Optional[str]
    element: str
    proposed_change: str


class ComparisonOut(_Open):
    status: Literal["analyzed", "proposed"]
    comparison_id: Optional[str]
    arms: list[str]
    varied: list[str]
    held_fixed: list[str]


class EvidenceRefOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    detail: str


class OutputRow(BaseModel):
    """Parsed form of one output.csv record."""
    model_config = ConfigDict(extra="forbid")
    case_id: str
    allocations: list[AllocationOut]
    unallocated_budget_usd: float | int
    decision_metrics: list[DecisionMetricOut]
    creative_recommendations: list[CreativeRecOut]
    comparisons: list[ComparisonOut]
    evidence_refs: list[EvidenceRefOut]
    rationale: str


# ---------- trace / usage / validation ----------
TRACE_EVENT_TYPES = Literal[
    "run_start", "case_start", "evidence_compiled", "evidence_excluded", "tool_request", "tool_result",
    "llm_call", "spec_proposed", "spec_validated", "metrics_computed", "optimization", "plan_verified",
    "synthesis", "repair", "validation", "case_end", "error", "run_end",
    # contracts/1.1 (additive)
    "evidence_obligations", "media_observation", "claims",
]


class TraceEvent(BaseModel):
    """One JSONL line in traces/<run_id>/<case_id>.jsonl."""
    model_config = ConfigDict(extra="forbid")
    schema_: Literal["trace-event/1"] = Field("trace-event/1", alias="schema")
    run_id: str
    case_id: Optional[str]
    seq: int
    ts: str
    type: TRACE_EVENT_TYPES
    policy_version: str = POLICY_VERSION
    payload: dict[str, Any] = {}


class UsageRecord(BaseModel):
    """One line in runs/<run_id>/usage.jsonl per model call (cache hits included, flagged)."""
    model_config = ConfigDict(extra="forbid")
    schema_: Literal["usage/1"] = Field("usage/1", alias="schema")
    run_id: str
    case_id: Optional[str]
    role: Literal["interpret", "media", "synthesize", "repair", "smoke", "judge"]
    provider: str
    model: str
    call_id: str
    status: Literal["ok", "error", "schema_error", "timeout"]
    cache_hit: bool
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_creation_input_tokens: Optional[int] = None
    cache_read_input_tokens: Optional[int] = None
    cost_usd_reported: Optional[float] = None   # provider-reported, may be list-price estimate
    latency_ms: Optional[int] = None
    retries: int = 0                            # 1.1: zero-based retry index of THIS attempt
    # contracts/1.1 (additive): one record per attempt; attempt_id also appears in the llm_call trace event
    attempt_id: Optional[str] = None
    prompt_sha256: Optional[str] = None         # sha256 of canonical {system, messages(text, image sha256)}
    schema_sha256: Optional[str] = None
    resolved_model: Optional[str] = None        # provider-reported model(s)
    cache_origin: Optional[Literal["dev_cache"]] = None
    reasoning_tokens: Optional[int] = None      # contracts/1.1 addendum: provider-reported reasoning tokens (Codex)


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_id: str
    severity: Literal["critical", "high", "medium", "info"]
    status: Literal["pass", "fail", "warn", "not_assessed"]
    message: str = ""
    refs: list[str] = []


class RunManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=(), populate_by_name=True)
    schema_: Literal["run-manifest/1"] = Field("run-manifest/1", alias="schema")
    run_id: str
    created_at: str
    contract_version: str = CONTRACT_VERSION
    policy_version: str = POLICY_VERSION
    spec_version: str = SPEC_VERSION
    input_fingerprints: dict[str, str]      # relative path -> sha256
    prompt_fingerprints: dict[str, str]
    model_config_: dict[str, Any] = Field(default_factory=dict, alias="model_config")
    requests_file: str
    case_ids: list[str]


# ---------- ids / fingerprints ----------
def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ-") + secrets.token_hex(4)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_json(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def export_schemas(out_dir: Path) -> list[Path]:
    from campaign_agent.spec import DecisionSpec  # local import: spec depends on contracts
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for model in (Request, OutputRow, TraceEvent, UsageRecord, ValidationResult, RunManifest, SourceRef, DecisionSpec):
        p = out_dir / f"{model.__name__}.schema.json"
        p.write_text(json.dumps(model.model_json_schema(by_alias=True), indent=2), encoding="utf-8", newline="\n")
        written.append(p)
    return written


if __name__ == "__main__":
    for p in export_schemas(Path(__file__).resolve().parents[1] / "contracts" / "schemas"):
        print(p)
