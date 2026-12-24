"""Independent checks for additive contracts/1.1 receipts."""

from collections import Counter
from fractions import Fraction
from hashlib import sha256
from math import ceil, floor
import re

from .common import Check, allocations, check, digest, equal, matches, number, within
from .decisions import applicable_limits, latest_metric, measurements
from .evidence import source_refs
from .semantics import experiment_expectations, timestamps

HASH = re.compile(r"[0-9a-f]{64}")
ATTEMPT = re.compile(r"att-[0-9a-f]{16}")


def evidence_digest(dataset, evidence):
    tables = evidence.tables
    view = {}
    for label, field in (("scopes", "scope_id"), ("deliveries", "delivery_id")):
        view[label] = {r[field]: r for r in tables[label]}
    peer_deliveries = {r["delivery_id"]: r for r in tables["peer_deliveries"]}
    view["peer"] = {"deliveries": peer_deliveries, "scopes": {
        r["scope_id"]: r for d in peer_deliveries.values()
        for r in dataset.query("SELECT * FROM case_scopes WHERE scope_id=?", d["scope_id"])
    }}
    for label in ("outcome_reports", "secondary_reports"):
        view[label] = sorted((r for r in tables[label] if r["delivery_id"] not in peer_deliveries),
                             key=lambda r: r["report_id"])
        view["peer"][label] = [r for did in sorted(peer_deliveries) for r in tables[label] if r["delivery_id"] == did]
    view["ad_limits"] = sorted(tables["ad_limits"], key=lambda r: r["limit_id"])
    view["video_segments"] = sorted((r for r in tables["video_segments"] if r["delivery_id"] not in peer_deliveries),
                                    key=lambda r: r["segment_report_id"])
    view["ab_tests"] = sorted((dict(r, in_case=r["delivery_id"] in view["deliveries"]) for r in tables["ab_tests"]),
                              key=lambda r: (r["comparison_id"], r["arm_id"], r["delivery_id"]))
    ad_ids = {r["ad_id"] for r in view["deliveries"].values()} | {r["ad_id"] for r in view["ad_limits"]}
    view["ads"] = {k: v for k, v in evidence.catalog.items() if k in ad_ids or v["ad_source"] == "peer"}
    view["request"] = evidence.request
    view["brief"] = {"path": evidence.brief_path, "text": evidence.brief} if evidence.brief_path else None
    return digest(view)


def report_selection(evidence, payload):
    request = evidence.request
    errors = []
    observed = {}
    for pair, entries in payload.get("report_selection", {}).items():
        for item in entries:
            key = pair, item["delivery_id"], item["series"]
            if key in observed:
                errors.append(f"duplicate selection {key}")
            observed[key] = item
    expected = set()
    for pair, deliveries in evidence.placements.items():
        for delivery in deliveries:
            did = delivery["delivery_id"]
            for table, label, field, value in (
                ("outcome_reports", "outcome", "event", "count"),
                ("secondary_reports", "secondary", "metric", "numerator"),
            ):
                name = request["success_event" if label == "outcome" else "secondary_metric"]
                rows = [r for r in evidence.tables[table] if r["delivery_id"] == did
                        and r[field] == name and (label != "outcome" or r["stage"] == "outcome")]
                key = "|".join(pair), did, f"{label}:{name}"
                expected.add(key)
                if key not in observed:
                    errors.append(f"missing selection {key}")
                    continue
                item = observed[key]
                selected, _ = latest_metric(rows, value)
                selected_id = selected["report_id"] if selected else None
                if item.get("selected") != selected_id:
                    errors.append(f"{key} selects {item.get('selected')} where independent authority selects {selected_id}")
                rejected = item.get("rejected", [])
                actual = [(r["report_id"], r["reported_on"]) for r in rejected if r.get("reason")]
                want = [(r["report_id"], r["reported_on"]) for r in rows if r["report_id"] != item.get("selected")]
                if Counter(actual) != Counter(want) or not item.get("reason"):
                    errors.append(f"incomplete or out-of-series selection explanation for {key}")
    if observed.keys() - expected or not payload.get("pooling_policy"):
        errors.append("unexpected report series or missing pooling policy")
    return check("receipts.report_selection", errors, "Selected and rejected visible snapshots match independently reconstructed series.")


