from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import groupby
import re

from .common import Check, allocations, check, equal, matches, number, pair

RETIRED = re.compile(r"dashboard placeholder|superseded by|not (?:approved|valid) for (?:the )?current", re.I)
PARTIAL = re.compile(r"partial (?:window|report)|final day is incomplete|review still open|window (?:is )?(?:open|incomplete)", re.I)
MEDIA_GATE = re.compile(r"(?:footage|served window|actually played|actual (?:shoe|still)|cue (?:must|needs)|payload|placement is cleared only)", re.I)


@dataclass(frozen=True)
class Measurement:
    spend: Fraction
    outcomes: int | None
    primary: Fraction | None
    primary_status: str
    numerator: int | None
    denominator: int | None
    secondary_status: str
    sources: tuple
    bound_clears: bool | None = None   # a pending cohort whose stated worst case meets the limit

    @property
    def rate(self):
        if self.numerator is not None and self.denominator:
            return Fraction(100 * self.numerator, self.denominator)
        return None


def latest_metric(rows, value_key):
    usable = [r for r in rows if not RETIRED.search(r.get("measurement_definition") or "")]
    if not usable:
        return None, "unavailable"
    # Signed replacement supersedes an earlier cumulative report. General free-text
    # authority and conflicting cohorts still go to independent semantic review.
    row = max(usable, key=lambda r: r["reported_on"])
    if row[value_key] is None:
        return row, "pending" if row.get("settles_on") else "unavailable"
    if value_key == "numerator" and row["denominator"] == 0:
        return row, "unavailable"
    if PARTIAL.search(row.get("measurement_definition") or ""):
        return row, "partial_window"
    return row, "confirmed"


def dated_term(spec, request, ad, kinds):
    current = request["as_of"]
    applicable = [
        t for t in spec.get("terms", []) if t["kind"] in kinds
        and (t.get("ad_ids") is None or ad in t["ad_ids"])
        and (t.get("published_on") or current) <= current
        and (t.get("effective_on") or current) <= current
        and t.get("approved_for_current") is not False
    ]
    return max(applicable, key=lambda t: (
        t.get("published_on") or "", t.get("effective_on") or "", t.get("ad_ids") is not None
    ), default=None)


def unit_net(request, spec, ad):
    value = dated_term(spec, request, ad, {"contribution_per_outcome", "outcome_value"})
    incentive = dated_term(spec, request, ad, {"incentive_per_outcome"})
    contribution = value["amount_usd"] if value else request.get("outcome_value_usd")
    if contribution is None:
        return None
    included = value and any("incentive" in phrase.casefold() for phrase in value.get("net_of", []))
    cost = incentive["amount_usd"] if incentive else request.get("incentive_cost_usd")
    return number(contribution) - (number(cost or 0) if not included else 0)


def measurements(evidence, groups, spec=None):
    request = evidence.request
    primary_series = defaultdict(list)
    secondary_series = defaultdict(list)
    for row in evidence.tables["outcome_reports"]:
        if row["stage"] == "outcome" and row["event"] == request["success_event"]:
            primary_series[row["delivery_id"]].append(row)
    for row in evidence.tables["secondary_reports"]:
        if row["metric"] == request["secondary_metric"]:
            secondary_series[row["delivery_id"]].append(row)
    results = {}
    for key, deliveries in groups.items():
        out = [latest_metric(primary_series[d["delivery_id"]], "count") for d in deliveries]
        sec = [latest_metric(secondary_series[d["delivery_id"]], "numerator") for d in deliveries]
        spend = sum((number(d["spend_usd"]) for d in deliveries), Fraction())
        outcome_status = combined_status(out)
        sec_status = combined_status(sec)
        windows = {row["window_days"] for row, _ in sec if row}
        if len(windows) > 1:
            sec_status = "unavailable"
        outcomes = sum(r["count"] for r, _ in out) if outcome_status in {"confirmed", "partial_window"} else None
        if sec_status in {"confirmed", "partial_window"}:
            numerator = sum(r["numerator"] for r, _ in sec)
            denominator = sum(r["denominator"] for r, _ in sec)
        else:
            numerator = denominator = None
        primary = None
        if outcomes is not None:
            if request["objective"] == "cost_per_outcome":
                primary = spend / outcomes if outcomes else None
            elif request["objective"] == "max_confirmed_outcomes":
                primary = Fraction(outcomes)
            elif request["objective"] == "net_value":
                values = {unit_net(request, spec or {}, d["ad_id"]) for d in deliveries}
                if len(values) == 1 and None not in values:
                    primary = values.pop() * outcomes - spend
        if primary is None and outcome_status in {"confirmed", "partial_window"}:
            outcome_status = "unavailable"
        refs = tuple(r["report_id"] for r, _ in out + sec if r)
        results[key] = Measurement(spend, outcomes, primary, outcome_status, numerator,
                                   denominator, sec_status, refs, bound_clears(request, spec, sec))
    return results


WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}


def stated_integers(text):
    out = {int(m) for m in re.findall(r"(?<![\w.,])\d+(?![\w,]|\.\d)", text)}
    return out | {WORDS[w.lower()] for w in re.findall(r"\b(" + "|".join(WORDS) + r")\b", text, re.I)}


def bound_problem(known, extra, den, operator, text):
    """Independent re-derivation: the request text itself must state denominator, unresolved count, an adjudicated count
    that completes the cohort, and the count already found. Model-authored reasons never count as proof."""
    if operator != "<=" or not all(isinstance(x, int) and not isinstance(x, bool) for x in (known, extra, den)):
        return "unsupported operator or count types"
    if known < 0 or extra < 1 or known + extra > den:
        return "counts do not fit the cohort"
    nums = stated_integers(text)
    if den not in nums or extra not in nums or not any(n + extra == den and n >= known for n in nums):
        return "cohort structure not stated in the request"
    if known not in nums and not (known == 0 and re.search(r"(?<![\w.])0(?![\w.])|\bzero\b", text, re.I)):
        return "known count not stated in the request"
    return None


def bound_clears(request, spec, sec):
    """True/False when every secondary report is final or a genuinely pending cohort (no numerator, settlement date, fixed
    denominator) whose bound is stated by the request text, with one review window throughout; None when no bound is used."""
    stated = {a["record_id"]: a for a in (spec or {}).get("assessments", [])
              if a.get("known_numerator") is not None and a.get("max_additional") is not None}
    question = request.get("question", "")
    low = high = den = 0
    windows = set()
    used = False
    for row, status in sec:
        if row is None:
            return None
        windows.add(row["window_days"])
        if status == "confirmed":
            low += row["numerator"]; high += row["numerator"]; den += row["denominator"]
        elif status == "pending" and row["numerator"] is None and row["denominator"] and row.get("settles_on") and row["report_id"] in stated:
            a = stated[row["report_id"]]
            quotes = [s["quote"] for s in a.get("sources", []) if s.get("source_type") == "request"
                      and s.get("source_id") == request.get("case_id") and s.get("quote")]
            sentences = [t for t in re.split(r"(?<=[.!?])\s+", question) if re.search(r"adjudicat|unresolved|cohort|denominator|reviewed", t, re.I)]
            squash = lambda t: re.sub(r"\s+", " ", t.replace("’", "'").replace("“", '"').replace("”", '"')).strip().lower()
            text = " ".join(sentences) if any(squash(q) in squash(t) or squash(t) in squash(q) for q in quotes for t in sentences) else ""
            if bound_problem(a["known_numerator"], a["max_additional"], row["denominator"], request["secondary_operator"], text):
                return None
            low += a["known_numerator"]; high += a["known_numerator"] + a["max_additional"]; den += row["denominator"]
            used = True
        else:
            return None
    if not used or not den or len(windows) != 1:
        return None
    return matches(request["secondary_operator"], Fraction(100 * high, den), number(request["secondary_limit_pct"]))


