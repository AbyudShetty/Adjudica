from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from itertools import chain
from math import ceil
import re

from .common import Check, check, equal, number
from .decisions import applicable_limits, measurements, select
from .evidence import AD_ID, normalize_quote, source_refs

AMOUNT = r"(\d+(?:\.\d{1,2})?)"
MINIMUM = re.compile(r"(?:at least|minimum of)\s+(\d+)\s+(?:confirmed|settled|qualifying|valid)\s+\w+", re.I)
SHARED = re.compile(r"\b(?:shared|combined) (?:[\w-]+ ){0,3}cap\b", re.I)
AGGREGATE = re.compile(r"account-wide|combined projected .+? counts|portfolio[- ](?:wide|level)", re.I)
LOCAL_RATE = re.compile(r"(\d+(?:\.\d+)?)%\s+[^.]{0,40}\b(?:in every|per) funded market", re.I)
BOOKING = re.compile(r"indivisible|no partial blocks|full-budget alternatives|cannot be prorated", re.I)
ONE = re.compile(r"at most one|only one complete|full-budget alternatives", re.I)
REFILL = re.compile(r"non.random|never used the .*roster|audience expansion|opt-in|overlap|open countertop|unlinked roster", re.I)
CAUSAL = re.compile(r"\b(?:caused|proved|proves|demonstrates that|isolates? (?:the|this)|can attribute|attributable to|drove|led to)\b", re.I)
QUALIFIED = re.compile(r"\b(?:cannot|can't|does not|did not|no evidence|inconclusive|observational|confounded|not isolated|not randomized|untested|unsupported|not supported)\b", re.I)
MONEY_PER = re.compile(r"\$" + AMOUNT + r"\s*(?:/\s*|per\s+)(?:[\w-]+\s+){0,4}(?:order|outcome|unit|workflow|download|claim|purchase|demo|booking|activation|appointment|visit|signup)s?\b", re.I)
PERCENT = re.compile(AMOUNT + r"\s*%")
TIME = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?(?!\d)")
TEST_PRICE = re.compile(r"\$" + AMOUNT + r"(?:\s+(?:of media\s+)?(?:for each|per)\s+(?:test\s+)?arm|-per-arm)\b", re.I)
TEST_FEE = re.compile(
    r"(?:one.time\s+\$" + AMOUNT + r"\s+(?:setup|fee)"
    r"|(?:setup(?: charge| fee)?|one.time fee)\s+(?:is\s+)?\$" + AMOUNT
    + r"|\$" + AMOUNT + r"\s+(?:for (?:the )?)?(?:readout|setup)(?: (?:setup|charge|fee))?\s+once\b)", re.I
)
# Cues for a REQUESTED (future) experiment. A completed/existing test, an "A/B report", a test drive or a test failure are not requests.
_PAST = r"(?:completed|existing|finished|historical|past|prior|recorded)"
EXPERIMENT = re.compile(
    r"\b(?:a/b(?! (?:report|result|readout))|follow.up test|test (?:slot|both arms)|future test|controlled (?:test|comparison)|"
    rf"(?<!for )(?<!for the )(?:a|one|next|an?|the) (?:(?!{_PAST}\b)[a-z-]+ ){{0,3}}(?:test|experiment)\b(?![- ](?:mode|drive|failure))|"
    r"(?:design|plan|propose|recommend|outline)\b[^.?!]{0,40}\b(?:test|experiment)\b)", re.I
)
MEDIA_REQUEST = re.compile(r"timestamp|actual footage|served (?:footage|playback|window)|same master|shoe still|inspect the (?:video|image)", re.I)
REFUSAL = re.compile(r"\b(?:no|not|never|must|only|requires?|required|needs?|outside|excluded?|ineligible|prohibit|closed|pause|reject|clear(?:ed|ance)|reserve|hold|without)\b", re.I)
MONTH = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE_PATTERN = rf"(\d{{4}}-\d{{2}}-\d{{2}}|(?:{MONTH})\s+\d{{1,2}})"


