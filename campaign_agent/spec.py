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

from campaign_agent.contracts import SPEC_VERSION, SourceRef, ValidationResult
from campaign_agent.evidence import CaseEvidence
from campaign_agent.metrics import Assessment, F, PairMetric, compare, delivered_pairs, pair_metrics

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


class BookingComponent(_M):
    """One placement inside an indivisible option (decision-spec/1.1)."""
    ad_id: str
    scope_id: str
    spend_usd: str
    signed_outcomes: Optional[int] = None
    signed_numerator: Optional[int] = None        # reviewed-cohort secondary counts for this component
    signed_denominator: Optional[int] = None


class BookingOption(_M):
    """Indivisible option. Single-placement form (ad_id/scope_id/price_usd) or a component vector
    (`components`, decision-spec/1.1). `overlaps_with` lists options that cannot be bought together with it."""
    id: str
    ad_id: Optional[str] = None
    scope_id: Optional[str] = None
    price_usd: str
    projection: Literal["floor_hist_rate", "signed_counts"] = "floor_hist_rate"
    signed_outcomes: Optional[int] = None
    signed_numerator: Optional[int] = None
    signed_denominator: Optional[int] = None
    components: list[BookingComponent] = []
    overlaps_with: list[str] = []
    sources: list[SourceRef] = Field(min_length=1)

    def parts(self) -> list[BookingComponent]:
        if self.components:
            return self.components
        return [BookingComponent(ad_id=self.ad_id or "", scope_id=self.scope_id or "", spend_usd=self.price_usd,
                                 signed_outcomes=self.signed_outcomes, signed_numerator=self.signed_numerator,
                                 signed_denominator=self.signed_denominator)]


class CapacityLimit(_M):
    """Explicit unit capacity with an evidence-established conversion (decision-spec/1.1). Only
    `qualifying_outcomes` units are lowered (via the pair's historical outcomes per USD); other units are
    recorded and block nothing unless an obligation says so."""
    id: str
    selector: Selector
    units: Literal["qualifying_outcomes", "funnel_events", "reviewed_units", "other"]
    capacity: int = Field(ge=0)
    sources: list[SourceRef] = Field(min_length=1)


class ExclusiveGroup(_M):
    id: str
    option_ids: list[str]
    max_select: int = 1
    min_select: int = 0
    sources: list[SourceRef] = Field(min_length=1)


CONTROL_CUE = re.compile(r"controls?\b|controlling|signed|replac|supersed|authoritative|final(?:ized)? (?:report|audit|count|review)|settled", re.I)
EXCLUDE_CUE = re.compile(r"invalid|refill|leak|contaminat|duplicate|overlap|exclud(?:e|ed|es|ing)\b|not comparable|incompatible|placeholder|retired|void|withdrawn|ineligible|"
                         r"not part|different (?:cohort|audience|window|population)|planning attribution|re-?assign", re.I)
LATEST_ONLY = re.compile(r"\b(?:use|take|rely on|follow)\b[^.?!]{0,40}\blatest\b|\blatest\b[^.?!]{0,30}\b(?:published|snapshot|audit|report)\b[^.?!]{0,40}\b(?:controls?|governs?|decides?)\b", re.I)
SUPERSESSION_CUE = re.compile(r"supersed|replac|placeholder|retired|withdrawn|void|invalid|not (?:approved|valid)|correct(?:ed|ion)|restat", re.I)


class EvidenceAssessment(_M):
    record_id: str
    maturity: Optional[Literal["final", "partial_window", "provisional", "incomplete_cohort"]] = None
    authority: Optional[Literal["controlling", "superseded", "not_authoritative"]] = None
    exclude_from_pooling: bool = False
    # A pending secondary report whose cohort is partly adjudicated: the source states how many of the fixed
    # cohort already count and how many are unresolved (each adds at most one). Gives a worst-case bound only;
    # the report itself stays pending.
    known_numerator: Optional[int] = None
    max_additional: Optional[int] = None
    reason: str
    sources: list[SourceRef] = Field(min_length=1)