def combined_status(series):
    statuses = {status for _, status in series}
    return next((s for s in ("unavailable", "pending", "partial_window") if s in statuses), "confirmed")


def audit_metrics(evidence, row, history):
    errors = []
    seen = set()
    refs = set()
    request = evidence.request
    threshold = number(request["secondary_limit_pct"])
    operator = request["secondary_operator"]
    for item in row["decision_metrics_json"]:
        key = pair(item)
        if key in seen:
            errors.append(f"duplicate metric pair {key}")
            continue
        seen.add(key)
        m = history.get(key)
        if not m:
            errors.append(f"metric attributed to unsupported pair {key}")
            continue
        refs.update(m.sources)
        expected = {
            "spend_usd": m.spend, "qualifying_outcomes": m.outcomes,
            "primary.name": request["objective"],
            "primary.unit": "count" if request["objective"] == "max_confirmed_outcomes" else "USD",
            "primary.value": round(m.primary, 2) if m.primary is not None else None,
            "primary.status": m.primary_status,
            "secondary.name": request["secondary_metric"], "secondary.unit": "percent",
            "secondary.operator": operator, "secondary.limit": threshold,
            "secondary.value": round(m.rate, 2) if m.rate is not None else None,
            "secondary.status": m.secondary_status, "secondary.numerator": m.numerator,
            "secondary.denominator": m.denominator,
            "secondary.meets_limit": matches(operator, m.rate, threshold) if m.secondary_status == "confirmed" else None,
        }
        for field, value in expected.items():
            parent, dot, child = field.partition(".")
            actual = item[parent].get(child) if dot else item.get(parent)
            if not equal(actual, value):
                errors.append(f"{key} {field} is {actual!r}, expected {str(value)!r}")
        for group, field in [(item, "spend_usd"), (item, "qualifying_outcomes"),
                             (item["secondary"], "numerator"), (item["secondary"], "denominator")]:
            if field not in group:
                errors.append(f"{key} lacks contract field {field}")
    if history.keys() - seen:
        errors.append(f"missing required metric pairs {sorted(history.keys() - seen)}")
    return check("metrics.attribution", errors, "Pair identities, counts, rates, statuses and comparisons independently recomputed.",
                 refs=sorted(refs))


def applicable_limits(evidence):
    cutoff = evidence.request["as_of"]
    groups = defaultdict(list)
    for row in evidence.tables["ad_limits"]:
        if row["effective_on"] <= cutoff and not RETIRED.search(row["reason"]):
            groups[(row["ad_id"], row["scope_id"])].append(row)
    return {
        key: max(rows, key=lambda r: (r["effective_on"], r["reported_on"]))
        for key, rows in groups.items()
    }


def select(selector, key):
    selector = selector or {}
    return all(selector.get(field) is None or value in selector[field]
               for field, value in zip(("ad_ids", "scope_ids"), key))


@dataclass(frozen=True)
class Choice:
    key: tuple
    maximum: int
    cost: Fraction           # USD per decision unit (cent or indivisible booking)
    outcomes: Fraction
    net: Fraction
    numerator: Fraction
    denominator: Fraction
    option: str | None = None
    components: tuple = ()

    def parts(self):
        return self.components or (self,)


@dataclass(frozen=True)
class Bound:
    label: str
    weights: tuple
    maximum: Fraction


@dataclass
class Problem:
    choices: list
    bounds: list
    objective: str
    ordering: str
    projected: bool
    limitations: list
    capacity_notes: list = field(default_factory=list)

    def feasible(self, values):
        return (
            len(values) == len(self.choices)
            and all(0 <= v <= c.maximum and v == int(v) for v, c in zip(values, self.choices))
            and all(dot(b.weights, values) <= b.maximum for b in self.bounds)
        )