@dataclass(frozen=True)
class Requirements:
    minimum: int | None
    shared: bool
    aggregate: bool
    market_limit: Fraction | None
    booking: bool
    complex_booking: bool
    only_one: bool
    ordering: str | None
    test: bool
    media: bool
    peer: bool
    commercial: bool
    counterfactual: bool


def discover(evidence):
    q = evidence.request["question"]
    notes = " ".join(l["reason"] for l in applicable_limits(evidence).values())
    minimum, market, booking = MINIMUM.search(q), LOCAL_RATE.search(q), BOOKING.search(q)
    return Requirements(
        int(minimum[1]) if minimum else None, bool(SHARED.search(q)), bool(AGGREGATE.search(q)),
        number(market[1]) if market else None, bool(booking),
        bool(booking and re.search(r"\bbundle\b.*\boverlap", q, re.I)), bool(booking and ONE.search(q)),
        "primary_first" if booking or re.search(r"\b(?:minimi[sz]e|lowest pooled)\b[^.]{0,45}\bcost", q, re.I) else None,
        bool(EXPERIMENT.search(q) or TEST_PRICE.search(notes) or TEST_PRICE.search(q)),
        bool(MEDIA_REQUEST.search(q) or re.search(r"footage that actually played|served window", notes, re.I)),
        bool(re.search(r"peer|competitor|benchmark", q, re.I) and evidence.tables["peer_deliveries"]),
        bool(re.search(r"signed.{0,36}contribution|per-order incentive", q, re.I)),
        bool(re.search(r"\b(?:one more|one fewer|if one .{0,35}(?:reversed|removed)|what if|largest number .*tolerate)\b", q, re.I)),
    )


def stated_shared_cap(evidence):
    question = evidence.request["question"]
    clause = re.search(r"(?:shared|combined) cap covers ([^.]+)", question, re.I)
    named = set(AD_ID.findall(clause[1])) if clause else set()
    signed = re.findall(
        r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$" + AMOUNT, question, re.I,
    )
    visible = [entry for entry in signed if entry[0] <= evidence.request["as_of"]]
    if named and visible:
        current, value = max(visible)
        return named, current, number(value)
    return None


