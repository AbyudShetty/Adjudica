"""Model-driven interpretation into a validated DecisionSpec, with application-controlled tools.

Loop: render visible case packet -> model returns tool requests or a final spec -> code dispatches tools from a
restricted registry / validates the spec (schema, references, fidelity, temporal, coverage) -> targeted repair
feedback (bounded) -> fail-closed hardening of anything still invalid.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from campaign_agent.contracts import SourceRef, ValidationResult
from campaign_agent.evidence import CaseEvidence
from campaign_agent.llm import Message, Provider
from campaign_agent import obligations as evob
from campaign_agent.media import inspect_media
from campaign_agent.metrics import run_calculator
from campaign_agent.optimize import solve
from campaign_agent.output import metric_row
from campaign_agent.spec import DecisionSpec, Obligation, Selector, compile_spec, coverage_gaps, uncovered_caps, validate_spec
from campaign_agent.trace import Tracer, llm_event

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
ENVELOPE = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["tool_requests", "final"]},
        "tool_requests": {"type": "array", "items": {"type": "object", "properties": {
            "tool": {"type": "string", "enum": ["get_record", "inspect_media", "calc", "what_if"]}, "args": {"type": "object"}},
            "required": ["tool", "args"]}},
        "spec": {"type": "object"},
    },
    "required": ["action"],
}
MAX_TURNS = 6
MAX_REPAIRS = 2


def system_prompt() -> str:
    schema = json.dumps(DecisionSpec.model_json_schema(), separators=(",", ":"))
    return (PROMPTS / "interpret.md").read_text(encoding="utf-8") + "\n\n## DecisionSpec JSON Schema\n" + schema


def _tbl(rows: list[dict], cols: list[str]) -> str:
    out = [" | ".join(cols)]
    for r in rows:
        out.append(" | ".join("" if r.get(c) is None else str(r.get(c)).replace("\n", " / ") for c in cols))
    return "\n".join(out)


def render_case(ev: CaseEvidence) -> str:
    req = ev.request
    default = compile_spec(DecisionSpec(case_id=req.case_id), ev)
    plan = solve(default)
    mrows = []
    for (a, s), m in default.metrics.items():
        r = metric_row(req, m)
        mrows.append({"ad": a, "scope": s, "spend": r["spend_usd"], "outcomes": m.outcomes, "primary": r["primary"]["value"],
                      "p_status": m.primary_status, "sec_num/den": f"{m.numerator}/{m.denominator}" if m.numerator is not None else "",
                      "sec_pct": r["secondary"]["value"], "s_status": m.secondary_status, "meets": m.meets_limit,
                      "reports": ",".join(m.outcome_report_ids + m.secondary_report_ids), "pending_settles": ",".join(m.pending_settles_on)})
    parts = [
        f"# REQUEST {req.case_id}\n" + json.dumps(req.model_dump(), ensure_ascii=False),
        f"# BRIEF {req.campaign_id}\n" + (ev.brief["text"] if ev.brief else "(none)"),
        "# SCOPES\n" + _tbl(list(ev.scopes.values()), ["scope_id", "region", "country", "audience", "platform", "channel", "os", "language", "age_band", "eligible", "max_spend_usd"]),
        "# ADS (client = funding candidates if delivered in case; peer = research only)\n" + _tbl(list(ev.ads.values()), ["ad_id", "ad_source", "brand", "cta", "media_path", "ad_copy"]),
        "# DELIVERIES\n" + _tbl(list(ev.deliveries.values()), ["delivery_id", "scope_id", "ad_id", "delivery_date", "impressions", "clicks", "interactions", "video_starts", "spend_usd"]),
        "# OUTCOME REPORTS (visible)\n" + _tbl(ev.outcome_reports, ["report_id", "delivery_id", "event", "stage", "count", "reported_on", "settles_on", "measurement_definition"]),
        "# SECONDARY REPORTS (visible)\n" + _tbl(ev.secondary_reports, ["report_id", "delivery_id", "metric", "numerator", "denominator", "window_days", "reported_on", "settles_on"]),
        "# AD LIMITS (visible; effective_on may be after the cutoff = announced, not in force)\n" + _tbl(ev.ad_limits, ["limit_id", "scope_id", "ad_id", "max_spend_usd", "remaining_capacity", "effective_on", "reported_on", "reason"]),
        "# A/B COMPARISONS (complete visible membership; in_case=false marks foreign arms)\n" + _tbl(ev.ab_tests, ["comparison_id", "arm_id", "delivery_id", "in_case", "reported_on", "assignment_method", "changed_element", "held_fixed"]),
        "# VIDEO SEGMENTS (ms from start of the original video)\n" + _tbl(ev.video_segments, ["segment_report_id", "delivery_id", "segment_start_ms", "segment_end_ms", "playbacks_at_start", "playbacks_at_end", "cta_clicks", "reported_on"]),
    ]
    if ev.peer["deliveries"]:
        parts.append("# REFERENCED PEER EVIDENCE (research only, never fundable)\n"
                     + _tbl(list(ev.peer["deliveries"].values()), ["delivery_id", "scope_id", "ad_id", "delivery_date", "impressions", "clicks", "spend_usd"]) + "\n"
                     + _tbl(list(ev.peer["scopes"].values()), ["scope_id", "region", "country", "audience", "platform"]) + "\n"
                     + _tbl(ev.peer["outcome_reports"] + ev.peer["secondary_reports"], ["report_id", "delivery_id", "event", "metric", "stage", "count", "numerator", "denominator", "reported_on", "measurement_definition"]))
    parts.append("# DETERMINISTIC METRICS (eligible scopes, default policy)\n" + _tbl(mrows, list(mrows[0]) if mrows else ["none"]))
    parts.append("# DEFAULT GATES\n" + "\n".join(f"{g.get('pair') or g.get('option')}: fundable={g['fundable']} {'; '.join(g['why'])}" for g in default.gate_log))
    parts.append("# DEFAULT PLAN (before your constraints)\n" + json.dumps(
        {"allocations": [[a["ad_id"], a["scope_id"], str(a["amount"])] for a in plan.allocations], "unallocated": str(plan.unallocated)}))
    return "\n\n".join(parts)


def _summarize_plan(spec: DecisionSpec, ev: CaseEvidence) -> dict:
    model = compile_spec(spec, ev)
    plan = solve(model)
    return {"status": plan.status, "allocations": [[a["ad_id"], a["scope_id"], str(a["amount"])] for a in plan.allocations],
            "unallocated": str(plan.unallocated), "gate_log": model.gate_log, "blocked": model.blocked, "binding": plan.binding}


def dispatch(tool: str, args: dict, ev: CaseEvidence, provider: Provider, media_dir: Path, media_obs: dict,
             tracer: Optional[Tracer] = None) -> dict:
    try:
        if tool == "get_record":
            rec = ev.get_record(str(args.get("record_id")))
            return {"record": rec} if rec is not None else {"error": "not visible in this case at the cutoff"}
        if tool == "calc":
            return run_calculator(str(args.get("name")), dict(args.get("args") or {}))
        if tool == "inspect_media":
            obs = inspect_media(ev, provider, media_dir, ad_id=str(args.get("ad_id")), question=str(args.get("question", "")),
                                delivery_id=args.get("delivery_id"), start_ms=args.get("start_ms"), end_ms=args.get("end_ms"),
                                frames=int(args.get("frames") or 8), purpose=str(args.get("purpose") or "creative_claim"),
                                origin=str(args.get("_origin") or "model"))
            if obs.get("observation_id"):
                media_obs[obs["observation_id"]] = obs
            if tracer is not None:
                tracer.emit("media_observation", {"observation": obs})
            return obs
        if tool == "what_if":
            spec = DecisionSpec.model_validate(args.get("spec") or {})
            return _summarize_plan(spec, ev)
        return {"error": f"unknown tool {tool}"}
    except (ValueError, ValidationError, KeyError, TypeError) as e:
        return {"error": str(e)[:800]}


def result_summary(tool: str, r: dict) -> str:
    """tool_result summary: media observations lead with id/text/features so quotes stay verifiable after truncation."""
    if tool == "inspect_media" and "observation_id" in r:
        head = {k: r.get(k) for k in ("observation_id", "ad_id", "delivery_id", "window_label", "basis", "extraction_status",
                                      "observation_status", "observation_text", "features", "visible_text", "uncertainty", "error")}
        return json.dumps(head, ensure_ascii=False, default=str)
    return json.dumps(r, default=str)[:1500]


def ordering_probe(spec: DecisionSpec, ev: CaseEvidence) -> list[ValidationResult]:
    """O1: if utilization-first and primary-first give different plans, surface both so the reading is confirmed."""
    if ev.request.objective != "cost_per_outcome":
        return []
    other = "utilization_first" if spec.objective.ordering == "primary_first" else "primary_first"
    plans = {}
    for o in (spec.objective.ordering, other):
        alt = spec.model_copy(update={"objective": spec.objective.model_copy(update={"ordering": o})})
        pl = solve(compile_spec(alt, ev))
        plans[o] = ([(a["ad_id"], a["scope_id"], str(a["amount"])) for a in pl.allocations], str(pl.unallocated))
    if plans[spec.objective.ordering] == plans[other]:
        return []
    return [ValidationResult(check_id="probe.objective_ordering", severity="high", status="warn",
                             message=f"Objective ordering changes the plan. {spec.objective.ordering}: {plans[spec.objective.ordering]}; "
                                     f"{other}: {plans[other]}. Default policy is utilization_first (fill supported room, then outcomes). "
                                     "Use primary_first only if the request explicitly prefers the best pooled cost per outcome over "
                                     "spending supported room (e.g. 'only the single cheapest', 'do not spend on weaker options'); "
                                     "'strongest/best placements' in each market is satisfied by gating and ranking.")]


def harden(spec: DecisionSpec, failures: list) -> DecisionSpec:
    """Fail closed: every still-invalid constraint becomes an unresolved obligation blocking its selector."""
    bad_ids = {r.check_id.split(".")[2] for r in failures if r.check_id.count(".") >= 2 and r.check_id.split(".")[0] in
               ("ref", "selector", "type", "fidelity", "temporal")}
    if not bad_ids:
        return spec
    d = spec.model_copy(deep=True)
    obligations = list(d.obligations)

    def block(item_id: str, sel: Optional[Selector], what: str):
        obligations.append(Obligation(id=f"unresolved:{item_id}", summary=f"{what} {item_id} failed validation", kind="hard_constraint",
                                      resolution="unresolved", reason="; ".join(r.message for r in failures if f".{item_id}" in r.check_id)[:500],
                                      affects=sel, sources=[SourceRef(source_type="request", source_id=spec.case_id, field="question")]))
    for name in ("spend_caps", "prohibitions", "min_evidence", "rate_constraints", "terms", "bookings", "exclusive_groups"):
        keep = []
        for it in getattr(d, name):
            if it.id in bad_ids:
                sel = getattr(it, "selector", None)
                if name == "terms":
                    sel = Selector(ad_ids=it.ad_ids) if it.ad_ids else None
                if name == "bookings":
                    sel = Selector(ad_ids=[it.ad_id], scope_ids=[it.scope_id])
                if name == "prohibitions":   # an unverifiable prohibition still blocks (conservative)
                    sel = it.selector
                if name == "exclusive_groups":
                    sel = None
                block(it.id, sel if (sel is None or sel.ad_ids or sel.scope_ids) else None, name[:-1])
            else:
                keep.append(it)
        setattr(d, name, keep)
    d.assessments = [a for a in d.assessments if a.record_id not in bad_ids]
    d.obligations = [o for o in obligations if not (o.id in bad_ids and o.resolution == "applied")]
    return d


def interpret(ev: CaseEvidence, provider: Provider, tracer: Tracer, media_dir: Path) -> tuple[DecisionSpec, dict, list]:
    """Returns (validated/hardened spec, media observations, validation results)."""
    case_id = ev.request.case_id
    system = system_prompt()
    obligations = evob.detect(ev)
    tracer.emit("evidence_obligations", {"phase": "detected", "obligations": [o.as_dict() for o in obligations]})
    packet = render_case(ev)
    if obligations:
        packet += ("\n\n# EVIDENCE OBLIGATIONS (decisions/claims that depend on observable media; inspect before finalizing)\n"
                   + "\n".join(f"- {o.id} [{o.purpose}] ad={o.ad_id} delivery={o.delivery_id} window_ms={o.window_ms}: "
                                f"trigger {o.trigger['source_id']}.{o.trigger['field']}: \"{o.trigger['quote']}\"" for o in obligations)
                   + "\nRequest inspect_media for each with a sharp, feature-level question (pass delivery_id so the delivered "
                     "window is used). Eligibility decisions must cite the observation (source_type media) in a prohibition or an "
                     "obligation; unmet obligations are inspected by the application before your spec is accepted.")
    single_pass = bool(getattr(provider, "single_pass_interpret", False))
    ask = ("Produce the DecisionSpec as action=final in this reply. Do not request tools."
           if single_pass else "Produce the DecisionSpec (request tools first only if they can change it).")
    convo = [Message(packet + "\n\n" + ask)]
    media_obs: dict = {}
    app_inspected = False
    spec: Optional[DecisionSpec] = None
    results: list = []
    repairs = 0
    max_turns = (1 + MAX_REPAIRS) if single_pass else (MAX_TURNS + MAX_REPAIRS)
    for turn in range(1, max_turns + 1):
        res = provider.complete(system, convo, ENVELOPE, role="interpret" if repairs == 0 else "repair", case_id=case_id)
        tracer.emit("llm_call", llm_event(provider, res, role="interpret" if repairs == 0 else "repair", turn=turn))
        if res.status != "ok":
            tracer.emit("error", {"where": "interpret", "message": res.error or res.status})
            break
        out = res.data
        if out.get("action") == "tool_requests" and single_pass:
            if repairs >= MAX_REPAIRS:
                tracer.emit("error", {"where": "interpret", "message": "single-pass provider returned tool requests repeatedly"})
                spec = None
                break
            repairs += 1
            tracer.emit("repair", {"attempt": repairs, "reasons": ["single_pass_tool_request"]})
            convo += [Message("Your previous reply: " + json.dumps(out, ensure_ascii=False)[:8000]),
                      Message("This provider does not allow tool requests. Return action final with the full spec now.")]
            continue
        if out.get("action") == "tool_requests" and turn > MAX_TURNS:
            convo += [Message("Tool budget exhausted. Return action final with the full spec now.")]
            continue
        if out.get("action") == "tool_requests":
            replies = []
            for tr in (out.get("tool_requests") or [])[:6]:
                tracer.emit("tool_request", {"turn": turn, "tool": tr.get("tool"), "args": tr.get("args"), "origin": "model"})
                r = dispatch(tr.get("tool"), tr.get("args") or {}, ev, provider, media_dir, media_obs, tracer)
                tracer.emit("tool_result", {"turn": turn, "tool": tr.get("tool"), "ok": "error" not in r,
                                            "observation_id": r.get("observation_id"), "summary": result_summary(tr.get("tool"), r)})
                replies.append({"tool": tr.get("tool"), "args": tr.get("args"), "result": r})
            convo.append(Message("Your previous reply: " + json.dumps(out, ensure_ascii=False)[:6000]))
            convo.append(Message("TOOL RESULTS:\n" + json.dumps(replies, ensure_ascii=False, default=str)[:30000]
                                 + "\nContinue: more tool_requests, or action final with the spec."))
            continue
        try:
            spec = DecisionSpec.model_validate((out.get("spec") or {}) | {"case_id": case_id})
        except ValidationError as e:
            if repairs >= MAX_REPAIRS:
                tracer.emit("error", {"where": "spec_schema", "message": str(e)[:2000]})
                spec = None
                break
            repairs += 1
            tracer.emit("repair", {"attempt": repairs, "reasons": ["schema"], "detail": str(e)[:2000]})
            convo += [Message("Your previous reply: " + json.dumps(out, ensure_ascii=False)[:8000]),
                      Message("The spec failed schema validation:\n" + str(e)[:4000] + "\nReturn action final with a corrected spec.")]
            continue
        tracer.emit("spec_proposed", {"turn": turn, "spec": spec})
        evob.update(obligations, media_obs)
        open_obs = [o for o in obligations if o.status == "open"]
        if open_obs and not app_inspected:
            app_inspected = True
            replies = []
            for o in open_obs:
                args = {"ad_id": o.ad_id, "delivery_id": o.delivery_id, "question": o.question, "purpose": o.purpose,
                        "frames": 12 if o.purpose == "eligibility" else 8, "_origin": f"application:{o.id}"}
                if o.window_ms:
                    args |= {"start_ms": o.window_ms[0], "end_ms": o.window_ms[1]}
                tracer.emit("tool_request", {"turn": turn, "tool": "inspect_media", "args": args, "origin": "application_obligation",
                                             "obligation_id": o.id})
                r = dispatch("inspect_media", args, ev, provider, media_dir, media_obs, tracer)
                tracer.emit("tool_result", {"turn": turn, "tool": "inspect_media", "ok": "error" not in r,
                                            "observation_id": r.get("observation_id"), "summary": result_summary("inspect_media", r)})
                replies.append({"obligation": o.id, "result": r})
            evob.update(obligations, media_obs)
            convo += [Message("Your previous reply: " + json.dumps(out, ensure_ascii=False)[:12000]),
                      Message("EVIDENCE OBLIGATIONS were fulfilled by the application:\n" + json.dumps(replies, ensure_ascii=False, default=str)[:30000]
                              + "\nRevise the spec in light of these observations. Ground any eligibility decision on the observation "
                                "(sources: {source_type: media, source_id: <observation_id>, quote: <verbatim from observation_text>}). "
                                "Return action final with the full spec.")]
            continue
        results = validate_spec(spec, ev, media_obs)
        gaps = coverage_gaps(spec, ev)
        failures = [r for r in results if r.status == "fail" and r.severity in ("critical", "high")]
        results += ordering_probe(spec, ev)
        # A different counterfactual objective is diagnostic. Repair only an
        # actual policy conflict or missing evidence, not different optima.
        if repairs == 0:
            failures += [r for r in results if r.check_id.startswith("probe.") and r.check_id != "probe.objective_ordering"]
        tracer.emit("spec_validated", {"results": results, "coverage_gaps": gaps})
        ungrounded = ungrounded_feedback(spec, obligations)
        if (failures or gaps or ungrounded) and repairs < MAX_REPAIRS:
            repairs += 1
            tracer.emit("repair", {"attempt": repairs, "reasons": [r.check_id for r in failures] + [f"coverage:{g['text']}" for g in gaps]
                                   + [f"ungrounded:{o}" for o, _ in ungrounded]})
            msg = "Validation feedback on your spec:\n"
            msg += "\n".join(f"- {r.check_id}: {r.message}" for r in failures)
            msg += "".join(f"\n- {text}" for _, text in ungrounded)
            if gaps:
                msg += ("\nPhrases in the request or in limit notes in force that no spec item cites (cover each with the item it implies - "
                        "e.g. experiment price/fee/durations/units, a cap, a term - or an obligation with an explicit disposition quoting it):\n"
                        + "\n".join(f"- {g['kind']}: {g['text']!r}" + (f" (in {g['source']})" if g.get("source") else "") for g in gaps))
            convo += [Message("Your previous reply: " + json.dumps(out, ensure_ascii=False)[:12000]),
                      Message(msg + "\nReturn action final with the corrected full spec.")]
            continue
        break
    if spec is None:
        # interpretation failed: hold the whole plan rather than fall back to a less constrained one
        spec = DecisionSpec(case_id=case_id, obligations=[Obligation(
            id="unresolved:interpretation", summary="request could not be interpreted into a valid spec", kind="hard_constraint",
            resolution="unresolved", reason="interpreter failure", affects=None,
            sources=[SourceRef(source_type="request", source_id=case_id, field="question")])])
        results = validate_spec(spec, ev, media_obs)
    else:
        failures = [r for r in results if r.status == "fail" and r.severity in ("critical", "high")]
        spec = harden(spec, failures)
        missing = uncovered_caps(spec, ev)
        if missing:   # a stated cap that never reached the spec: hold the whole plan (scope cannot be established)
            spec = spec.model_copy(update={"obligations": spec.obligations + [Obligation(
                id="unresolved:uncovered_cap", summary="the request states a cap the spec does not encode: " + "; ".join(m["amount"] for m in missing),
                kind="hard_constraint", materiality="material", resolution="missing_evidence", reason="cap stated in the request is not in the spec",
                affects=None, sources=[SourceRef(source_type="request", source_id=case_id, field="question")])]})
            results.append(ValidationResult(check_id="coverage.uncovered_cap", severity="high", status="fail",
                                            message="request cap not encoded: " + "; ".join(m["sentence"][:120] for m in missing)))
        for g in coverage_gaps(spec, ev):   # recall aid only: surfaced, not silently dropped
            results.append(ValidationResult(check_id=f"coverage.{g['kind']}.{g['start']}", severity="medium", status="warn",
                                            message=f"request phrase not cited: {g['text']!r}"))
    spec, ob_results = enforce_obligations(spec, ev, obligations, media_obs)
    results += ob_results
    tracer.emit("evidence_obligations", {"phase": "final", "obligations": [o.as_dict() for o in obligations]})
    return spec, media_obs, results


def ungrounded_feedback(spec: DecisionSpec, obligations: list) -> list[tuple[str, str]]:
    """Satisfied eligibility obligations whose observation no spec item cites: one repair chance before the pair is held."""
    return [(o.id, f"eligibility obligation {o.id} for {o.ad_id}/{o.delivery_id} is satisfied by {o.satisfied_by}, but no spec item cites it. "
                   "Add a source {source_type: media, source_id: <observation id>, quote: <verbatim from observation_text>} to the item "
                   "that decides this ad's eligibility, and make that decision follow from what the observation shows.")
            for o in obligations if o.purpose == "eligibility" and o.status == "satisfied" and not evob.grounded(spec, o)]


def enforce_obligations(spec: DecisionSpec, ev: CaseEvidence, obligations: list, media_obs: dict) -> tuple[DecisionSpec, list]:
    """Eligibility obligations must be satisfied by an observation AND the spec must ground the pair's decision on it;
    otherwise the pair is held by an unresolved obligation (fail-closed). Other purposes are reported, not blocking."""
    evob.update(obligations, media_obs)
    results, extra = [], []
    for o in obligations:
        ok = o.status == "satisfied" and (o.purpose != "eligibility" or evob.grounded(spec, o))
        results.append(ValidationResult(check_id=f"evidence.obligation.{o.id}", severity="high" if o.purpose == "eligibility" else "medium",
                                        status="pass" if ok else ("fail" if o.purpose == "eligibility" else "warn"),
                                        message="" if ok else f"{o.purpose} obligation for {o.ad_id}/{o.delivery_id} is {o.status}"
                                        + ("" if o.status != "satisfied" else " but no spec item cites the observation"),
                                        refs=o.satisfied_by + [o.trigger["source_id"]]))
        if o.purpose == "eligibility" and not ok and o.scope_id:
            extra.append(Obligation(id=f"unresolved:{o.id}", summary=f"eligibility of {o.ad_id} in {o.scope_id} depends on observable content",
                                    kind="hard_constraint", resolution="missing_evidence",
                                    reason=f"obligation {o.status}; decision not grounded on a media observation",
                                    affects=Selector(ad_ids=[o.ad_id], scope_ids=[o.scope_id]),
                                    sources=[SourceRef(source_type="record", source_id=o.trigger["source_id"], field=o.trigger["field"],
                                                       quote=o.trigger["quote"])]))
    if extra:
        spec = spec.model_copy(update={"obligations": list(spec.obligations) + extra})
    return spec, results