def dot(weights, values):
    return sum((w * v for w, v in zip(weights, values)), Fraction())


def build_problem(evidence, history, spec, independent, raw_shared_cap=None):
    request = evidence.request
    budget = number(request["budget_usd"])
    scope_map = {s["scope_id"]: s for s in evidence.tables["scopes"]}
    limits = applicable_limits(evidence)
    rows, choices, limitations, capacity_notes = [], [], [], []
    kind = request["objective"]
    ordering = "utilization_first" if kind == "cost_per_outcome" else "primary_first"
    if independent.ordering:
        ordering = independent.ordering
    elif spec.get("objective", {}).get("ordering") == "primary_first":
        # Condition the comparison on the interpreted policy and require semantic review of it.
        ordering = "primary_first"
    rates = spec.get("rate_constraints", [])
    mode = spec.get("mode", "divisible")
    booking_mode = mode in {"bookings_only", "mixed"} or bool(spec.get("bookings"))
    if independent.booking and not spec.get("bookings"):
        limitations.append("signed booking terms were not represented")
    vectors = [item for item in spec.get("bookings", []) if item.get("components")]
    if independent.complex_booking and not vectors:
        limitations.append("multi-placement booking vectors are not representable in DecisionSpec v1")
    if any(field in spec for field in ("obligations", "assessments")):
        for item in spec.get("obligations", []):
            if item.get("materiality", "material") == "material" and item.get("resolution", "unresolved") in {
                "conflict", "unsupported", "missing_evidence", "unresolved"
            }:
                limitations.append(f"material obligation {item['id']} is unresolved")
    proposals = defaultdict(list)
    for item in spec.get("bookings", []):
        if not item.get("components"):
            proposals[item["ad_id"], item["scope_id"]].append(item)
    request_minimum = independent.minimum
    operator, threshold = request["secondary_operator"], number(request["secondary_limit_pct"])
    frontier = {}
    for key, measurement in sorted(history.items()):
        ad, scope = key
        local = limits.get(key, {})
        scope_cap = scope_map[scope].get("max_spend_usd")
        caps = [budget] + [number(x) for x in (local.get("max_spend_usd"), scope_cap) if x is not None]
        max_cost = min(caps)
        if local.get("remaining_capacity") == 0:
            max_cost = Fraction()
        if max_cost <= 0:
            continue
        if MEDIA_GATE.search(local.get("reason", "")):
            limitations.append(f"delivered footage governs approval for {key}")
        if local.get("remaining_capacity", 0):
            clearance = re.search(
                r"\b(?:cleared|approved|authorized) up to (?:USD\s*|\$)(\d+(?:\.\d+)?) of additional spend\b",
                local["reason"], re.I,
            )
            explicit_dollar_clearance = (
                clearance and local["max_spend_usd"] is not None
                and number(clearance[1]) == number(local["max_spend_usd"])
                and not re.search(r"\b(?:only if|subject to|provided that|unless)\b", local["reason"], re.I)
            )
            explanation = (
                f"{local['limit_id']} records {local['remaining_capacity']} remaining units without a conversion to spend"
            )
            if explicit_dollar_clearance:
                capacity_notes.append((local["limit_id"], explanation + (
                    f". The independently signed {clearance[1]} USD spend clearance governs monetary feasibility."
                )))
            else:
                limitations.append(explanation)
        if any(select(rule["selector"], key) for rule in spec.get("prohibitions", [])):
            continue
        if any(
            item.get("materiality", "material") == "material" and item.get("resolution", "unresolved") in {
                "conflict", "unsupported", "missing_evidence", "unresolved"
            } and select(item.get("affects"), key)
            for item in spec.get("obligations", [])
        ):
            continue
        if request_minimum is not None or spec.get("min_evidence"):
            minimum = request_minimum or 0
            minimum = max([minimum] + [
                gate["min_confirmed_outcomes"] for gate in spec.get("min_evidence", [])
                if select(gate["selector"], key) and ad not in gate.get("exempt_ad_ids", [])
            ])
            if measurement.primary_status != "confirmed" or (measurement.outcomes or 0) < minimum:
                continue
        active = [r for r in rates if select(r.get("selector"), key)]
        replace = any(r.get("replaces_request_default") for r in active)
        if independent.aggregate and not replace:
            limitations.append("aggregate approval could not be reconstructed independently")
        if not replace and not measurement.bound_clears and (
            measurement.secondary_status != "confirmed" or not matches(operator, measurement.rate, threshold)
        ):
            continue
        frontier[key] = max_cost
        options = list(proposals[key]) if booking_mode else []
        if not booking_mode or mode == "mixed":
            options.append(None)
        for booking in options:
            cost = number(booking["price_usd"]) if booking else Fraction(1, 100)
            if cost <= 0 or cost > max_cost:
                continue
            signed = booking and booking.get("projection") == "signed_counts"
            if signed:
                count, num, den = (booking.get(f"signed_{field}") for field in ("outcomes", "numerator", "denominator"))
                if count is None:
                    limitations.append(f"signed count missing for {booking['id']}")
                    continue
            elif measurement.primary_status == "confirmed" and measurement.spend > 0 and measurement.outcomes:
                count = cost * measurement.outcomes / measurement.spend
                if booking:
                    count = count.numerator // count.denominator
                num = cost * (measurement.numerator or 0) / measurement.spend
                den = cost * (measurement.denominator or 0) / measurement.spend
            else:
                continue
            if count <= 0 or (den is not None and (num is None or not 0 <= num <= den)):
                continue
            rate_blocked = False
            for rate in active:
                if rate["aggregation"] != "per_placement":
                    continue
                projected = rate.get("basis") == "projected"
                observed = Fraction(100) * num / den if projected and den else (
                    measurement.rate if not projected and measurement.secondary_status == "confirmed" else None
                )
                if observed is None or not matches(rate["operator"], observed, number(rate["limit_pct"])):
                    rate_blocked = True
            if rate_blocked:
                continue
            net_value = unit_net(request, spec, ad)
            if kind == "net_value" and net_value is None:
                limitations.append(f"missing qualifying contribution for {ad}")
                continue
            net = (net_value or 0) * count - cost
            if kind == "net_value" and net <= 0 and booking and re.search(
                r"only if .{0,24}positive net|if neither offers positive net", request["question"], re.I
            ):
                continue
            choices.append(Choice(key, 1 if booking else int(max_cost * 100), cost, Fraction(count), net,
                                  Fraction(num or 0), Fraction(den or 0), booking["id"] if booking else None))
    for option in vectors:
        parts = []
        for component in option["components"]:
            key = component["ad_id"], component["scope_id"]
            if key not in frontier:
                break
            m = history[key]
            spend = number(component["spend_usd"])
            if spend <= 0 or (spend * 100).denominator != 1 or spend > frontier[key]:
                break
            if option.get("projection") == "signed_counts":
                n, sn, sd = (component.get("signed_" + field) for field in ("outcomes", "numerator", "denominator"))
            elif m.outcomes is not None and m.primary_status == "confirmed" and m.spend:
                n = int(spend * m.outcomes / m.spend)
                sn = spend * (m.numerator or 0) / m.spend
                sd = spend * (m.denominator or 0) / m.spend
            else:
                break
            if n is None or n < 0 or (sd is not None and (sn is None or not 0 <= sn <= sd)):
                limitations.append(f"invalid projected coefficients for booking {option['id']}")
                break
            selected_rates = [r for r in rates if r["aggregation"] == "per_placement" and select(r.get("selector"), key)]
            failed_rate = False
            for rate in selected_rates:
                observed = (Fraction(100) * sn / sd if sd else None) if rate.get("basis") == "projected" else (
                    m.rate if m.secondary_status == "confirmed" else None
                )
                if observed is None or not matches(rate["operator"], observed, number(rate["limit_pct"])):
                    failed_rate = True
            if failed_rate:
                break
            value = unit_net(request, spec, key[0])
            if kind == "net_value" and value is None:
                limitations.append(f"missing value for booking component {key}")
                break
            parts.append(Choice(key, 1, spend, Fraction(n), (value or 0) * n - spend,
                                Fraction(sn or 0), Fraction(sd or 0), option["id"]))
        else:
            cost, outcomes, net = (sum(getattr(p, field) for p in parts) for field in ("cost", "outcomes", "net"))
            if cost != number(option["price_usd"]):
                limitations.append(f"booking {option['id']} price differs from component sum")
                continue
            if outcomes and (kind != "net_value" or net > 0):
                choices.append(Choice(parts[0].key, 1, cost, outcomes, net, sum(p.numerator for p in parts),
                                      sum(p.denominator for p in parts), option["id"], tuple(parts)))
    costs = tuple(c.cost for c in choices)
    rows.append(Bound("case budget", costs, budget))
    if raw_shared_cap is not None:
        names, effective, cap = raw_shared_cap
        rows.append(Bound(f"independently parsed shared cap effective {effective}",
                          tuple(sum(p.cost for p in c.parts() if p.key[0] in names) for c in choices), cap))
    for scope, terms in scope_map.items():
        if terms["max_spend_usd"] is not None:
            rows.append(Bound(f"scope {scope}", tuple(sum(p.cost for p in c.parts() if p.key[1] == scope) for c in choices),
                              number(terms["max_spend_usd"])))
    for key, cap in frontier.items():
        rows.append(Bound(f"placement {key}", tuple(sum(p.cost for p in c.parts() if p.key == key) for c in choices), cap))
    date = request["as_of"]
    current_caps = [
        c for c in spec.get("spend_caps", [])
        if c.get("approval") != "unapproved" and (c.get("published_on") or date) <= date
        and (c.get("effective_on") or date) <= date
    ]
    current_caps.sort(key=lambda c: (c["group"], c.get("effective_on") or "", c.get("published_on") or ""))
    for group, versions in groupby(current_caps, key=lambda c: c["group"]):
        versions = list(versions)
        superseded = {i for v in versions for i in v.get("supersedes", [])}
        active = [v for v in versions if v["id"] not in superseded]
        if not active:
            limitations.append(f"no active version for cap group {group}")
            continue
        cap = active[-1]
        selectors = [{p.key for c in choices for p in c.parts() if select(cap["selector"], p.key)}]
        if cap.get("aggregation") == "per_pair":
            selectors = [{key} for key in sorted(selectors[0])]
        for keys in selectors:
            rows.append(Bound(f"cap {group} {sorted(keys)}", tuple(sum(p.cost for p in c.parts() if p.key in keys) for c in choices),
                              number(cap["bound_usd"])))
    for group in spec.get("exclusive_groups", []):
        options = set(group["option_ids"])
        weights = tuple(Fraction(c.option in options) for c in choices)
        rows.append(Bound(f"maximum choices {group['id']}", weights, Fraction(group.get("max_select", 1))))
        if group.get("min_select", 0):
            rows.append(Bound(f"minimum choices {group['id']}", tuple(-x for x in weights), -Fraction(group["min_select"])))
    if independent.only_one and booking_mode:
        rows.append(Bound("signed at-most-one requirement", tuple(Fraction(1) for _ in choices), Fraction(1)))
    overlaps = {tuple(sorted((b["id"], target))) for b in spec.get("bookings", []) for target in b.get("overlaps_with", [])}
    for pair in sorted(overlaps):
        rows.append(Bound(f"overlapping bookings {pair}", tuple(int(c.option in pair) for c in choices), Fraction(1)))
    for cap in spec.get("capacity_limits", []):
        if cap["units"] != "qualifying_outcomes":
            limitations.append(f"capacity {cap['id']} has no usable conversion")
            continue
        rows.append(Bound(f"unit capacity {cap['id']}", tuple(
            sum(p.outcomes for p in c.parts() if select(cap["selector"], p.key)) for c in choices
        ), number(cap["capacity"])))
    for rate in rates:
        if rate["aggregation"] == "per_placement":
            continue
        applicable = [c for choice in choices for c in choice.parts() if select(rate.get("selector"), c.key)]
        groups = [applicable] if rate["aggregation"] == "portfolio" else [
            [c for c in applicable if scope_map[c.key[1]]["region"] == region]
            for region in {scope_map[c.key[1]]["region"] for c in applicable}
        ]
        limit = number(rate["limit_pct"]) / 100
        sign = 1 if rate["operator"] == "<=" else -1
        for group in groups:
            if any(c.denominator <= 0 for c in group):
                limitations.append(f"compatible reviewed denominator missing for {rate['id']}")
            if any(c.option for c in group) and rate.get("basis", "confirmed") == "confirmed":
                limitations.append(f"confirmed aggregate coefficients for whole bookings require corroboration: {rate['id']}")
            rows.append(Bound(f"rate {rate['id']}", tuple(
                sum(sign * (p.numerator - limit * p.denominator) for p in c.parts() if p in group) for c in choices
            ), Fraction()))
    return Problem(choices, rows, kind, ordering, booking_mode, sorted(set(limitations)), capacity_notes)