def audit_spec(evidence, spec, requirements):
    errors = []
    request = evidence.request
    question = request["question"]
    if requirements.minimum is not None:
        gates = spec.get("min_evidence", [])
        correct = [g for g in gates if g["min_confirmed_outcomes"] == requirements.minimum]
        if not correct:
            errors.append(f"request requires {requirements.minimum} confirmed outcomes; no matching gate")
        elif any(not any(select(g["selector"], key) for g in correct) for key in evidence.placements):
            errors.append("minimum-confirmed gate omits delivered eligible options")
        if any(g.get("exempt_ad_ids") and not g.get("exemption_sources") for g in gates):
            errors.append("minimum-confirmed gate exempts ads without proof sources")
    if requirements.shared:
        caps = [c for c in spec.get("spend_caps", []) if c.get("aggregation", "sum") == "sum"]
        if not caps:
            errors.append("shared spend cap missing from decision specification")
        clause = re.search(r"(?:shared|combined) cap covers ([^.]+)", question, re.I)
        if clause:
            ids = set(AD_ID.findall(clause[1]))
            if ids and not any({
                key[0] for key in evidence.placements if select(cap["selector"], key)
            } == ids for cap in caps):
                errors.append(f"shared cap does not cover exactly the request's named ads {sorted(ids)}")
        signed = stated_shared_cap(evidence)
        if signed:
            ids, current, value = signed
            if not any(equal(c["bound_usd"], value) and c.get("effective_on") == current
                       and c.get("published_on") == current
                       and c.get("approval", "unknown") != "unapproved"
                       and {k[0] for k in evidence.placements if select(c["selector"], k)} == ids for c in caps):
                errors.append(f"current dated shared cap ({value} USD from {current}) is missing or wrong")
    if requirements.aggregate:
        portfolio = [r for r in spec.get("rate_constraints", []) if r["aggregation"] == "portfolio"]
        signed_projection = bool(re.search(r"combined projected", question, re.I))
        if not any(r["operator"] == request["secondary_operator"]
                   and equal(r["limit_pct"], number(request["secondary_limit_pct"]))
                   and r.get("replaces_request_default") and (not signed_projection or r.get("basis") == "projected")
                   and all(select(r.get("selector"), key) for key in evidence.placements) for r in portfolio):
            errors.append("aggregate rate requirement omitted or misrepresented")
    if requirements.market_limit is not None and not any(
        r["aggregation"] == "per_market" and r["operator"] == "<=" and equal(r["limit_pct"], requirements.market_limit)
        for r in spec.get("rate_constraints", [])
    ):
        errors.append("additional rate cap in every funded market is missing")
    if requirements.booking and not spec.get("bookings"):
        errors.append("signed indivisible bookings are missing")
    if requirements.only_one and spec.get("bookings") and not any(
        g.get("max_select", 1) == 1 and set(g["option_ids"]) >= {b["id"] for b in spec["bookings"]}
        for g in spec.get("exclusive_groups", [])
    ):
        errors.append("request's at-most-one booking requirement is missing")
    if requirements.complex_booking and not any(b.get("components") for b in spec.get("bookings", [])):
        errors.append("request requires overlapping multi-placement options; v1 booking rows cannot encode their vectors")
    if requirements.ordering and spec.get("objective", {}).get("ordering", "utilization_first") != requirements.ordering:
        errors.append("objective order differs from an explicit primary-first instruction")
    if request["objective"] != "cost_per_outcome" and spec.get("objective", {}).get("ordering") == "utilization_first":
        errors.append("count/net objective must be optimized before utilization")
    if requirements.commercial and not request.get("outcome_value_usd") and not any(
        t["kind"] in {"contribution_per_outcome", "outcome_value"} for t in spec.get("terms", [])
    ):
        errors.append("specified contribution terms are missing")
    for prohibition in spec.get("prohibitions", []):
        if not any(REFUSAL.search(ref.get("quote") or "") for ref in source_refs(prohibition)):
            errors.append(f"{prohibition['id']} blocks funding without a quoted restrictive condition")
    for assessment in spec.get("assessments", []):
        if assessment["record_id"] not in evidence.records:
            errors.append(f"assessment points to invisible record {assessment['record_id']}")
    unresolved = [o["id"] for o in spec.get("obligations", [])
                  if o.get("materiality", "material") == "material" and o.get("resolution", "unresolved")
                  in {"missing_evidence", "unsupported", "unresolved", "conflict"}]
    if unresolved:
        errors.append(f"material obligations remain unresolved: {unresolved}")
    return check("semantics.binding_cues", errors, "Recognized binding clauses match typed scopes, order and values. Open-ended fidelity is assessed separately.",
                 refs=(request["case_id"],))


def date_value(text, anchor):
    if "-" in text:
        return date.fromisoformat(text)
    month, day = text.split()
    months = MONTH.split("|")
    parsed = date(anchor.year, next(i for i, m in enumerate(months, 1) if m.lower() == month.lower()), int(day))
    if parsed < anchor and (anchor - parsed).days > 180:
        parsed = parsed.replace(year=parsed.year + 1)
    return parsed