def attempt_links(case, events):
    links, errors = {}, []
    for p in events.get("llm_call", []):
        ids = p.get("attempt_ids", [])
        rows = p.get("attempts", [])
        if not ids or ids != [r.get("attempt_id") for r in rows] or p.get("call_id", ids[-1]) != ids[-1]:
            errors.append(f"{case}: incomplete inference attempt lineage")
        for a in rows:
            key = a.get("attempt_id")
            if key in links:
                errors.append(f"{case}: duplicate attempt {key}")
            links[key] = {"case_id": case, "provider": p.get("provider"), "model": p.get("model"),
                          "status": a.get("status"), "latency_ms": a.get("latency_ms"),
                          "prompt_sha256": p.get("prompt_sha256"), "schema_sha256": p.get("schema_sha256")}
            # Retry phases were historically labeled interpret/synthesize in the ledger.
            if p.get("role") != "repair":
                links[key]["role"] = p.get("role")
            else:
                links[key]["allowed_roles"] = {"repair", "interpret", "synthesize"}
            if key == p.get("call_id", ids[-1] if ids else None):
                links[key]["cache_hit"] = p.get("cache_hit")
                links[key]["resolved_model"] = p.get("resolved_model")
                for k, v in p.get("usage", {}).items():
                    if k.endswith("_tokens") or k == "cost_usd":
                        links[key]["cost_usd_reported" if k == "cost_usd" else k] = v
    for p in events.get("media_observation", []):
        o = p.get("observation", {})
        ids = o.get("model_attempt_ids", [])
        for key in ids:
            if key in links:
                errors.append(f"{case}: reused vision attempt {key}")
            links[key] = {"case_id": case, "role": "media", "provider": o.get("provider"), "model": o.get("model")}
        if ids and o.get("observation_status") == "ok":
            links[ids[-1]]["status"] = "ok"
    return links, errors


def reconcile_attempts(records, links):
    errors = []
    ledger = {}
    for row in records:
        key = row.get("attempt_id")
        if not ATTEMPT.fullmatch(key or "") or row["call_id"] != key or key in ledger:
            errors.append(f"invalid or reused immutable attempt ID {key}")
            continue
        ledger[key] = row
        if any(not HASH.fullmatch(row.get(field) or "") for field in ("prompt_sha256", "schema_sha256")):
            errors.append(f"{key}: missing request hashes")
        if row["cache_hit"] != (row.get("cache_origin") == "dev_cache"):
            errors.append(f"{key}: cache origin mismatch")
    for key, expected in links.items():
        if key not in ledger:
            errors.append(f"trace attempt absent from ledger: {key}")
            continue
        for field, value in expected.items():
            if field == "allowed_roles":
                if ledger[key]["role"] not in value:
                    errors.append(f"{key}: ledger role is incompatible with a repair event")
                continue
            if value is not None and not equal(ledger[key].get(field), value):
                errors.append(f"{key}: usage {field} differs from trace")
    # A failed/in-flight call can reach the durable ledger before any trace event.
    unlinked = sorted(ledger.keys() - links.keys())
    errors.extend(f"successful attempt has no trace provenance: {key}" for key in unlinked if ledger[key]["status"] == "ok")
    return errors, [f"unsuccessful attempt has no surviving trace event: {key}" for key in unlinked if ledger[key]["status"] != "ok"]