def audit_capacity(problem):
    return [
        Check("decision.capacity_conversion", "not_assessed", explanation + " No unit projection is certified.",
              (source,), severity="medium", mandatory=False)
        for source, explanation in problem.capacity_notes
    ]


def submitted_vector(row, problem, plan):
    booked = allocations(row)
    remaining = dict(booked)
    booked_receipts = [
        ((p["ad_id"], p["scope_id"]), number(p["amount"]),
         p.get("option_id", re.sub(r"^[by]:", "", p.get("var_id", ""))))
        for p in plan.get("allocations", []) if p.get("kind") in {"booking", "booked", "fixed"}
    ]
    values = [Fraction()] * len(problem.choices)
    explicitly_selected = {o["option_id"] for o in plan.get("selected_options", [])}
    for index in sorted(range(len(problem.choices)), key=lambda i: problem.choices[i].option is None):
        choice = problem.choices[index]
        amount = remaining.get(choice.key, Fraction())
        if choice.option:
            siblings = [c for c in problem.choices if c.key == choice.key and c.cost == choice.cost]
            mixed_pair = any(c.key == choice.key and c.option is None for c in problem.choices)
            received = any(k == choice.key and cost == choice.cost and (
                named == choice.option or not named and len(siblings) == 1
            ) for k, cost, named in booked_receipts)
            use = (choice.option in explicitly_selected if "selected_options" in plan else
                   amount >= choice.cost and (received or len(siblings) == 1 and not mixed_pair))
            quantity = Fraction(int(use))
        else:
            quantity = amount / choice.cost
        values[index] = quantity
        if quantity:
            for p in choice.parts():
                remaining[p.key] = remaining.get(p.key, Fraction()) - quantity * p.cost
    return values, {k: v for k, v in remaining.items() if v}