def experiment_expectations(evidence):
    q = evidence.request["question"]
    text = " ".join([q] + [r["reason"] for r in applicable_limits(evidence).values()])
    prices = {number(m[1]) for m in TEST_PRICE.finditer(text)}
    fees = {number(next(v for v in m.groups() if v is not None)) for m in TEST_FEE.finditer(text)}
    date_ref = (re.search(r"(?:review (?:is )?on|report by|(?:result|readout)(?:s)? by|settle by|ready by)\s+" + DATE_PATTERN, q, re.I)
                or re.search(DATE_PATTERN + r"\s+(?:result|readout|report)\s+deadline", q, re.I))
    anchor = date.fromisoformat(evidence.request["as_of"])
    deadline = date_value(date_ref[1], anchor) if date_ref else None
    start = re.search(r"(?:test slot is|clearance for the new overlay begins|earliest start is)\s+" + DATE_PATTERN, text, re.I)
    durations = re.search(r"(\d+)\s+(?:distinct|unique)\s+(?:eligible\s+)?(?:recipients|people|users|households|accounts)(?: per arm)?"
                          r"[^.]*?(\d+)\s+available per arm[^.]*?(\d+)\s+(?:assigned per arm per day|per arm each day)", text, re.I)
    days_words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
    report = re.search(r"allow (\d+|one|two|three|four|five|six|seven) days? after delivery", text, re.I)
    tests_fit = None
    if deadline and start and durations and report:
        required, distinct, per_day = map(int, durations.groups())
        lag = int(report[1]) if report[1].isdigit() else days_words[report[1].lower()]
        tests_fit = bool(per_day and distinct >= required and
                         date_value(start[1], anchor) + timedelta(days=ceil(Fraction(required, per_day)) + lag) <= deadline)
    return prices, fees, deadline, tests_fit


def audit_experiments(evidence, row, spec, requirements):
    proposed = [v for v in row["comparisons_json"] if v["status"] == "proposed"]
    prices, fees, deadline, tests_fit = experiment_expectations(evidence)
    problems, unknown = [], []
    if (requirements.test or prices or deadline) and not proposed:
        problems.append("requested experiment is missing")
    for comparison in proposed:
        if comparison["comparison_id"] is not None or len(set(comparison["arms"])) < 2:
            problems.append("proposal needs distinct arms and a null comparison ID")
        if not comparison.get("decision_rule") or not comparison.get("varied") or not comparison.get("held_fixed"):
            problems.append("proposal lacks a decision rule, controlled change or held-fixed conditions")
        if len(prices) > 1 or len(fees) > 1:
            unknown.append("multiple prices or fees require independent mapping to the proposed test")
        elif prices:
            arm_price = next(iter(prices))
            amount = arm_price * len(comparison["arms"]) + next(iter(fees), Fraction())
            balance = number(row["unallocated_budget_usd"])
            for key, value in (("estimated_cost_usd", amount), ("available_for_test_usd", balance),
                               ("fits_budget", amount <= balance)):
                if not equal(comparison.get(key), value):
                    problems.append(f"proposed {key} expected {value} from independently parsed quote and balance")
            experiment = spec.get("experiment") or {}
            if not equal(experiment.get("per_arm_usd"), arm_price):
                problems.append(f"specification does not preserve {arm_price} USD per arm")
            if fees and not equal(experiment.get("one_time_fees_usd"), next(iter(fees))):
                problems.append("specification does not preserve the one-time fee")
            if re.search(r"\b(?:how much room|headroom)\b[^.]{0,75}\b(?:above|over)\b", evidence.request["question"], re.I):
                headroom = balance - amount
                prose = row["rationale"] + " " + (comparison.get("finding") or "") + " " + (comparison.get("status_note") or "")
                candidates = re.findall(r"(?:USD\s*|\$)" + AMOUNT, prose)
                if headroom >= 0 and not any(equal(value, headroom) for value in candidates):
                    problems.append(f"requested experiment headroom ({headroom} USD) is missing")
            allowance = re.search(r"testing allowance\**\s+up to USD " + AMOUNT, evidence.brief, re.I)
            if allowance and amount > number(allowance[1]):
                explanation = (comparison.get("status_note") or "") + " " + row["rationale"]
                if not re.search(r"allowance|campaign.{0,15}test(?:ing)? limit", explanation, re.I):
                    problems.append("test exceeds the campaign-wide allowance without a separate feasibility disclosure")
        elif any(comparison.get(key) is not None for key in ("estimated_cost_usd", "fits_budget")):
            unknown.append("proposed cost could not be verified from an independently parsed quote")
        if deadline and comparison.get("fits_deadline") is None:
            problems.append("explicit result deadline has no feasibility verdict")
        elif tests_fit is not None and not equal(comparison.get("fits_deadline"), tests_fit):
            problems.append("result deadline feasibility contradicts slot, delivery capacity and review duration")
        elif deadline and tests_fit is None:
            unknown.append("could not independently reconstruct delivery and reporting schedule")
        elif not deadline and comparison.get("fits_deadline") is not None:
            unknown.append("stated feasibility has no independently identified result deadline")
    if unknown and not problems:
        return Check("experiments.feasibility", "not_assessed", " | ".join(dict.fromkeys(unknown)))
    return check("experiments.feasibility", problems, "Proposal structure and independently parsed feasibility requirements checked.")


