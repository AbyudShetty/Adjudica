"""DecisionSpec (IR v1): typed business obligations, constraints and terms; validation; lowering.

The model proposes a DecisionSpec. Code validates every reference, selector, unit, date and quote, checks
semantic consistency against cues in the cited text, and lowers only supported constructs into a
solver-neutral `CompiledModel`. Business semantics (this file) stay separate from solver matrices (optimize.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from agent.contracts import SPEC_VERSION, SourceRef, ValidationResult
from agent.evidence import CaseEvidence
from agent.metrics import Assessment, F, PairMetric, compare, delivered_pairs, pair_metrics

Resolution = Literal["applied", "not_applicable", "superseded", "conflict", "unsupported", "missing_evidence", "unresolved"]
BLOCKING = {"conflict", "unsupported", "missing_evidence", "unresolved"}


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Selector(_M):
    """Typed entity selector. None = any. Expanded to explicit (ad, scope) pairs by code."""
    ad_ids: Optional[list[str]] = None
    scope_ids: Optional[list[str]] = None


class Obligation(_M):
    id: str
    summary: str
    kind: Literal["hard_constraint", "objective", "deliverable", "preference", "context", "not_a_constraint"]
    materiality: Literal["material", "non_material"] = "material"
    resolution: Resolution = "applied"
    reason: str = ""
    affects: Optional[Selector] = None          # decisions blocked while unresolved; None = whole plan
    links: list[str] = []                       # ids of constraints / terms / deliverables realising it
    sources: list[SourceRef] = []


class Objective(_M):
    ordering: Literal["utilization_first", "primary_first"] = "utilization_first"
    rationale: str = ""
    sources: list[SourceRef] = []


class SpendCap(_M):
    id: str
    group: str                                   # versions of one cap share a group
    selector: Selector
    bound_usd: str
    aggregation: Literal["sum", "per_pair"] = "sum"
    published_on: Optional[str] = None
    effective_on: Optional[str] = None
    approval: Literal["approved", "unapproved", "unknown"] = "approved"
    supersedes: list[str] = []
    sources: list[SourceRef] = Field(min_length=1)


class Prohibition(_M):
    id: str
    selector: Selector
    reason: str
    sources: list[SourceRef] = Field(min_length=1)


class MinEvidence(_M):
    id: str
    selector: Selector
    min_confirmed_outcomes: int = Field(ge=0)
    exempt_ad_ids: list[str] = []
    exemption_sources: list[SourceRef] = []
    sources: list[SourceRef] = Field(min_length=1)


class RateConstraint(_M):
    id: str
    aggregation: Literal["per_placement", "portfolio", "per_market"]
    operator: Literal["<=", ">="]
    limit_pct: str
    basis: Literal["confirmed", "projected"] = "confirmed"
    selector: Selector = Selector()
    replaces_request_default: bool = False       # true when the request's own limit is portfolio/market level
    sources: list[SourceRef] = Field(min_length=1)


class CommercialTerm(_M):
    id: str
    kind: Literal["contribution_per_outcome", "incentive_per_outcome", "outcome_value",
                  "test_price_per_arm", "test_fee_one_time"]
    ad_ids: Optional[list[str]] = None
    amount_usd: str
    published_on: Optional[str] = None
    effective_on: Optional[str] = None
    approved_for_current: Optional[bool] = True
    net_of: list[str] = []                       # e.g. ["returns", "offer_credits", "incentive"]
    sources: list[SourceRef] = Field(min_length=1)


class BookingOption(_M):
    id: str
    ad_id: str
    scope_id: str
    price_usd: str
    projection: Literal["floor_hist_rate", "signed_counts"] = "floor_hist_rate"
    signed_outcomes: Optional[int] = None
    signed_numerator: Optional[int] = None
    signed_denominator: Optional[int] = None
    sources: list[SourceRef] = Field(min_length=1)


class ExclusiveGroup(_M):
    id: str
    option_ids: list[str]
    max_select: int = 1
    min_select: int = 0
    sources: list[SourceRef] = Field(min_length=1)


class EvidenceAssessment(_M):
    record_id: str
    maturity: Optional[Literal["final", "partial_window", "provisional", "incomplete_cohort"]] = None
    authority: Optional[Literal["controlling", "superseded", "not_authoritative"]] = None
    exclude_from_pooling: bool = False
    reason: str
    sources: list[SourceRef] = Field(min_length=1)


class ExperimentRequest(_M):
    arms: int = 2
    per_arm_usd: Optional[str] = None
    one_time_fees_usd: Optional[str] = None
    result_date: Optional[str] = None
    delivery_days: Optional[int] = None
    reporting_days: Optional[int] = None
    slot_scope_id: Optional[str] = None
    sources: list[SourceRef] = Field(min_length=1)


class Deliverable(_M):
    id: str
    kind: Literal["comparison_analysis", "test_proposal", "creative_edit", "creative_brief", "counterfactual",
                  "ranking", "metric_explanation", "peer_benchmark", "other"]
    description: str
    sources: list[SourceRef] = []


class DecisionSpec(_M):
    spec_version: Literal["decision-spec/1"] = SPEC_VERSION
    case_id: str
    mode: Literal["divisible", "bookings_only", "mixed"] = "divisible"
    objective: Objective = Objective()
    obligations: list[Obligation] = []
    spend_caps: list[SpendCap] = []
    prohibitions: list[Prohibition] = []
    min_evidence: list[MinEvidence] = []
    rate_constraints: list[RateConstraint] = []
    terms: list[CommercialTerm] = []
    bookings: list[BookingOption] = []
    exclusive_groups: list[ExclusiveGroup] = []
    assessments: list[EvidenceAssessment] = []
    experiment: Optional[ExperimentRequest] = None
    deliverables: list[Deliverable] = []
    assumptions: list[str] = []


# ======================= validation =======================
_WS = re.compile(r"\s+")
NUM = re.compile(r"(?<![\w.])\$?(\d[\d,]*(?:\.\d+)?)")
DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")


def _norm(s: str) -> str:
    return _WS.sub(" ", s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')).strip().lower()


def _nums(s: str) -> set[Fraction]:
    return {F(m.replace(",", "")) for m in NUM.findall(s)}


def source_text(ev: CaseEvidence, ref: SourceRef, media_obs: dict[str, dict] | None = None) -> Optional[str]:
    req = ev.request
    if ref.source_type == "request":
        if ref.source_id != req.case_id:
            return None
        return str(getattr(req, ref.field or "question", "") or "")
    if ref.source_type == "brief":
        return ev.brief["text"] if ev.brief and ref.source_id == req.campaign_id else None
    if ref.source_type == "media":
        obs = (media_obs or {}).get(ref.source_id)
        return obs.get("observation_text") if obs else None
    if ref.source_type == "calc":
        return ""
    rec = ev.records().get(ref.source_id)
    if rec is None:
        return None
    if ref.field and ref.field in rec:
        return "" if rec[ref.field] is None else str(rec[ref.field])
    return " ".join(str(v) for v in rec.values() if v is not None)


def check_ref(ev: CaseEvidence, ref: SourceRef, media_obs=None) -> Optional[str]:
    """Returns an error string, or None when the ref resolves and its quote is verbatim."""
    text = source_text(ev, ref, media_obs)
    if text is None:
        return f"unresolvable source {ref.source_type}:{ref.source_id}"
    if ref.quote and _norm(ref.quote) not in _norm(text):
        return f"quote not found in {ref.source_id}.{ref.field}: {ref.quote[:80]!r}"
    return None


def _quotes(refs: list[SourceRef]) -> str:
    return " ".join(r.quote or "" for r in refs)


def _expand(ev: CaseEvidence, sel: Selector, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(a, s) for a, s in pairs if (sel.ad_ids is None or a in sel.ad_ids) and (sel.scope_ids is None or s in sel.scope_ids)]


def validate_spec(spec: DecisionSpec, ev: CaseEvidence, media_obs: dict | None = None) -> list[ValidationResult]:
    """Deterministic structural + fidelity validation. Mutates nothing; returns check results."""
    out: list[ValidationResult] = []
    as_of = ev.as_of

    def res(cid, sev, ok, msg="", refs=()):
        out.append(ValidationResult(check_id=cid, severity=sev, status="pass" if ok else "fail", message=msg, refs=list(refs)))

    if spec.case_id != ev.request.case_id:
        res("spec.case_id", "critical", False, f"{spec.case_id} != {ev.request.case_id}")
    client_ads, scopes = set(ev.client_ads()), set(ev.scopes)
    items = ([("cap", c.id, c.sources, c) for c in spec.spend_caps] + [("prohibition", p.id, p.sources, p) for p in spec.prohibitions]
             + [("min_evidence", m.id, m.sources, m) for m in spec.min_evidence]
             + [("rate", r.id, r.sources, r) for r in spec.rate_constraints] + [("term", t.id, t.sources, t) for t in spec.terms]
             + [("booking", b.id, b.sources, b) for b in spec.bookings] + [("exclusive", g.id, g.sources, g) for g in spec.exclusive_groups]
             + [("assessment", a.record_id, a.sources, a) for a in spec.assessments]
             + [("obligation", o.id, o.sources, o) for o in spec.obligations])
    if spec.experiment:
        items.append(("experiment", "experiment", spec.experiment.sources, spec.experiment))
    ids = [i for k, i, _, _ in items if k not in ("assessment", "experiment")]
    if len(ids) != len(set(ids)):
        res("spec.unique_ids", "high", False, "duplicate ids")
    for kind, iid, refs, obj in items:
        for r in refs:
            err = check_ref(ev, r, media_obs)
            if err:
                res(f"ref.{kind}.{iid}", "critical", False, err, [r.source_id])
        sel = getattr(obj, "selector", None)
        if sel is not None:
            bad = [a for a in (sel.ad_ids or []) if a not in client_ads] + [s for s in (sel.scope_ids or []) if s not in scopes]
            if bad:
                res(f"selector.{kind}.{iid}", "critical", False, f"unknown or non-client ids {bad}")
        q = _quotes(refs)
        # numeric fidelity: every typed amount must be stated in its cited text
        for fname in ("bound_usd", "amount_usd", "price_usd", "limit_pct", "per_arm_usd", "one_time_fees_usd", "min_confirmed_outcomes"):
            v = getattr(obj, fname, None)
            if v is None or (fname == "min_confirmed_outcomes" and v == 0):
                continue
            try:
                fv = F(v)
            except (ValueError, ZeroDivisionError):
                res(f"type.{kind}.{iid}.{fname}", "critical", False, f"not a number: {v}")
                continue
            if fv < 0:
                res(f"type.{kind}.{iid}.{fname}", "critical", False, "negative")
            texts = q + " " + " ".join(source_text(ev, r, media_obs) or "" for r in refs if not r.quote)
            if fv not in _nums(texts):
                res(f"fidelity.{kind}.{iid}.{fname}", "high", False, f"{fname}={v} not stated in cited text")
        for fname in ("published_on", "effective_on", "result_date"):
            v = getattr(obj, fname, None)
            if v and not DATE.fullmatch(v):
                res(f"type.{kind}.{iid}.{fname}", "critical", False, f"bad date {v}")
        # temporal: anything granting current permission must be published by the cutoff
        pub = getattr(obj, "published_on", None)
        if pub and pub > as_of and kind in ("cap", "term"):
            res(f"temporal.{kind}.{iid}", "critical", False, f"published {pub} after cutoff {as_of}")
        # comparator fidelity for rate constraints
        if kind == "rate":
            nq = _norm(q)
            says_max = any(w in nq for w in ("at most", "no more than", "ceiling", "cap", "maximum", "<=", "or below", "limit"))
            says_min = any(w in nq for w in ("at least", "floor", "minimum", ">=", "or above", "no less than"))
            if (obj.operator == "<=" and says_min and not says_max) or (obj.operator == ">=" and says_max and not says_min):
                res(f"fidelity.rate.{iid}.operator", "critical", False, f"operator {obj.operator} contradicts cited wording")
            if obj.limit_pct and not (0 <= F(obj.limit_pct) <= 100):
                res(f"type.rate.{iid}.limit_pct", "critical", False, "limit outside 0..100")
    for b in spec.bookings:
        if b.ad_id not in client_ads or b.scope_id not in scopes or ev.scopes[b.scope_id]["eligible"] != 1:
            res(f"selector.booking.{b.id}", "critical", False, "booking must target a client ad in an eligible case scope")
    opt_ids = {b.id for b in spec.bookings}
    for g in spec.exclusive_groups:
        if not set(g.option_ids) <= opt_ids:
            res(f"selector.exclusive.{g.id}", "critical", False, "unknown option ids")
    if spec.mode != "divisible" and not spec.bookings:
        res("spec.mode", "critical", False, f"mode {spec.mode} without bookings")
    # semantic probes (warn): consequential readings the model must confirm or correct once
    for o in spec.obligations:
        if o.materiality == "material" and o.resolution in BLOCKING:
            scope = "the ENTIRE budget" if o.affects is None else f"funding of {o.affects.model_dump(exclude_none=True)}"
            out.append(ValidationResult(check_id=f"probe.{'whole_plan_hold' if o.affects is None else 'blocking_obligation'}.{o.id}",
                                        severity="high", status="warn",
                                        message=f"obligation {o.id} ({o.resolution}) blocks {scope}. Keep it only if a quoted source states a "
                                                "concrete requirement that cannot be applied with the evidence. An ambiguous description, an "
                                                "ordinary booking/approval verb, or a narrative request is not an unmet funding requirement: "
                                                "resolve it (applied / not_applicable / deliverable) instead."))
    for p in spec.prohibitions:
        if not any(RESTRICTIVE.search(source_text(ev, r, media_obs) if not r.quote else r.quote) for r in p.sources):
            out.append(ValidationResult(check_id=f"probe.prohibition_language.{p.id}", severity="high", status="warn",
                                        message=f"prohibition {p.id} cites no restrictive wording (closed/cannot/not approved/requires/"
                                                "ineligible/...). A descriptive phrase is not a ban; remove it or cite the controlling restriction."))
    if not any(r.status == "fail" for r in out):
        res("spec.structural", "info", True, "all references, selectors, units and dates validated")
    return out


RESTRICTIVE = re.compile(r"\b(?:closed|cannot|can't|can not|not (?:approved|eligible|available|allowed|permitted|bookable|satisf\w*)|"
                         r"ineligible|excluded?|prohibit\w*|out of scope|no (?:room|capacity|slots?|spend)|stopped|paused|ended|"
                         r"requires?|required|must|only|hard stop|does not (?:satisfy|meet|qualify)|fails?|zero (?:cap|spend))\b|\$0(?![\d.])", re.I)


# ---------------- coverage (recall aid; not a certificate of comprehension) ----------------
CUE_PATTERNS = {
    "amount": re.compile(r"\$\d[\d,]*(?:\.\d+)?"),
    "percent": re.compile(r"\d+(?:\.\d+)?\s?%"),
    "date": DATE,
    "record_id": re.compile(r"\b(?:delivery|ad|scope)_\d+\b"),
    "minimum": re.compile(r"\bat least \d+|\bminimum\b", re.I),
    "exclusivity": re.compile(r"\b(?:only one|at most one|just one|one of|either)\b", re.I),
    "prohibition": re.compile(r"\b(?:closed|cannot|can't|do not|don't|never|not approved|out of scope|excluded?)\b", re.I),
    "shared": re.compile(r"\b(?:shared|combined|together)\b", re.I),
}


def detect_cues(text: str) -> list[dict]:
    cues = []
    for kind, pat in CUE_PATTERNS.items():
        for m in pat.finditer(text):
            cues.append({"kind": kind, "text": m.group(0), "start": m.start()})
    return cues


def coverage_gaps(spec: DecisionSpec, ev: CaseEvidence) -> list[dict]:
    """Cues in the request text not covered by any cited quote in the spec (and not the budget itself)."""
    q = ev.request.question
    cited = _norm(" ".join(r.quote or "" for o in _all_refs(spec) for r in [o]))
    budget = F(ev.request.budget_usd)
    gaps = []
    for c in detect_cues(q):
        if c["kind"] == "amount" and F(c["text"].lstrip("$").replace(",", "")) == budget:
            continue
        if _norm(c["text"]) not in cited:
            gaps.append(c)
    return gaps


def _all_refs(spec: DecisionSpec) -> list[SourceRef]:
    refs: list[SourceRef] = list(spec.objective.sources)
    for coll in (spec.obligations, spec.spend_caps, spec.prohibitions, spec.min_evidence, spec.rate_constraints, spec.terms,
                 spec.bookings, spec.exclusive_groups, spec.assessments, spec.deliverables):
        for o in coll:
            refs += o.sources
    if spec.experiment:
        refs += spec.experiment.sources
    return refs


# ======================= lowering =======================
@dataclass
class Candidate:
    """A divisible (ad, scope) spend variable or a whole booking option."""
    var_id: str
    ad_id: str
    scope_id: str
    kind: Literal["divisible", "booking"]
    ub_usd: Optional[Fraction]                 # per-variable upper bound (divisible) / price (booking)
    outcomes_per_usd: Fraction                 # divisible: hist rate; booking: unused
    net_per_usd: Optional[Fraction]            # divisible net coefficient
    num_per_usd: Optional[Fraction] = None     # secondary cohort counts per $ (for aggregate rate rows)
    den_per_usd: Optional[Fraction] = None
    booking_outcomes: Optional[int] = None
    booking_net: Optional[Fraction] = None
    booking_num: Optional[Fraction] = None
    booking_den: Optional[Fraction] = None
    market: Optional[str] = None


@dataclass
class LinearRow:
    row_id: str
    coeffs: dict[str, Fraction]                # var_id -> coefficient (spend vars in USD, booking vars binary)
    op: Literal["<=", ">=", "=="]
    rhs: Fraction
    origin: str                                 # provenance id (scope cap, ad-limit, spec id, ...)


@dataclass
class CompiledModel:
    case_id: str
    objective: str
    ordering: str
    budget: Fraction
    candidates: list[Candidate]
    rows: list[LinearRow]
    gate_log: list[dict]                       # per pair: fundable? why
    blocked: list[dict]                        # unresolved obligations and what they block
    applied_caps: list[dict]
    metrics: dict[tuple[str, str], PairMetric]
    assumptions: list[str] = field(default_factory=list)
    hold_all: bool = False


def effective_limit(rows: list[dict], as_of: str) -> Optional[dict]:
    """A1: latest version published and effective by the cutoff (visible rows only reach here)."""
    cur = [r for r in rows if r["reported_on"] <= as_of and r["effective_on"] <= as_of]
    return max(cur, key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"])) if cur else None


def _select_cap_versions(caps: list[SpendCap], as_of: str, log: list[dict]) -> list[SpendCap]:
    chosen = []
    for g in sorted({c.group for c in caps}):
        vs = [c for c in caps if c.group == g]
        superseded = {s for c in vs for s in c.supersedes}
        live = [c for c in vs if c.id not in superseded and c.approval == "approved"
                and (c.published_on or "0000") <= as_of and (c.effective_on or c.published_on or "0000") <= as_of]
        for c in vs:
            if c not in live:
                log.append({"cap": c.id, "group": g, "status": "inactive", "why": "superseded/unapproved/not effective at cutoff"})
        if live:
            best = max(live, key=lambda c: (c.effective_on or c.published_on or "", c.published_on or "", c.id))
            chosen.append(best)
            log.append({"cap": best.id, "group": g, "status": "applied"})
    return chosen


def _term(spec: DecisionSpec, kind: str, ad_id: str, as_of: str) -> Optional[CommercialTerm]:
    ts = [t for t in spec.terms if t.kind == kind and (t.ad_ids is None or ad_id in t.ad_ids)
          and t.approved_for_current is not False and (t.published_on or "0000") <= as_of and (t.effective_on or t.published_on or "0000") <= as_of]
    return max(ts, key=lambda t: (t.effective_on or t.published_on or "", t.id)) if ts else None


def unit_economics(spec: DecisionSpec, ev: CaseEvidence, ad_id: str) -> tuple[Optional[Fraction], Fraction]:
    """(unit value before incentive, incentive per outcome) for net_value."""
    as_of, req = ev.as_of, ev.request
    t = _term(spec, "contribution_per_outcome", ad_id, as_of) or _term(spec, "outcome_value", ad_id, as_of)
    value = F(t.amount_usd) if t else (F(req.outcome_value_usd) if req.outcome_value_usd else None)
    inc_t = _term(spec, "incentive_per_outcome", ad_id, as_of)
    incentive = F(inc_t.amount_usd) if inc_t else (F(req.incentive_cost_usd) if req.incentive_cost_usd else Fraction(0))
    if t and "incentive" in t.net_of:
        incentive = Fraction(0)
    return value, incentive


def compile_spec(spec: DecisionSpec, ev: CaseEvidence) -> CompiledModel:
    req, as_of = ev.request, ev.as_of
    budget = F(req.budget_usd)
    assess = {a.record_id: Assessment(a.record_id, a.maturity, a.authority, a.exclude_from_pooling) for a in spec.assessments}
    pairs = delivered_pairs(ev, eligible_only=True)
    metrics: dict[tuple[str, str], PairMetric] = {}
    for a, s in pairs:
        val, inc = unit_economics(spec, ev, a)
        metrics[(a, s)] = pair_metrics(ev, a, s, assessments=assess, unit_value=val, incentive=inc)

    gate_log, blocked, rows, applied_caps, cands = [], [], [], [], []
    hold_all = False
    for o in spec.obligations:
        if o.materiality == "material" and o.resolution in BLOCKING:
            tgt = _expand(ev, o.affects, pairs) if o.affects else None
            blocked.append({"obligation": o.id, "resolution": o.resolution, "reason": o.reason,
                            "blocks": "all" if tgt is None else [list(p) for p in tgt]})
            hold_all |= tgt is None
    blocked_pairs = {tuple(p) for b in blocked if b["blocks"] != "all" for p in b["blocks"]}
    prohibited = {}
    for p in spec.prohibitions:
        for k in _expand(ev, p.selector, pairs):
            prohibited[k] = p.id
    request_gate_default = not any(r.replaces_request_default for r in spec.rate_constraints)
    per_place_rates = [(r.operator, F(r.limit_pct), _expand(ev, r.selector, pairs), r.id)
                       for r in spec.rate_constraints if r.aggregation == "per_placement"]

    for (a, s) in (pairs if spec.mode != "bookings_only" else []):
        m, scope, why = metrics[(a, s)], ev.scopes[s], []
        if m.primary_status != "confirmed" or not m.outcomes:
            why.append(f"primary {m.primary_status} (outcomes={m.outcomes})")
        if request_gate_default and m.meets_limit is not True:
            why.append(f"secondary {m.secondary_status} meets_limit={m.meets_limit}")
        for op, lim, sel, rid in per_place_rates:
            if (a, s) in sel and not (m.secondary_status == "confirmed" and m.secondary_pct is not None and compare(m.secondary_pct, op, lim)):
                why.append(f"rate gate {rid} not met")
        for me in spec.min_evidence:
            if (a, s) in _expand(ev, me.selector, pairs) and a not in me.exempt_ad_ids:
                if m.primary_status != "confirmed" or (m.outcomes or 0) < me.min_confirmed_outcomes:
                    why.append(f"min evidence {me.id}: {m.outcomes} < {me.min_confirmed_outcomes}")
        if (a, s) in prohibited:
            why.append(f"prohibited by {prohibited[(a, s)]}")
        if (a, s) in blocked_pairs:
            why.append("blocked by unresolved obligation")
        cap_rows = [l for l in ev.ad_limits if l["scope_id"] == s and l["ad_id"] == a]
        lim = effective_limit(cap_rows, as_of)
        ub = None
        if lim is not None:
            if lim["remaining_capacity"] == 0:
                why.append(f"zero remaining capacity {lim['limit_id']}")
            ub = F(lim["max_spend_usd"]) if lim["max_spend_usd"] is not None else None
            applied_caps.append({"pair": [a, s], "limit_id": lim["limit_id"], "max_spend_usd": lim["max_spend_usd"]})
            if lim["remaining_capacity"] not in (None, 0):
                applied_caps[-1]["capacity_units_unconverted"] = lim["remaining_capacity"]
        if scope["max_spend_usd"] is not None and F(scope["max_spend_usd"]) == 0:
            why.append("scope cap $0")
        fundable = not why
        gate_log.append({"pair": [a, s], "fundable": fundable, "why": why})
        if not fundable:
            continue
        val, inc = unit_economics(spec, ev, a)
        net = ((val - inc) * m.outcomes / m.spend - 1) if val is not None else None
        cands.append(Candidate(f"x:{a}:{s}", a, s, "divisible", ub, Fraction(m.outcomes) / m.spend, net,
                               Fraction(m.numerator, 1) / m.spend if m.numerator is not None else None,
                               Fraction(m.denominator, 1) / m.spend if m.denominator is not None else None,
                               market=s))

    for b in spec.bookings:
        m = metrics.get((b.ad_id, b.scope_id)) or pair_metrics(ev, b.ad_id, b.scope_id, assessments=assess)
        price, why = F(b.price_usd), []
        if b.projection == "signed_counts":
            proj, num, den = b.signed_outcomes, b.signed_numerator, b.signed_denominator
            if proj is None:
                why.append("signed projection missing")
        else:
            if m.primary_status != "confirmed" or not m.spend:
                why.append(f"historical primary {m.primary_status}")
                proj = num = den = None
            else:
                proj = (price * m.outcomes / m.spend).__floor__()
                num = price * m.numerator / m.spend if m.numerator is not None else None
                den = price * m.denominator / m.spend if m.denominator is not None else None
        if (b.ad_id, b.scope_id) in prohibited:
            why.append(f"prohibited by {prohibited[(b.ad_id, b.scope_id)]}")
        if (b.ad_id, b.scope_id) in blocked_pairs:
            why.append("blocked by unresolved obligation")
        if request_gate_default and m.meets_limit is not True:
            why.append(f"secondary {m.secondary_status} meets_limit={m.meets_limit}")
        for me in spec.min_evidence:
            if (b.ad_id, b.scope_id) in _expand(ev, me.selector, pairs) and b.ad_id not in me.exempt_ad_ids and (m.outcomes or 0) < me.min_confirmed_outcomes:
                why.append(f"min evidence {me.id}")
        val, inc = unit_economics(spec, ev, b.ad_id)
        net = (val - inc) * proj - price if (val is not None and proj is not None) else None
        gate_log.append({"option": b.id, "fundable": not why, "why": why, "projected_outcomes": proj,
                         "projected_net": None if net is None else str(net)})
        if not why:
            cands.append(Candidate(f"y:{b.id}", b.ad_id, b.scope_id, "booking", price, Fraction(0), None,
                                   booking_outcomes=proj, booking_net=net, booking_num=num, booking_den=den, market=b.scope_id))

    var = {c.var_id: c for c in cands}
    spend = lambda c: (c.ub_usd if c.kind == "booking" else Fraction(1))  # coefficient of a variable in USD rows
    rows.append(LinearRow("budget", {c.var_id: spend(c) for c in cands}, "<=", budget, f"request:{req.case_id}.budget_usd"))
    for c in cands:
        if c.kind == "divisible" and c.ub_usd is not None:
            rows.append(LinearRow(f"adlimit:{c.ad_id}:{c.scope_id}", {c.var_id: Fraction(1)}, "<=", c.ub_usd, "ad_limits"))
    for sid, sc in ev.scopes.items():
        members = [c for c in cands if c.scope_id == sid]
        if members and sc["max_spend_usd"] is not None:
            rows.append(LinearRow(f"scopecap:{sid}", {c.var_id: spend(c) for c in members}, "<=", F(sc["max_spend_usd"]), sid))
    cap_log: list[dict] = []
    for cap in _select_cap_versions(spec.spend_caps, as_of, cap_log):
        sel = set(_expand(ev, cap.selector, pairs + [(b.ad_id, b.scope_id) for b in spec.bookings]))
        members = [c for c in cands if (c.ad_id, c.scope_id) in sel]
        if cap.aggregation == "sum":
            rows.append(LinearRow(f"cap:{cap.id}", {c.var_id: spend(c) for c in members}, "<=", F(cap.bound_usd), cap.id))
        else:
            for c in members:
                rows.append(LinearRow(f"cap:{cap.id}:{c.var_id}", {c.var_id: spend(c)}, "<=", F(cap.bound_usd), cap.id))
    applied_caps += cap_log
    for r in spec.rate_constraints:
        if r.aggregation == "per_placement":
            continue
        sel = set(_expand(ev, r.selector, pairs + [(b.ad_id, b.scope_id) for b in spec.bookings]))
        groups = {"all": [c for c in cands if (c.ad_id, c.scope_id) in sel]} if r.aggregation == "portfolio" else {}
        if r.aggregation == "per_market":
            for c in cands:
                if (c.ad_id, c.scope_id) in sel:
                    groups.setdefault(c.market, []).append(c)
        L = F(r.limit_pct) / 100
        for g, members in groups.items():
            coeffs = {}
            for c in members:
                n_, d_ = (c.num_per_usd, c.den_per_usd) if c.kind == "divisible" else (c.booking_num, c.booking_den)
                if n_ is None or d_ is None:
                    blocked.append({"constraint": r.id, "resolution": "missing_evidence", "blocks": [[c.ad_id, c.scope_id]]})
                    rows.append(LinearRow(f"block:{r.id}:{c.var_id}", {c.var_id: Fraction(1)}, "<=", Fraction(0), r.id))
                    continue
                # <=: num - L*den <= 0 ; >=: num - L*den >= 0
                coeffs[c.var_id] = n_ - L * d_
            if coeffs:
                rows.append(LinearRow(f"rate:{r.id}:{g}", coeffs, r.operator, Fraction(0), r.id))
    for g in spec.exclusive_groups:
        members = {f"y:{o}" for o in g.option_ids} & set(var)
        if members:
            rows.append(LinearRow(f"excl:{g.id}:max", {v: Fraction(1) for v in members}, "<=", Fraction(g.max_select), g.id))
            if g.min_select:
                rows.append(LinearRow(f"excl:{g.id}:min", {v: Fraction(1) for v in members}, ">=", Fraction(g.min_select), g.id))
    if hold_all:
        rows.append(LinearRow("hold:unresolved", {c.var_id: Fraction(1) for c in cands}, "<=", Fraction(0), "unresolved_obligation"))
    return CompiledModel(req.case_id, req.objective, spec.objective.ordering, budget, cands, rows, gate_log, blocked,
                         applied_caps, metrics, list(spec.assumptions), hold_all)