def audit_plan(evidence, row, problem, plan):
    request = evidence.request
    budget = number(request["budget_usd"])
    booked = allocations(row)
    output_balance = number(row["unallocated_budget_usd"])
    errors = []
    if output_balance < 0 or sum(booked.values()) + output_balance != budget:
        errors.append("rollout spend plus unallocated cash does not exactly reconcile")
    if any(value <= 0 or (value * 100).denominator != 1 for value in booked.values()):
        errors.append("allocations must be positive whole cents")
    if plan:
        amounts = defaultdict(Fraction)
        for entry in plan.get("allocations", []):
            amounts[(entry["ad_id"], entry["scope_id"])] += number(entry["amount"])
        if dict(amounts) != booked or not equal(plan.get("unallocated"), output_balance):
            errors.append("recorded plan and CSV allocations or balance differ")
        selected = [o["option_id"] for o in plan.get("selected_options", [])]
        if len(selected) != len(set(selected)) or set(selected) - {c.option for c in problem.choices}:
            errors.append("duplicate or unsupported selected booking options")
    values, leftover = submitted_vector(row, problem, plan)
    if leftover:
        errors.append(f"unsupported or partially booked allocations {leftover}")
    for bound in problem.bounds:
        value = dot(bound.weights, values)
        if value > bound.maximum:
            errors.append(f"{bound.label}: {value} exceeds {bound.maximum}")
    if not problem.feasible(values) and not errors:
        errors.append("purchase amounts or booking selections are not integral within their caps")
    feasibility = check("decision.feasibility", errors, "Budget, cent grid, case, caps and supported choices rechecked.",
                        severity="critical")
    if errors:
        return feasibility, Check("decision.optimality", "not_assessed", "Submitted plan is not feasible.")
    if problem.limitations:
        return feasibility, Check("decision.optimality", "not_assessed", " | ".join(problem.limitations))
    return feasibility, verify_optimality(problem, values)