def media_receipts(root, evidence, row, spec, result, events):
    errors = []
    records = evidence.records
    entries = [p.get("observation", {}) for p in events["media_observation"]]
    receipts = {}
    for o in entries:
        key, ad, did = (o.get(k) for k in ("observation_id", "ad_id", "delivery_id"))
        if (not re.fullmatch(r"media-obs:[0-9a-f]{12}", key or "") or key in receipts
                or o.get("schema") != "media-observation/1"):
            errors.append(f"invalid or duplicate observation ID {key}")
            continue
        receipts[key] = o
        catalog = evidence.catalog.get(ad, {})
        # A catalog still can inspire a peer creative without a delivered cohort.
        catalog_only = did is None and bool(catalog) and o.get("purpose") == "creative_claim"
        if not catalog_only and not any(d.get("ad_id") == ad for d in records.get(did, [])):
            errors.append(f"{key}: delivery does not belong to the observed ad")
        paths = (catalog.get("media_path") or "").splitlines()
        assets = o.get("assets", [])
        if [a["path"] for a in assets] != paths and (assets or o.get("extraction_status") == "ok"):
            errors.append(f"{key}: assets or carousel order differ from catalog")
        for a in assets:
            try:
                if sha256(within(root, a["path"]).read_bytes()).hexdigest() != a["sha256"]:
                    errors.append(f"{key}: asset hash mismatch")
            except (OSError, ValueError):
                errors.append(f"{key}: asset unavailable")
        frames = o.get("frames", [])
        frame_ids = {f["frame_id"] for f in frames}
        if len(frame_ids) != len(frames) or any(not f.startswith(key + "#") for f in frame_ids):
            errors.append(f"{key}: missing, duplicate or foreign frame identifiers")
        if o.get("observation_status") == "ok" and (
            o.get("extraction_status") != "ok" or not frames or not o.get("model_attempt_ids")
            or not o.get("provider") or not o.get("model")
            or (o.get("basis") != "image" and not HASH.fullmatch(o.get("contact_sheet_sha256") or ""))
        ):
            errors.append(f"{key}: successful observation lacks extraction or vision provenance")
        if o.get("basis") != "image" and o.get("extraction_status") == "ok":
            start, end = o["requested_window_ms"]
            if not 0 <= start < end <= o["video_duration_ms"]:
                errors.append(f"{key}: illegal video window")
            segments = [s for s in evidence.tables["video_segments"] if s["delivery_id"] == did
                        and s["segment_start_ms"] < end and s["segment_end_ms"] > start]
            if set(o.get("segment_ids", [])) != {s["segment_report_id"] for s in segments}:
                errors.append(f"{key}: segment overlap or ownership mismatch")
            for f in frames:
                requested, decoded = f.get("requested_ms"), f.get("decoded_ms")
                if requested is None or decoded is None or not start <= requested <= end or not start <= decoded <= end:
                    errors.append(f"{key}: frame omitted its timing or escaped the window")
        frame_indices = {f.get("index") for f in frames}
        if len(frame_indices) != len(frames) or frame_indices != set(range(1, 1 + len(frames))):
            errors.append(f"{key}: invalid frame index sequence")
        if o.get("basis") == "image" and [f.get("asset") for f in frames] != paths:
            errors.append(f"{key}: still frames do not preserve the catalog assets")
        for feature in o.get("features", []):
            if set(feature.get("frames") or []) - (frame_ids | frame_indices):
                errors.append(f"{key}: feature cites an unrecorded frame")
    stored = result.get("media_observations")
    if stored != entries and {o.get("observation_id"): o for o in (stored or [])} != receipts:
        errors.append("case checkpoint media differs from trace")
    cited = {r["source_id"] for r in source_refs(spec) if r["source_type"] == "media"}
    for item in row["creative_recommendations_json"]:
        times = timestamps(item.get("reference") or "")
        windows = []
        for key in item.get("media_observation_ids", []):
            o = receipts.get(key, {})
            if o.get("ad_id") != item.get("ad_variant_id") or o.get("observation_status") != "ok":
                errors.append(f"{key}: creative uses an observation of the wrong ad or a failed extraction")
            elif o.get("requested_window_ms"):
                windows.append(o["requested_window_ms"])
        if times and windows and any(not any(lo <= t <= hi for lo, hi in windows) for t in times):
            errors.append("creative reference timestamp falls outside linked observation windows")
    for event in events["evidence_obligations"]:
        if event.get("phase") != "final":
            continue
        for item in event.get("obligations", []):
            if item.get("purpose") != "eligibility":
                continue
            good = []
            for key in item.get("satisfied_by", []):
                o = receipts.get(key, {})
                window = item.get("window_ms")
                covered = o.get("requested_window_ms") or []
                if (o.get("observation_status") == "ok" and o.get("delivery_id") == item.get("delivery_id")
                        and o.get("ad_id") == item.get("ad_id") and key in cited
                        and (o.get("basis") == "image" or bool(window and covered
                             and covered[0] <= window[0] and covered[1] >= window[1]))):
                    good.append(key)
            if item.get("status") == "satisfied" and not good:
                errors.append(f"{item['id']}: claimed eligibility support lacks a scoped, cited window")
            if not good and (item.get("ad_id"), item.get("scope_id")) in allocations(row):
                errors.append(f"{item['id']}: allocation funds a placement with unverified visual eligibility")
    return check("receipts.media", list(dict.fromkeys(errors)),
                 "Asset, case/delivery, frame windows, structured citation and vision links checked. Visual truth is assessed independently.")