def audit_comparisons(evidence, row, spec):
    groups = {}
    deliveries = {d["delivery_id"]: d for d in chain(evidence.tables["deliveries"], evidence.tables["peer_deliveries"])}
    for item in evidence.tables["ab_tests"]:
        groups.setdefault(item["comparison_id"], []).append(item)
    problems, analyzed = [], set()
    for result in row["comparisons_json"]:
        if result["status"] != "analyzed":
            continue
        cid, finding = result["comparison_id"], result.get("finding") or ""
        if cid not in groups or cid in analyzed:
            problems.append(f"completed comparison is missing, invisible or duplicated: {cid}")
            continue
        analyzed.add(cid)
        members = groups[cid]
        arms = {a["arm_id"] for a in members}
        if cid in evidence.comparison_gaps or set(result["arms"]) != arms or len(result["arms"]) != len(arms) or len(arms) < 2 or not finding:
            problems.append(f"{cid} lacks a complete visible two-arm analysis")
        biased = any(REFILL.search(m["assignment_method"]) for m in members)
        parts = sentences(finding)
        asserted_cause = any(CAUSAL.search(clause) and not QUALIFIED.search(clause) for clause in parts)
        if biased and asserted_cause:
            problems.append(f"{cid} claims causation despite assignment or cohort defects")
        if len(result["varied"]) > 1 and asserted_cause and not re.search(r"whole ad|full ad|package|combined", finding, re.I):
            problems.append(f"{cid} gives specific causal credit while multiple elements varied")
        by_arm = {arm: [deliveries[m["delivery_id"]] for m in members if m["arm_id"] == arm] for arm in arms}
        for name, metric in measurements(evidence, by_arm, spec).items():
            if biased and len(by_arm[name]) > 1:
                continue
            for clause in parts:
                if name not in clause or sum(arm in clause for arm in arms) != 1:
                    continue
                for amount in MONEY_PER.findall(clause):
                    if (evidence.request["objective"] == "cost_per_outcome" and metric.primary is not None
                            and not rounded_claim(amount, metric.primary)):
                        problems.append(f"{cid} claim {amount} USD per outcome does not match {name}")
                # a lift/difference is relative, and a delivery-level rate is not the arm's pooled rate
                if metric.rate is not None and not re.search(r"limit|threshold|ceiling|below|above|\blift\b|difference|delivery_\d+|per delivery", clause, re.I):
                    for amount in PERCENT.findall(clause):
                        if not rounded_claim(amount, metric.rate):
                            problems.append(f"{cid} rate {amount}% does not match {name}")
    if len(groups) == 1 and re.search(r"completed (?:trial|test|comparison|arms)|both (?:completed )?arms",
                                      evidence.request["question"], re.I) and not analyzed:
        problems.append("requested completed comparison is missing")
    return check("comparisons.structure", list(dict.fromkeys(problems)),
                 "Completed comparison IDs, real arms, visible membership and recognized claims checked.", refs=sorted(analyzed))


def sentences(text):
    return re.split(r"[;\n]|(?<!\d)[.!?]|[.!?](?!\d)", text)


def rounded_claim(text, exact):
    return number(text) == round(exact, len(text.partition(".")[2]))


def timestamps(text):
    return [(int(m[1]) * 60 + int(m[2])) * 1000 + int((m[3] or "").ljust(3, "0"))
            for m in TIME.finditer(text or "") if int(m[2]) < 60]