def verify_optimality(problem, submitted):
    if not problem.choices:
        return check("decision.optimality", [], "No supported choices under the independently rebuilt constraints.")
    from scipy.optimize import Bounds, LinearConstraint, milp
    import numpy as np

    choices = problem.choices
    spend = tuple(c.cost for c in choices)
    outcomes = tuple(c.outcomes for c in choices)
    objective = problem.objective
    constraints = list(problem.bounds)
    if objective == "cost_per_outcome" and problem.ordering == "utilization_first":
        objectives = [("supported spend", spend), ("outcomes at that spend", outcomes)]
    elif objective == "cost_per_outcome" and dot(outcomes, submitted) > 0:
        ratio = dot(spend, submitted) / dot(outcomes, submitted)
        objectives = [("pooled cost per outcome", tuple(ratio * n - s for s, n in zip(spend, outcomes)))]
    elif objective == "net_value":
        objectives = [("net value", tuple(c.net for c in choices))]
    else:
        objectives = [("qualifying outcomes", outcomes)]
    stages = []
    for label, weights in objectives:
        baseline = dot(weights, submitted)
        scale = max(map(abs, weights), default=0) or 1
        bounds = LinearConstraint(
            np.array([[float(x) for x in r.weights] for r in constraints]).reshape(-1, len(choices)),
            [-np.inf] * len(constraints), [float(r.maximum) for r in constraints],
        )
        result = milp(
            [-float(w / scale) for w in weights], integrality=np.ones(len(choices)),
            bounds=Bounds(np.zeros(len(choices)), [c.maximum for c in choices]),
            constraints=bounds, options={"time_limit": 5, "mip_rel_gap": 0},
        )
        if result.x is None or result.status != 0:
            return Check("decision.optimality", "not_assessed", f"Verifier MILP could not certify {label}: {result.message}")
        witness = tuple(round(x) for x in result.x)
        if not problem.feasible(witness) or any(dot(r.weights, witness) > r.maximum for r in constraints):
            return Check("decision.optimality", "not_assessed", f"Verifier returned a witness outside exact constraints for {label}.")
        candidate = dot(weights, witness)
        if candidate > baseline:
            return check("decision.optimality", [f"Exact feasible witness improves {label}: {baseline} → {candidate}"], "")
        if candidate < baseline:
            return Check("decision.optimality", "not_assessed", f"Verifier objective disagrees with a known feasible plan for {label}.")
        stages.append(f"{label}={baseline}")
        constraints.append(Bound(f"tie on {label}", tuple(-w for w in weights), -baseline))
    return check("decision.optimality", [], "Independent cent-grid optimization: " + ", ".join(stages)
                 + ". Figures use the reconstructed evidence and assessed constraints.")