def booking_receipts(evidence, spec, result, events, problem):
    errors = []
    plan = result.get("plan") or {}
    opt = next(iter(events["optimization"]), {})
    verified = next(iter(events["plan_verified"]), {})
    selected = plan.get("selected_options", [])
    if selected != verified.get("selected_options", []):
        errors.append("trace and checkpoint select different options")
    compiled = {r["option_id"]: r for r in opt.get("booking_options", [])}
    if len(compiled) != len(opt.get("booking_options", [])):
        errors.append("duplicate compiled options")
    expected = {c.option: c for c in problem.choices if c.option}
    if compiled.keys() != expected.keys():
        errors.append(f"optimizer option set differs from independently eligible options: {sorted(compiled.keys() ^ expected.keys())}")
    for receipt in list(compiled.values()) + selected:
        option = expected.get(receipt["option_id"])
        if option is None:
            errors.append(f"unverifiable booking {receipt['option_id']}")
            continue
        actual = Counter((c["ad_id"], c["scope_id"], number(c["spend"]), number(c["outcomes"]),
                          number(c["num"] or 0), number(c["den"] or 0))
                         for c in receipt["components"])
        target = Counter((*p.key, p.cost, p.outcomes, p.numerator, p.denominator) for p in option.parts())
        if actual != target or not equal(receipt["price"], option.cost):
            errors.append(f"booking {option.option} component spends or projections differ")
        if "projected_outcomes" in receipt and not equal(receipt["projected_outcomes"], option.outcomes):
            errors.append(f"booking {option.option} total projected outcomes differ")
        if "projected_net" in receipt and evidence.request["objective"] == "net_value" and not equal(receipt["projected_net"], option.net):
            errors.append(f"booking {option.option} projected net differs")
    current = applicable_limits(evidence)
    for receipt in opt.get("capacity_receipts", []):
        if "limit_id" in receipt:
            record = current.get(tuple(receipt["pair"]), {})
            if (record.get("limit_id") != receipt["limit_id"] or record.get("remaining_capacity") != receipt.get("remaining_capacity")
                    or not equal(receipt.get("dollar_cap_applied"), record.get("max_spend_usd"))
                    or receipt.get("status") != "unconverted"):
                errors.append(f"capacity receipt {receipt['limit_id']} disagrees with current raw limit")
    return check("receipts.booking", errors, "Booking vectors and selected options reconcile with independent coefficients and current capacity records.")


FIELD = re.compile(r"(creative|comparison|evidence)\[(\d+)\]\.(\w+)(?:\[(\d+)\])?")