class ExperimentRequest(_M):
    arms: int = 2
    per_arm_usd: Optional[str] = None
    one_time_fees_usd: Optional[str] = None
    result_date: Optional[str] = None
    delivery_days: Optional[int] = None           # explicit full delivery days (else derived from units/rate)
    reporting_days: Optional[int] = None          # full review/reporting days after delivery
    slot_scope_id: Optional[str] = None
    # decision-spec/1.1 feasibility inputs (all optional; only what the evidence states)
    earliest_start_date: Optional[str] = None     # slot opening / clearance date (start = max(as_of, this))
    min_units_per_arm: Optional[int] = None       # distinct eligible recipients required per arm
    available_units_per_arm: Optional[int] = None
    assignments_per_arm_per_day: Optional[int] = None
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
    capacity_limits: list[CapacityLimit] = []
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


NUMBER_WORDS = {w: Fraction(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
NUMWORD = re.compile(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", re.I)


def _nums(s: str) -> set[Fraction]:
    """Numbers stated in text: digits and spelled-out counts ("two days")."""
    return {F(m.replace(",", "")) for m in NUM.findall(s)} | {NUMBER_WORDS[w.lower()] for w in NUMWORD.findall(s)}


COHORT_WORDS = re.compile(r"adjudicat|unresolved|cohort|denominator|reviewed", re.I)


def cohort_text(question: str, quotes: list[str]) -> str:
    """Only the sentences that talk about the cohort, and only if a cited quote lies inside one of them. Numbers from unrelated
    sentences never count. (Mirrored in evaluator/decisions.py.)"""
    sents = [s for s in re.split(r"(?<=[.!?])\s+", question) if COHORT_WORDS.search(s)]
    return " ".join(sents) if any(_norm(q) in _norm(s) or _norm(s) in _norm(q) for q in quotes for s in sents) else ""


def count_bound_problem(known: int, extra: int, den: int, operator: str, text: str) -> Optional[str]:
    """Why a stated pending-cohort bound cannot be trusted, or None. The request text must state the structure itself:
    adjudicated members, `extra` unresolved members and the fixed denominator (adjudicated + unresolved = denominator),
    and the count already found. Mirrored independently in evaluator/decisions.py."""
    if operator != "<=":
        return "a pending-cohort bound is used only for a ceiling limit"
    if known < 0 or extra < 1 or known + extra > den:
        return "counts must be non-negative, at least one unresolved member, and fit the cohort"
    nums = {int(n) for n in _nums(text) if n.denominator == 1}
    zero_literal = bool(re.search(r"(?<![\w.])0(?![\w.])|\bzero\b", text, re.I))
    if den not in nums or extra not in nums:
        return f"denominator {den} and unresolved count {extra} must both be stated in the quoted request text"
    if not any(n + extra == den and n >= known for n in nums):
        return "the quoted text must state an adjudicated count that, with the unresolved count, equals the denominator"
    if known not in nums and not (known == 0 and zero_literal):
        return f"the count already found ({known}) is not stated in the quoted request text"
    return None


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
             + [("capacity", c.id, c.sources, c) for c in spec.capacity_limits]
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
        for fname in ("bound_usd", "amount_usd", "price_usd", "limit_pct", "per_arm_usd", "one_time_fees_usd", "min_confirmed_outcomes",
                      "min_units_per_arm", "available_units_per_arm", "assignments_per_arm_per_day", "delivery_days", "reporting_days"):
            v = getattr(obj, fname, None)
            if v is None or (fname == "min_confirmed_outcomes" and v == 0):
                continue
            if fname == "price_usd" and getattr(obj, "components", None):
                continue   # bundle price = sum of stated components (each component verified below, sum checked)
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
        for fname in ("published_on", "effective_on", "result_date", "earliest_start_date"):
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
    reports = {r["report_id"]: (r, "outcome", r["event"]) for r in ev.outcome_reports} | \
              {r["report_id"]: (r, "secondary", r["metric"]) for r in ev.secondary_reports}
    for a in spec.assessments:
        if a.authority in ("superseded", "not_authoritative") and a.record_id in reports:
            rec, kind, series = reports[a.record_id]
            pool = ev.outcome_reports if kind == "outcome" else ev.secondary_reports
            col = "event" if kind == "outcome" else "metric"
            others = [r for r in pool if r["delivery_id"] == rec["delivery_id"] and r[col] == series and r["report_id"] != a.record_id]
            if not others:   # rejecting the only report would turn "pending" into "unavailable"
                res(f"fidelity.assessment.{a.record_id}", "high", False,
                    f"{a.authority} on {a.record_id} but no other visible report in its series; use maturity, not authority")
            elif rec["reported_on"] >= max(r["reported_on"] for r in others):   # discarding the NEWEST report is how a pending value gets ignored
                cited = " ".join([r.quote or "" for r in a.sources] + [str(rec.get("measurement_definition") or "")])   # never the model's own reason
                if not SUPERSESSION_CUE.search(cited):
                    res(f"fidelity.assessment.{a.record_id}", "high", False,
                        f"{a.authority} on {a.record_id}, the latest report of its series, without a cited reason it was replaced, withdrawn or a placeholder. "
                        "A pending latest report is not discarded: the pair stays pending and is deferred or gated as the request says")
    delivery_ids = {d["delivery_id"] for d in ev.deliveries.values()}
    for a in spec.assessments:
        quoted = " ".join(r.quote or "" for r in a.sources)
        rec_row = reports.get(a.record_id)
        own_delivery = rec_row[0]["delivery_id"] if rec_row else (a.record_id if a.record_id in delivery_ids else None)
        foreign = [r.source_id for r in a.sources if r.source_type == "record" and r.source_id in reports
                   and own_delivery and reports[r.source_id][0]["delivery_id"] != own_delivery]
        if foreign and (a.authority or a.exclude_from_pooling):
            res(f"fidelity.assessment.{a.record_id}", "high", False,
                f"authority or exclusion cites a report of another delivery ({foreign[0]}); cite the record's own series")
        if rec_row and a.authority == "controlling" and LATEST_ONLY.search(ev.request.question) \
                and any(r["delivery_id"] == rec_row[0]["delivery_id"] and r["reported_on"] > rec_row[0]["reported_on"]
                        for r in (ev.outcome_reports if rec_row[1] == "outcome" else ev.secondary_reports)
                        if r["report_id"] != a.record_id and r[("event" if rec_row[1] == "outcome" else "metric")] == rec_row[2]):
            res(f"fidelity.assessment.{a.record_id}", "high", False, "the request directs the latest report; an older report cannot be marked controlling")
        if rec_row and (a.authority == "controlling" or a.maturity == "final"):
            rec, kind, series = rec_row
            pool = ev.outcome_reports if kind == "outcome" else ev.secondary_reports
            col = "event" if kind == "outcome" else "metric"
            newer = [r for r in pool if r["delivery_id"] == rec["delivery_id"] and r[col] == series and r["reported_on"] > rec["reported_on"]]
            if newer and not CONTROL_CUE.search(quoted + " " + str(rec.get("measurement_definition") or "")):
                res(f"fidelity.assessment.{a.record_id}", "high", False,
                    f"{a.record_id} is marked {a.authority or a.maturity} although a newer report exists; the cited text must say it controls, replaces or settles the series")
        if a.exclude_from_pooling and a.record_id in delivery_ids and not EXCLUDE_CUE.search(quoted):
            res(f"fidelity.assessment.{a.record_id}", "high", False,
                "excluding a delivery needs cited text that says why it is invalid, overlapping, a placeholder or not comparable")
    for a in spec.assessments:
        if a.known_numerator is None and a.max_additional is None:
            continue
        rec = next((r for r in ev.secondary_reports if r["report_id"] == a.record_id), None)
        req_text = cohort_text(ev.request.question, [r.quote for r in a.sources if r.source_type == "request" and r.source_id == ev.request.case_id and r.quote])
        bad = ("known_numerator and max_additional must both be given" if (a.known_numerator is None) != (a.max_additional is None)
               else "a count bound applies only to a visible secondary report" if rec is None
               else "a count bound applies only to a genuinely pending report (no numerator, a settlement date, a fixed denominator)"
               if rec["numerator"] is not None or not rec["denominator"] or not rec["settles_on"]
               else count_bound_problem(a.known_numerator, a.max_additional, rec["denominator"], ev.request.secondary_operator, req_text))
        if bad:
            res(f"fidelity.bound.{a.record_id}", "high", False, bad)
    opt_ids = {b.id for b in spec.bookings}
    for b in spec.bookings:
        parts = b.parts()
        if any(c.ad_id not in client_ads or c.scope_id not in scopes or ev.scopes[c.scope_id]["eligible"] != 1 for c in parts):
            res(f"selector.booking.{b.id}", "critical", False, "every booking component must target a client ad in an eligible case scope")
        try:
            tot = sum((F(c.spend_usd) for c in parts), Fraction(0))
            if tot != F(b.price_usd):
                res(f"type.booking.{b.id}.components", "critical", False, f"component spend {tot} != price {b.price_usd}")
        except (ValueError, ZeroDivisionError):
            res(f"type.booking.{b.id}.components", "critical", False, "non-numeric component spend")
        if b.components:
            q = _quotes(b.sources) + " " + " ".join(source_text(ev, r, media_obs) or "" for r in b.sources if not r.quote)
            stated = _nums(q)
            for c in parts:
                for v in (c.spend_usd, c.signed_outcomes, c.signed_numerator, c.signed_denominator):
                    if v is not None and F(v) not in stated:
                        res(f"fidelity.booking.{b.id}.components", "high", False, f"component value {v} not stated in cited text")
        if set(b.overlaps_with) - opt_ids:
            res(f"selector.booking.{b.id}.overlaps", "critical", False, "overlaps_with names unknown options")
        if b.projection == "signed_counts" and any(c.signed_outcomes is None for c in parts) and b.signed_outcomes is None:
            res(f"type.booking.{b.id}.signed", "critical", False, "signed_counts projection without signed outcomes")
    for cl in spec.capacity_limits:
        bad = [a for a in (cl.selector.ad_ids or []) if a not in client_ads] + [x for x in (cl.selector.scope_ids or []) if x not in scopes]
        if bad:
            res(f"selector.capacity.{cl.id}", "critical", False, f"unknown ids {bad}")
        if F(cl.capacity) not in _nums(_quotes(cl.sources)):
            res(f"fidelity.capacity.{cl.id}.capacity", "high", False, "capacity not stated in cited text")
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
                                                "ineligible/...). A descriptive phrase or a media observation is not a ban by itself; add a source quoting the requirement it enforces, or remove the prohibition."))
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
# cues for commercial / test-feasibility clauses in limit notes (counted words included: "two days", "once")
_NUMWORD = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fourteen)"
NOTE_CUE_PATTERNS = {
    "amount": CUE_PATTERNS["amount"],
    "date": DATE,
    "duration": re.compile(r"\b" + _NUMWORD + r" (?:full )?(?:\w+ )?days?\b", re.I),
    "per_unit": re.compile(r"\b" + _NUMWORD + r" (?:distinct |unique |eligible )*(?:[\w-]+ )?(?:per arm|per day|each arm|per arm each day)\b", re.I),
    "fee": re.compile(r"\b(?:setup|one-time|once|fee)\b", re.I),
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
    # limit notes in force at the cutoff carry commercial and test-feasibility terms (price, setup, durations, rates)
    for sid, aid in sorted({(l["scope_id"], l["ad_id"]) for l in ev.ad_limits}):
        cur = effective_limit([l for l in ev.ad_limits if (l["scope_id"], l["ad_id"]) == (sid, aid)], ev.as_of)
        if cur is None:
            continue
        for kind, pat in NOTE_CUE_PATTERNS.items():
            for m in pat.finditer(cur["reason"] or ""):
                txt = m.group(0)
                if kind == "amount" and cur["max_spend_usd"] is not None and F(txt.lstrip("$").replace(",", "")) == F(cur["max_spend_usd"]):
                    continue   # the dollar cap itself is already a typed DB column
                if _norm(txt) not in cited and not any(g["text"] == txt and g.get("source") == cur["limit_id"] for g in gaps):
                    gaps.append({"kind": "note_" + kind, "text": txt, "start": m.start(), "source": cur["limit_id"]})
    return gaps


def uncovered_caps(spec: DecisionSpec, ev: CaseEvidence) -> list[dict]:
    """Dollar amounts the request states for a cap or ceiling that neither a typed spend cap, a cited quote nor a database
    limit in force accounts for. A hard constraint that never reached the spec must hold the plan, not pass as a warning."""
    budget = F(ev.request.budget_usd)
    known = {F(c.bound_usd) for c in spec.spend_caps}
    known |= {F(s["max_spend_usd"]) for s in ev.scopes.values() if s["max_spend_usd"] is not None}
    known |= {F(l["max_spend_usd"]) for l in ev.ad_limits if l["max_spend_usd"] is not None}
    sents = [m.group(0) for m in re.finditer(r"[^.!?]*\b(?:cap|ceiling|at most|no more than|not to exceed)\b[^.!?]*", ev.request.question, re.I)]
    dates = [max(DATE.findall(s), default=None) for s in sents]
    newest = max((d for d in dates if d), default=None)
    out = []
    for s, d in zip(sents, dates):
        if d and newest and d < newest:
            continue   # an older dated version of a cap the request itself replaces: history, not a current constraint
        for a in re.finditer(r"\$(\d[\d,]*(?:\.\d+)?)", s):
            v = F(a.group(1).replace(",", ""))
            if v != budget and v not in known:   # a quote is not enforcement: only a typed cap or a database limit counts
                out.append({"amount": a.group(0), "sentence": s.strip()})
    return out


def _all_refs(spec: DecisionSpec) -> list[SourceRef]:
    refs: list[SourceRef] = list(spec.objective.sources)
    for coll in (spec.obligations, spec.spend_caps, spec.prohibitions, spec.min_evidence, spec.rate_constraints, spec.terms,
                 spec.bookings, spec.exclusive_groups, spec.assessments, spec.deliverables, spec.capacity_limits):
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
    components: list[dict] = field(default_factory=list)   # booking: [{ad_id, scope_id, spend, outcomes, num, den}]
    option_id: Optional[str] = None

    def parts(self) -> list[dict]:
        """Uniform view: per-placement contributions per unit of the variable (USD for divisible, 1 for booking)."""
        if self.kind == "booking":
            return self.components or [{"ad_id": self.ad_id, "scope_id": self.scope_id, "spend": self.ub_usd,
                                        "outcomes": self.booking_outcomes, "num": self.booking_num, "den": self.booking_den}]
        return [{"ad_id": self.ad_id, "scope_id": self.scope_id, "spend": Fraction(1), "outcomes": self.outcomes_per_usd,
                 "num": self.num_per_usd, "den": self.den_per_usd}]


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
    capacity_receipts: list[dict] = field(default_factory=list)


def effective_limit(rows: list[dict], as_of: str) -> Optional[dict]:
    """A1: latest version published and effective by the cutoff (visible rows only reach here)."""
    cur = [r for r in rows if r["reported_on"] <= as_of and r["effective_on"] <= as_of]
    return max(cur, key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"])) if cur else None


def _select_cap_versions(caps: list[SpendCap], as_of: str, log: list[dict]) -> list[SpendCap]:
    chosen = []
    for g in sorted({c.group for c in caps}):
        vs = [c for c in caps if c.group == g]
        active = [c for c in vs if c.approval == "approved" and (c.published_on or "0000") <= as_of
                  and (c.effective_on or c.published_on or "0000") <= as_of]
        when = {c.id: (c.effective_on or c.published_on or "") for c in vs}
        # a link counts only if it names an earlier version of the same cap; self-links and cycles remove nothing
        superseded = {s for c in active for s in c.supersedes if s != c.id and s in when and when[s] < when[c.id]}
        live = [c for c in active if c.id not in superseded]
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


def normalize_spec(spec: DecisionSpec, ev: CaseEvidence) -> DecisionSpec:
    """Policy O1: count and net objectives optimize the stated criterion first. The recorded spec must state the
    ordering the solver actually uses (the field is only a choice for cost_per_outcome)."""
    if ev.request.objective != "cost_per_outcome" and spec.objective.ordering != "primary_first":
        return spec.model_copy(update={
            "objective": spec.objective.model_copy(update={"ordering": "primary_first",
                                                           "rationale": f"policy O1: {ev.request.objective} is optimized first"}),
            "assumptions": spec.assumptions + [f"objective ordering normalized to primary_first for {ev.request.objective} (policy O1)"]})
    return spec


def compile_spec(spec: DecisionSpec, ev: CaseEvidence) -> CompiledModel:
    req, as_of = ev.request, ev.as_of
    budget = F(req.budget_usd)
    assess = {a.record_id: Assessment(a.record_id, a.maturity, a.authority, a.exclude_from_pooling, a.known_numerator, a.max_additional)
              for a in spec.assessments}
    pairs = delivered_pairs(ev, eligible_only=True)
    metrics: dict[tuple[str, str], PairMetric] = {}
    for a, s in pairs:
        val, inc = unit_economics(spec, ev, a)
        metrics[(a, s)] = pair_metrics(ev, a, s, assessments=assess, unit_value=val, incentive=inc)

    gate_log, blocked, rows, applied_caps, cands, capacity_receipts = [], [], [], [], [], []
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
    replaced = set()   # pairs whose governing rate rule replaces the request's own limit; elsewhere the request gate still applies
    for r in spec.rate_constraints:
        if r.replaces_request_default:
            replaced |= set(_expand(ev, r.selector, pairs + [(p.ad_id, p.scope_id) for b in spec.bookings for p in b.parts()]))
    per_place_rates = [(r.operator, F(r.limit_pct), _expand(ev, r.selector, pairs + [(p.ad_id, p.scope_id) for b in spec.bookings for p in b.parts()]), r.id, r.basis)
                       for r in spec.rate_constraints if r.aggregation == "per_placement"]

    for (a, s) in (pairs if spec.mode != "bookings_only" else []):
        m, scope, why = metrics[(a, s)], ev.scopes[s], []
        if m.primary_status != "confirmed" or not m.outcomes:
            why.append(f"primary {m.primary_status} (outcomes={m.outcomes})")
        if (a, s) not in replaced and not m.clears_secondary:
            why.append(f"secondary {m.secondary_status} meets_limit={m.meets_limit}")
        for op, lim, sel, rid, _basis in per_place_rates:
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
        price, why, comps = F(b.price_usd), [], []
        for part in b.parts():
            pa, ps_ = part.ad_id, part.scope_id
            m = metrics.get((pa, ps_)) or pair_metrics(ev, pa, ps_, assessments=assess)
            sp = F(part.spend_usd)
            if b.projection == "signed_counts":
                proj = part.signed_outcomes if b.components else b.signed_outcomes
                num = part.signed_numerator if b.components else b.signed_numerator
                den = part.signed_denominator if b.components else b.signed_denominator
                if proj is None:
                    why.append(f"signed projection missing for {pa}/{ps_}")
            elif m.primary_status != "confirmed" or not m.spend:
                why.append(f"historical primary {m.primary_status} for {pa}/{ps_}")
                proj = num = den = None
            else:
                proj = (sp * m.outcomes / m.spend).__floor__()
                num = sp * m.numerator / m.spend if m.numerator is not None else None
                den = sp * m.denominator / m.spend if m.denominator is not None else None
            if (pa, ps_) in prohibited:
                why.append(f"prohibited by {prohibited[(pa, ps_)]}")
            if (pa, ps_) in blocked_pairs:
                why.append(f"{pa}/{ps_} blocked by unresolved obligation")
            if (pa, ps_) not in replaced and not m.clears_secondary:
                why.append(f"{pa}/{ps_} secondary {m.secondary_status} meets_limit={m.meets_limit}")
            part_lim = effective_limit([l for l in ev.ad_limits if l["scope_id"] == ps_ and l["ad_id"] == pa], as_of)
            if part_lim is not None and part_lim["remaining_capacity"] == 0:   # same hold a divisible placement gets
                why.append(f"{pa}/{ps_} zero remaining capacity {part_lim['limit_id']}")
            for op, lim, sel, rid, basis in per_place_rates:
                if (pa, ps_) not in sel:
                    continue
                if basis == "projected":
                    ok = num is not None and den is not None and F(den) > 0 and compare(Fraction(F(num) * 100) / F(den), op, lim)
                else:
                    ok = m.secondary_status == "confirmed" and m.secondary_pct is not None and compare(m.secondary_pct, op, lim)
                if not ok:
                    why.append(f"{pa}/{ps_} rate gate {rid} not met or unverifiable")
            for me in spec.min_evidence:
                if (pa, ps_) in _expand(ev, me.selector, pairs) and pa not in me.exempt_ad_ids and (m.outcomes or 0) < me.min_confirmed_outcomes:
                    why.append(f"min evidence {me.id} for {pa}/{ps_}")
            val, inc = unit_economics(spec, ev, pa)
            comps.append({"ad_id": pa, "scope_id": ps_, "spend": sp, "outcomes": proj, "num": num, "den": den,
                          "net": (val - inc) * proj - sp if (val is not None and proj is not None) else None})
        proj_total = None if any(c["outcomes"] is None for c in comps) else sum(c["outcomes"] for c in comps)
        net = None if any(c["net"] is None for c in comps) else sum((c["net"] for c in comps), Fraction(0))
        nsum = None if any(c["num"] is None for c in comps) else sum((F(c["num"]) for c in comps), Fraction(0))
        dsum = None if any(c["den"] is None for c in comps) else sum((F(c["den"]) for c in comps), Fraction(0))
        gate_log.append({"option": b.id, "fundable": not why, "why": why, "projected_outcomes": proj_total,
                         "projected_net": None if net is None else str(net),
                         "components": [{k: (str(v) if isinstance(v, Fraction) else v) for k, v in c.items()} for c in comps]})
        if not why:
            cands.append(Candidate(f"y:{b.id}", comps[0]["ad_id"], comps[0]["scope_id"], "booking", price, Fraction(0), None,
                                   booking_outcomes=proj_total, booking_net=net, booking_num=nsum, booking_den=dsum,
                                   market=comps[0]["scope_id"], components=comps, option_id=b.id))

    var = {c.var_id: c for c in cands}
    pair_pool = pairs + [(p.ad_id, p.scope_id) for b in spec.bookings for p in b.parts()]

    def contrib(c: Candidate, pred) -> Fraction:
        return sum((F(p["spend"]) for p in c.parts() if pred(p["ad_id"], p["scope_id"])), Fraction(0))

    def add_row(row_id, pred, rhs, origin):
        coeffs = {c.var_id: contrib(c, pred) for c in cands}
        coeffs = {k: v for k, v in coeffs.items() if v}
        if coeffs:
            rows.append(LinearRow(row_id, coeffs, "<=", rhs, origin))

    rows.append(LinearRow("budget", {c.var_id: contrib(c, lambda a, s: True) for c in cands}, "<=", budget, f"request:{req.case_id}.budget_usd"))
    for (a, s) in sorted({(p["ad_id"], p["scope_id"]) for c in cands for p in c.parts()}):
        lim = effective_limit([l for l in ev.ad_limits if l["scope_id"] == s and l["ad_id"] == a], as_of)
        if lim is not None and lim["max_spend_usd"] is not None:
            add_row(f"adlimit:{a}:{s}", lambda x, y, a=a, s=s: (x, y) == (a, s), F(lim["max_spend_usd"]), lim["limit_id"])
        if lim is not None and lim["remaining_capacity"] not in (None, 0):
            model_receipt = {"limit_id": lim["limit_id"], "pair": [a, s], "remaining_capacity": lim["remaining_capacity"],
                             "dollar_cap_applied": lim["max_spend_usd"], "status": "unconverted",
                             "why": "no unit or unit-to-spend conversion is established by the evidence; the signed dollar cap governs"}
            if model_receipt not in capacity_receipts:
                capacity_receipts.append(model_receipt)
    for sid, sc in ev.scopes.items():
        if sc["max_spend_usd"] is not None:
            add_row(f"scopecap:{sid}", lambda x, y, sid=sid: y == sid, F(sc["max_spend_usd"]), sid)
    cap_log: list[dict] = []
    for cap in _select_cap_versions(spec.spend_caps, as_of, cap_log):
        sel = set(_expand(ev, cap.selector, pair_pool))
        if cap.aggregation == "sum":
            add_row(f"cap:{cap.id}", lambda x, y, sel=sel: (x, y) in sel, F(cap.bound_usd), cap.id)
        else:
            for (a, s) in sorted(sel):
                add_row(f"cap:{cap.id}:{a}:{s}", lambda x, y, a=a, s=s: (x, y) == (a, s), F(cap.bound_usd), cap.id)
    applied_caps += cap_log
    for cl in spec.capacity_limits:
        sel = set(_expand(ev, cl.selector, pair_pool))
        if cl.units != "qualifying_outcomes":
            capacity_receipts.append({"capacity_id": cl.id, "units": cl.units, "capacity": cl.capacity, "status": "unconverted",
                                      "why": "only qualifying-outcome capacities have an evidence-based conversion (historical outcomes per USD)"})
            continue
        coeffs = {}
        for c in cands:
            v = sum((F(p["outcomes"]) for p in c.parts() if (p["ad_id"], p["scope_id"]) in sel and p["outcomes"] is not None), Fraction(0))
            if v:
                coeffs[c.var_id] = v
        if coeffs:
            rows.append(LinearRow(f"capacity:{cl.id}", coeffs, "<=", Fraction(cl.capacity), cl.id))
        capacity_receipts.append({"capacity_id": cl.id, "units": cl.units, "capacity": cl.capacity, "status": "lowered",
                                  "conversion": "historical qualifying outcomes per USD (divisible) / projected outcomes (bookings)"})
    for r in spec.rate_constraints:
        if r.aggregation == "per_placement":
            continue
        sel = set(_expand(ev, r.selector, pair_pool))
        L = F(r.limit_pct) / 100
        groups: dict[str, list] = {}
        for c in cands:
            for p in c.parts():
                if (p["ad_id"], p["scope_id"]) in sel:
                    groups.setdefault("all" if r.aggregation == "portfolio" else p["scope_id"], []).append((c, p))
        for g, members in groups.items():
            coeffs: dict[str, Fraction] = {}
            for c, p in members:
                if p["num"] is None or p["den"] is None or F(p["den"]) <= 0:
                    blocked.append({"constraint": r.id, "resolution": "missing_evidence", "blocks": [[p["ad_id"], p["scope_id"]]]})
                    rows.append(LinearRow(f"block:{r.id}:{c.var_id}", {c.var_id: Fraction(1)}, "<=", Fraction(0), r.id))
                    continue
                # <=: num - L*den <= 0 ; >=: num - L*den >= 0   (actual counts, never averaged percentages)
                coeffs[c.var_id] = coeffs.get(c.var_id, Fraction(0)) + F(p["num"]) - L * F(p["den"])
            if coeffs:
                rows.append(LinearRow(f"rate:{r.id}:{g}", coeffs, r.operator, Fraction(0), r.id))
    for g in spec.exclusive_groups:
        members = {f"y:{o}" for o in g.option_ids} & set(var)
        if members:
            rows.append(LinearRow(f"excl:{g.id}:max", {v: Fraction(1) for v in members}, "<=", Fraction(g.max_select), g.id))
            if g.min_select:
                rows.append(LinearRow(f"excl:{g.id}:min", {v: Fraction(1) for v in members}, ">=", Fraction(g.min_select), g.id))
    overlaps = sorted({tuple(sorted((b.id, o))) for b in spec.bookings for o in b.overlaps_with})
    for x, y in overlaps:   # symmetric: listed on either option
        if f"y:{x}" in var and f"y:{y}" in var:
            rows.append(LinearRow(f"overlap:{x}:{y}", {f"y:{x}": Fraction(1), f"y:{y}": Fraction(1)}, "<=", Fraction(1), f"{x}|{y}"))
    if hold_all:
        rows.append(LinearRow("hold:unresolved", {c.var_id: Fraction(1) for c in cands}, "<=", Fraction(0), "unresolved_obligation"))
    ordering = spec.objective.ordering if req.objective == "cost_per_outcome" else "primary_first"
    return CompiledModel(req.case_id, req.objective, ordering, budget, cands, rows, gate_log, blocked,
                         applied_caps, metrics, list(spec.assumptions), hold_all, capacity_receipts)