def timestamp_slacks(text):
    """Rounding allowance per displayed timestamp, from that value's own precision (whole seconds 999 ms, tenths 50, hundredths 5, ms 0)."""
    out = []
    for m in TIME.finditer(text or ""):
        if int(m[2]) < 60:
            places = len(m[3] or "")
            out.append(999 if places == 0 else 0 if places >= 3 else 5 * 10 ** (2 - places))
    return out


def audit_creative(evidence, row, requirements):
    problems = []
    cited = {r["source_id"] for r in row["evidence_refs_json"]}
    for rec in row["creative_recommendations_json"]:
        ref, snippet = rec.get("source_id"), rec.get("reference") or ""
        if requirements.media and re.search(
            r"(?:media|footage|video|image) (?:was|were|has) not (?:been )?(?:inspected|reviewed|verified)",
            rec.get("reason") or "", re.I,
        ):
            problems.append("agent explicitly left the requested visual grounding unverified")
        times = timestamps(snippet)
        if times and times != sorted(times):
            problems.append(f"creative cites a reversed timestamp window: {snippet}")
        if times and ref and ref.startswith("video-segment_") and ref in evidence.records:
            delivery_ids = {r["delivery_id"] for r in evidence.records[ref]}
            segments = [s for s in evidence.tables["video_segments"] if s["delivery_id"] in delivery_ids
                        and (s["segment_report_id"] == ref or s["segment_report_id"] in cited)]
            if any(not any(s["segment_start_ms"] - sl <= t <= s["segment_end_ms"] + sl for s in segments)
                   for t, sl in zip(times, timestamp_slacks(snippet))):
                problems.append(f"creative timestamp lies outside cited segments for {ref}")
        if ref and ref.startswith("ad_") and snippet and not times:
            quote = re.fullmatch(r'["“](.+)["”]', snippet)
            ad = evidence.catalog.get(ref, {})
            if quote and not any(normalize_quote(quote[1]) in normalize_quote(ad.get(field) or "")
                                 for field in ("ad_copy", "cta")) and not ad.get("media_path"):
                problems.append(f"claimed exact line absent from text-only ad {ref}")
    if requirements.media and not row["creative_recommendations_json"] and not row["comparisons_json"]:
        problems.append("requested media-backed finding or recommendation is missing")
    return check("creative.grounding_receipts", problems,
                 "Creative references, cited timestamp bounds and literal copy anchors checked. Visual facts require independent media review.")


def audit_required_explanation(evidence, row):
    problems = []
    question = evidence.request["question"]
    rationale = row["rationale"]
    if re.search(r"\b(?:show|report|give)\b[^.]{0,55}\bnet contribution per dollar\b", question, re.I):
        if "per dollar" not in rationale.lower() or re.search(
            r"\b(?:have not|haven['’]t|did not|didn['’]t|cannot) (?:stated?|report(?:ed)?|calculat(?:ed|e))\b",
            rationale, re.I,
        ):
            problems.append("requested net contribution per observed dollar is missing or explicitly left unreported")
    return check("output.requested_explanation", problems,
                 "Recognized explicit explanation requirements checked; other deliverables require semantic review.")