def claim_checks(evidence, row, spec, result, events, history):
    errors, unknown = [], set()
    receipts = result.get("claims")
    if not isinstance(receipts, list) or len(events["claims"]) != 1 or events["claims"][0].get("receipts") != receipts:
        return [check("receipts.claims", ["missing or mismatched claim receipt list"], "")]
    records, request = evidence.records, evidence.request
    alloc = allocations(row)
    limits = applicable_limits(evidence)
    scope = {r["scope_id"]: r for r in evidence.tables["scopes"]}
    deliveries = {r["delivery_id"]: r for r in evidence.tables["deliveries"] + evidence.tables["peer_deliveries"]}
    visible = set(records) | {o["observation_id"] for o in result.get("media_observations", [])}
    for c in receipts:
        field, s, entity, value = (c[k] for k in ("field", "statistic", "entity", "value"))
        sources = c.get("sources", [])
        prefix = f"{field}/{c.get('fact_id')} ({s})"
        allowed_basis = {
            "secondary_limit_pct": "request", "budget_usd": "request", "allocation_usd": "plan",
            "secondary_rate_pct": "observed", "secondary_rate_if_numerator_plus_1_pct": "derived",
            "secondary_rate_if_numerator_minus_1_pct": "derived", "funnel_count": "observed",
        }
        if s in allowed_basis and c.get("basis") != allowed_basis[s]:
            errors.append(f"{prefix}: incorrect evidentiary basis")
        if not sources or set(sources) - visible or entity.get("case", request["case_id"]) != request["case_id"]:
            errors.append(f"{prefix}: invalid evidence identity")
            continue
        target = FIELD.fullmatch(field)
        if target:
            table = {"creative": "creative_recommendations_json", "comparison": "comparisons_json", "evidence": "evidence_refs_json"}[target[1]]
            entries = row[table]
            if int(target[2]) >= len(entries) or target[3] not in entries[int(target[2])]:
                errors.append(f"{prefix}: receipt field does not exist")
                continue
            entry = entries[int(target[2])]
            if target[1] == "evidence" and entry["source_id"] not in sources and entry["source_id"] not in entity.values():
                errors.append(f"{prefix}: detail is bound to a different record")
            rendered = entry[target[3]]
            if target[4] is not None:
                index = int(target[4])
                if not isinstance(rendered, list) or index >= len(rendered):
                    errors.append(f"{prefix}: list receipt field does not exist")
                    continue
                rendered = rendered[index]
        elif field not in {"rationale", "evidence.core"}:
            errors.append(f"{prefix}: unknown field")
            continue
        else:
            rendered = row["rationale"] if field == "rationale" else ""
        if type(value) in {int, float} and field != "evidence.core" and not numeric_rendered(value, rendered):
            errors.append(f"{prefix}: value does not appear in the referenced output field")
        ad, sc = entity.get("ad_id"), entity.get("scope_id")
        did = entity.get("delivery_id")
        key = ad, sc
        if did and (did not in deliveries or (ad and deliveries[did]["ad_id"] != ad)
                    or (sc and deliveries[did]["scope_id"] != sc)):
            errors.append(f"{prefix}: mismatched delivery identity")
            continue
        if sc in scope and entity.get("region", scope[sc]["region"]) != scope[sc]["region"]:
            errors.append(f"{prefix}: mismatched region")
        metric = history.get(key)
        if s.endswith("_ineligible_scope") and sc in scope and scope[sc]["eligible"] == 0:
            ds = [d for d in deliveries.values() if d["scope_id"] == sc and d["ad_id"] == ad]
            metric = measurements(evidence, {key: ds}, spec).get(key) if ds else None
            s = s.removesuffix("_ineligible_scope")
        if s.startswith("arm_") and "arm_id" in entity:
            ds = [deliveries[r["delivery_id"]] for r in evidence.tables["ab_tests"]
                  if r["comparison_id"] == entity.get("comparison_id") and r["arm_id"] == entity["arm_id"]]
            if not ds or (did and did not in {d["delivery_id"] for d in ds}):
                errors.append(f"{prefix}: wrong comparison arm")
                continue
            metric = measurements(evidence, {key: ds}, spec)[key]
            s = s.removeprefix("arm_")
        expected, supporting, unit = claim_value(s, entity, request, metric, records, sources, alloc, limits, scope, evidence)
        if expected is UNSUPPORTED:
            unknown.add(c["statistic"])
            continue
        if (unit and c.get("unit") != unit or supporting and not set(sources) & set(supporting)
                or entity.get("metric", request["secondary_metric"]) != request["secondary_metric"] and s.startswith("secondary_")
                or entity.get("operator", request["secondary_operator"]) != request["secondary_operator"]
                or not equal(value, round(expected, 2) if isinstance(expected, Fraction) else expected)):
            errors.append(f"{prefix}: value, unit, scope, comparator or source mismatch; expected {expected}")
        # Check an explicit single placement in the local clause without guessing at multi-entity comparisons.
        if ad and sc and type(value) in {int, float} and isinstance(rendered, str):
            clauses = [clause for clause in split_clauses(rendered) if numeric_rendered(value, clause)]
            if len(clauses) == 1:
                ads = set(re.findall(r"\bad_\d+\b", clauses[0]))
                scopes_here = set(re.findall(r"\bscope_\d+\b", clauses[0]))
                # "$4.54 against $6.19 for ad_93": a placement named next to ITS OWN receipted value makes the clause a comparison
                compared = [r["entity"] for r in receipts if r["field"] == field and r is not c and r["entity"].get("ad_id")
                            and type(r["value"]) in {int, float} and numeric_rendered(r["value"], clauses[0])]
                compared_ads = {e["ad_id"] for e in compared}
                compared_scopes = {e.get("scope_id") for e in compared}
                if (len(ads) == 1 and ad not in ads and not ads <= compared_ads) or (
                        len(scopes_here) == 1 and sc not in scopes_here and not scopes_here <= compared_scopes):
                    errors.append(f"{prefix}: rendered clause identifies another placement")
    checks = [check("receipts.claims", errors, "Recognized receipt statistics independently recomputed and bound to evidence.")]
    if unknown:
        checks.append(Check("receipts.additional_statistics", "warn", "Require semantic review of statistics outside the deterministic verifier: "
                            + ", ".join(sorted(unknown)), severity="medium", mandatory=False))
    return checks


def unresolved_output(row):
    found = []
    for field in ("rationale", "creative_recommendations_json", "comparisons_json", "evidence_refs_json"):
        if re.search(r"\{\{\s*F\d+\s*\}\}|\[\s*(?:insert|timestamp placeholder)\b", str(row[field]), re.I):
            found.append(f"unresolved placeholder in {field}")
    return check("output.rendered_claims", found, "No unresolved fact placeholders in submitted prose.")


UNSUPPORTED = object()


def split_clauses(text):
    # A decimal point is never followed by whitespace, so "$6.22. Next" ends a sentence after a number too.
    return re.split(r";|\n|\.(?=\s)", text)


def numeric_rendered(value, text):
    if not isinstance(text, str):
        return False
    cleaned = re.sub(r"\b(?:ad|case|scope|campaign|delivery|arm)_\d+\b|[a-z-]+-report_\d+\b", "", text)
    candidates = re.findall(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?", cleaned)
    return any(equal(t.replace(",", "").rstrip(","), number(value)) for t in candidates)


def claim_value(s, entity, request, m, records, sources, alloc, limits, scopes, evidence):
    ad, sc = entity.get("ad_id"), entity.get("scope_id")
    total = sum(alloc.values())
    budget = number(request["budget_usd"])
    limit = number(request["secondary_limit_pct"])
    balance = budget - total
    key = ad, sc
    if s in {"budget_usd", "secondary_limit_pct", "decision_deadline", "as_of", "outcome_value_usd"}:
        value = request.get(s)
        unit = "percent" if s == "secondary_limit_pct" else "USD" if s.endswith("_usd") else "date"
        return (number(value) if value is not None and unit != "date" else value), [request["case_id"]], unit
    if s in {"allocation_usd", "allocated_total_usd", "unallocated_usd", "test_available_for_test_usd"}:
        return {"allocation_usd": alloc.get(key, 0), "allocated_total_usd": total,
                "unallocated_usd": balance, "test_available_for_test_usd": balance}[s], (), "USD"
    if s in {"test_estimated_cost_usd", "test_per_arm_usd", "test_shortfall_usd",
             "test_per_arm_affordable_usd", "test_arms", "test_fits_budget"}:
        prices, fees, _, _ = experiment_expectations(evidence)
        if len(prices) == 1 and len(fees) <= 1:
            price = next(iter(prices))
            total = 2 * price + next(iter(fees), 0)
            value, unit = {
                "test_estimated_cost_usd": (total, "USD"), "test_per_arm_usd": (price, "USD"),
                "test_shortfall_usd": (max(0, total - balance), "USD"),
                "test_per_arm_affordable_usd": (max(0, balance - next(iter(fees), 0)) / 2, "USD"),
                "test_arms": (2, "count"), "test_fits_budget": (total <= balance, "bool"),
            }[s]
            return value, (), unit
    if s.startswith("scope_") and sc in scopes and scopes[sc]["max_spend_usd"] is not None:
        cap = number(scopes[sc]["max_spend_usd"])
        return cap - (sum(v for (_, scope), v in alloc.items() if sc == scope) if "after_plan" in s else 0), [sc], "USD"
    if s.startswith("ad_limit_") and key in limits and limits[key]["max_spend_usd"] is not None:
        r = limits[key]
        return number(r["max_spend_usd"]) - (alloc.get(key, 0) if "after_plan" in s else 0), [r["limit_id"]], "USD"
    source_rows = [r for k in sources for r in records.get(k, [])]
    if s == "funnel_count":
        matches_rows = [r for r in source_rows if r.get("stage") == "funnel" and r.get("event") == entity.get("event")
                        and r.get("delivery_id") == entity.get("delivery_id")]
        newest, _ = latest_metric(matches_rows, "count")
        if newest is None and matches_rows:   # a placeholder/superseded report has no authority, but its recorded value is still what it says
            newest = max(matches_rows, key=lambda r: r["reported_on"])
        return newest["count"] if newest else None, (), "count"
    if s == "pending_report_settles_on" and m:
        dates = {r["settles_on"] for r in source_rows if r.get("settles_on") and r.get("report_id") in m.sources}
        return max(dates) if dates else None, m.sources, "date"
    if s.startswith("segment_"):
        segment = entity.get("segment_id")
        r = next((r for r in source_rows if r.get("segment_report_id") == segment
                  and r.get("delivery_id") == entity.get("delivery_id")), {})
        col = s.removeprefix("segment_")
        if col in r:
            return r[col], [segment], "count"
        if col == "cta_per_100_playbacks" and r.get("playbacks_at_start") and r.get("cta_clicks") is not None:
            return Fraction(100 * r["cta_clicks"], r["playbacks_at_start"]), [segment], "per_100"
    if m:
        n, d = m.numerator, m.denominator
        values = {"spend_usd": (m.spend, "USD"), "qualifying_outcomes": (m.outcomes, "count"),
                  "secondary_numerator": (n, "count"), "secondary_denominator": (d, "count"),
                  "secondary_rate_pct": (m.rate, "percent"), "net_value": (m.primary, "USD")}
        if m.spend and m.outcomes is not None:
            values["outcomes_per_100_usd"] = 100 * m.outcomes / m.spend, "per_100_usd"
            if m.outcomes:
                values["cost_per_outcome"] = m.spend / m.outcomes, "USD"
            if request["objective"] == "net_value" and m.primary is not None:
                values["net_value_per_usd"] = m.primary / m.spend, "USD"
        if d:
            values.update(secondary_rate_if_numerator_plus_1_pct=(Fraction(100 * (n + 1), d), "percent"),
                          secondary_rate_if_numerator_minus_1_pct=(Fraction(100 * (n - 1), d), "percent"),
                          secondary_complement_pct=(100 - m.rate, "percent"),
                          secondary_max_numerator_within_limit=(floor(limit * d / 100), "count"),
                          secondary_min_numerator_for_limit=(ceil(limit * d / 100), "count"),
                          secondary_margin_to_limit_pp=((limit - m.rate) if request["secondary_operator"] == "<=" else (m.rate - limit), "pp"),
                          meets_limit=(matches(request["secondary_operator"], m.rate, limit), "bool"))
        if s in values:
            value, unit = values[s]
            supporting = [i for i in m.sources if (
                i.startswith("secondary-report_") if s.startswith("secondary_") or s == "meets_limit"
                else i.startswith("outcome-report_"))]
            if s == "spend_usd":
                supporting = [r["delivery_id"] for r in evidence.tables["deliveries"] if (r["ad_id"], r["scope_id"]) == key]
            return value, supporting, unit
    return UNSUPPORTED, (), None