def audit_anchored_claims(evidence, row, history):
    records = evidence.records
    errors, refs = [], set()
    request = evidence.request
    threshold_text = re.compile(r"\b(?:secondary\s+)?(?:limit|threshold)\s+(?:is|must be)\s*"
                                r"(<=|>=|at most|at least|at or below|at or above)\s*" + AMOUNT + r"\s*%", re.I)
    polarities = {"<=": "<=", "at most": "<=", "at or below": "<=",
                  ">=": ">=", "at least": ">=", "at or above": ">="}
    for cited in row["evidence_refs_json"]:
        key, detail = cited["source_id"], cited["detail"]
        if key in records and key.startswith("secondary-report_"):
            report = records[key][0]
            counts = re.search(r"\b(\d+)\s*(?:/|of|across|from|out of)\s*(\d+)\b", detail, re.I)
            if counts and (int(counts[1]), int(counts[2])) != (report["numerator"], report["denominator"]):
                errors.append(f"{key} cited numerator/denominator {counts[0]} disagree with source")
                refs.add(key)
            if "limit" not in detail.lower():
                for claimed in PERCENT.findall(detail):
                    if report["numerator"] is None or not report["denominator"] or not rounded_claim(
                        claimed, Fraction(100 * report["numerator"], report["denominator"])
                    ):
                        errors.append(f"{key} cited rate {claimed}% disagrees with that report")
                        refs.add(key)
        if key in records and key.startswith("outcome-report_"):
            counts = re.search(r"\b(\d+)\s+(?:confirmed|qualifying|settled|retained|fulfilled|verified)"
                               r"(?: [\w-]+){0,4} (?:orders?|outcomes?|workflows?|units?|claims?)\b", detail, re.I)
            if counts:
                source = records[key][0]
                if source["stage"] != "outcome" or source["event"] != evidence.request["success_event"]:
                    matching = [r for r in evidence.tables["outcome_reports"]
                                if r["delivery_id"] == source["delivery_id"]
                                and r["event"] == evidence.request["success_event"] and r["stage"] == "outcome"]
                    qualifying = max(matching, key=lambda r: r["reported_on"], default={})
                    if qualifying.get("report_id") not in {r["source_id"] for r in row["evidence_refs_json"]}:
                        errors.append(f"{key} cites a funnel or other event for a qualifying claim without its controlling outcome source")
                        refs.add(key)
                    source = qualifying
                if int(counts[1]) != source.get("count"):
                    errors.append(f"{key} attributed qualifying count {counts[1]} disagrees with its delivery's outcome")
                    refs.add(key)
    scope_text = {x["scope_id"]: re.compile(rf"\b{re.escape(x['region'])}\b", re.I)
                  for x in evidence.tables["scopes"] if x.get("region")}
    # A semicolon inside an allocation parenthetical does not change the current subject.
    for clause in sentences(re.sub(r"\([^()]*\)", lambda m: m[0].replace(";", ","), row["rationale"])):
        if not re.search(r"\b(?:if|different|proposed|alternative|scenario)\b", clause, re.I):
            for op, value in threshold_text.findall(clause):
                if polarities[op.lower()] != request["secondary_operator"] or number(value) != number(request["secondary_limit_pct"]):
                    errors.append(f"prose states the wrong secondary limit: {op} {value}%")
                    refs.add(request["case_id"])
        ads = set(AD_ID.findall(clause))
        scopes = {k for k, pat in scope_text.items() if pat.search(clause) or k in clause}
        relevant = [key for key in history if key[0] in ads and key[1] in scopes]
        if len(ads) != 1 or len(relevant) != 1 or re.search(r"\b(?:if|projected|forecast|test)\b", clause, re.I):
            continue
        key = relevant[0]
        metric = history[key]
        if evidence.request["objective"] == "cost_per_outcome" and metric.primary is not None:
            for amount in MONEY_PER.findall(clause):
                if not rounded_claim(amount, metric.primary):
                    errors.append(f"{key} prose attributes {amount} USD per outcome to the wrong ad/scope")
                    refs.update(metric.sources)
        secondary_name = evidence.request["secondary_metric"].split("_rate")[0].split("_")[-1]
        if metric.rate is not None:
            aliases = re.escape(secondary_name)
            anchored = re.compile(rf"{AMOUNT}\s*%\s+{aliases}(?:s|\s+rate)?\b|{aliases}\s+rate\s+(?:is|of)\s+{AMOUNT}\s*%", re.I)
            for match in anchored.finditer(clause):
                rate = next(text for text in match.groups() if text is not None)
                if not rounded_claim(rate, metric.rate):
                    errors.append(f"{key} prose attributes {rate}% to the wrong ad/scope")
                    refs.update(metric.sources)
    return check("claims.numeric_anchors", list(dict.fromkeys(errors)),
                 "Explicitly anchored numeric claims checked against their entity and evidence; remaining prose requires a judge.",
                 refs=sorted(refs))
