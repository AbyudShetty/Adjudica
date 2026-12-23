from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
import re
import sqlite3

from .common import check

TABLES = {
    "scopes": ("case_scopes", "scope_id"),
    "deliveries": ("delivery_report", "delivery_id"),
    "outcome_reports": ("outcome_reports", "report_id"),
    "secondary_reports": ("secondary_reports", "report_id"),
    "ad_limits": ("ad_limits", "limit_id"),
    "ab_tests": ("ab_tests", "comparison_id"),
    "video_segments": ("video_segment_metrics", "segment_report_id"),
    "ads": ("ads", "ad_id"),
    "peer_deliveries": ("delivery_report", "delivery_id"),
}
RECORD_ID = re.compile(
    r"\b(?:case_|campaign_|scope_|delivery_|ad_|outcome-report_|secondary-report_|ad-limit_|ab-test_|video-segment_)\d+\b"
)
DELIVERY_ID = re.compile(r"\bdelivery_\d+\b")
AD_ID = re.compile(r"\bad_\d+\b")


@dataclass
class Evidence:
    request: dict
    brief_path: str
    brief: str
    tables: dict
    catalog: dict
    excluded: dict
    comparison_gaps: frozenset

    @property
    def records(self):
        records = defaultdict(list)
        for label, rows in self.tables.items():
            for row in rows:
                records[row[TABLES[label][1]]].append(row)
        for key, ad in self.catalog.items():
            if key not in records:
                records[key].append(ad)
        records[self.request["case_id"]].append(self.request)
        records[self.request["campaign_id"]].append({"text": self.brief, "brief": self.brief})
        return records

    @property
    def placements(self):
        scopes = {s["scope_id"] for s in self.tables["scopes"] if s["eligible"] == 1}
        grouped = defaultdict(list)
        for row in self.tables["deliveries"]:
            ad = self.catalog.get(row["ad_id"])
            if row["scope_id"] in scopes and ad and ad["ad_source"] == "campaign":
                grouped[(row["ad_id"], row["scope_id"])].append(row)
        return dict(grouped)


class Dataset:
    def __init__(self, root):
        self.root = root
        self.db = sqlite3.connect(":memory:", uri=True)
        self.db.row_factory = sqlite3.Row
        self.briefs = {}
        for table in {name for name, _ in TABLES.values()}:
            path = (root / f"{table}.sqlite").resolve()
            self.db.execute(f"ATTACH DATABASE ? AS {table}", (path.as_uri() + "?mode=ro",))
        for file in sorted((root / "campaign_briefs").glob("*.md")):
            body = file.read_text(encoding="utf-8-sig")
            match = re.search(r"`(campaign_\d+)`", body)
            if match:
                if match[1] in self.briefs:
                    raise ValueError(f"duplicate brief for {match[1]}")
                self.briefs[match[1]] = file.relative_to(root).as_posix(), body

    def close(self):
        self.db.close()

    def query(self, sql, *args):
        with closing(self.db.execute(sql, args)) as cursor:
            return [dict(row) for row in cursor]

    def case(self, request):
        case_id, cutoff, campaign = (request[key] for key in ("case_id", "as_of", "campaign_id"))
        brief_path, brief = self.briefs.get(campaign, ("", ""))
        tables = {key: [] for key in TABLES}
        excluded = {}
        scopes = self.query("SELECT * FROM case_scopes WHERE case_id=?", case_id)
        tables["scopes"] = scopes
        scope_ids = {s["scope_id"] for s in scopes}
        catalog = {a["ad_id"]: a for a in self.query("SELECT * FROM ads WHERE campaign_id=?", campaign)}
        deliveries = self.query(
            "SELECT d.* FROM delivery_report d JOIN case_scopes s ON d.scope_id=s.scope_id WHERE s.case_id=?",
            case_id,
        )
        for ref in sorted(set(DELIVERY_ID.findall(request["question"]))):
            for item in self.query(
                "SELECT d.*, s.case_id FROM delivery_report d JOIN case_scopes s USING(scope_id) WHERE d.delivery_id=?",
                ref,
            ):
                owner = item.pop("case_id")
                if owner is None and catalog.get(item["ad_id"], {}).get("ad_source") == "peer":
                    if item["delivery_date"] <= cutoff:
                        tables["peer_deliveries"].append(item)
                    else:
                        excluded[ref] = "peer delivery after cutoff"
                elif owner != case_id:
                    excluded[ref] = "cross-case delivery"
        for row in deliveries:
            if row["delivery_date"] > cutoff:
                excluded[row["delivery_id"]] = "delivery after cutoff"
            elif row["ad_id"] not in catalog:
                excluded[row["delivery_id"]] = "delivery ad outside case campaign"
            else:
                tables["deliveries"].append(row)
        known_deliveries = {d["delivery_id"] for k in ("deliveries", "peer_deliveries") for d in tables[k]}
        wanted_ads = {d["ad_id"] for k in ("deliveries", "peer_deliveries") for d in tables[k]}
        wanted_ads |= set(AD_ID.findall(request["question"])) & catalog.keys()
        candidates = self._by_ids("ad_limits", "scope_id", scope_ids)
        comparisons = set()
        for label in ("outcome_reports", "secondary_reports", "ad_limits", "ab_tests", "video_segments"):
            table, record_id = TABLES[label]
            records = candidates if label == "ad_limits" else self._by_ids(table, "delivery_id", known_deliveries)
            for row in records:
                if label == "ab_tests":
                    comparisons.add(row["comparison_id"])
                elif row["reported_on"] > cutoff:
                    excluded[row[record_id]] = "published after cutoff"
                else:
                    tables[label].append(row)
                    if label == "ad_limits":
                        wanted_ads.add(row["ad_id"])
        gaps = set()
        for comparison in sorted(comparisons):
            members = self._by_ids("ab_tests", "comparison_id", {comparison})
            for row in members:
                if row["delivery_id"] in known_deliveries and row["reported_on"] <= cutoff:
                    tables["ab_tests"].append(row)
                else:
                    gaps.add(comparison)
            if not any(r["comparison_id"] == comparison for r in tables["ab_tests"]):
                excluded[comparison] = "no visible arm rows"
        tables["ads"] = [catalog[key] for key in sorted(wanted_ads & catalog.keys())]
        return Evidence(request, brief_path, brief, tables, catalog, excluded, frozenset(gaps))

    def _by_ids(self, table, column, ids):
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        return self.query(f"SELECT * FROM {table} WHERE {column} IN ({placeholders})", *sorted(ids))


def verify_retrieval(evidence, by_type):
    problems = []
    leaks = []
    entries = by_type["evidence_compiled"]
    receipt_ids = set()
    if not entries or not isinstance(entries[0].get("visible_ids"), dict):
        return check("evidence.completeness", ["visible record manifest is absent"], "",
                     severity="critical")
    receipt = entries[0]
    actual = receipt["visible_ids"]
    for label, rows in evidence.tables.items():
        key = TABLES[label][1]
        expected = {r[key] for r in rows}
        observed = actual.get(label)
        if not isinstance(observed, list) or any(not isinstance(i, str) for i in observed):
            problems.append(f"{label} visible IDs are missing or malformed")
            continue
        present = set(observed)
        receipt_ids |= present
        allowed = evidence.catalog.keys() if label == "ads" else expected
        if expected - present:
            problems.append(f"{label} missing {sorted(expected - present)}")
        if present - allowed:
            leaks.append(f"{label} contains out-of-scope or post-cutoff IDs {sorted(present - allowed)}")
    if actual.keys() - evidence.tables.keys():
        problems.append(f"unexpected evidence tables: {sorted(actual.keys() - evidence.tables.keys())}")
    if not evidence.brief_path or receipt.get("brief_path") != evidence.brief_path:
        problems.append("campaign brief retrieval does not match the original brief")
    excluded = {
        item.get("id") for event in by_type["evidence_excluded"]
        for item in event.get("receipts", []) if isinstance(item, dict)
    }
    if receipt_ids & excluded:
        leaks.append(f"excluded records also provided as evidence: {sorted(receipt_ids & excluded)}")
    visible = evidence.records
    for payload in by_type["tool_result"]:
        for ref in payload.get("record_ids", []):
            if ref not in visible:
                leaks.append(f"tool returned invisible or foreign record {ref}")
        for ref in RECORD_ID.findall(str(payload.get("summary", ""))):
            if ref in evidence.excluded:
                leaks.append(f"tool result exposed excluded record {ref}")
    return check("evidence.completeness", problems + leaks,
                 "Retrieved IDs match independent case and publication joins.", severity="critical")


def normalize_quote(value):
    return " ".join(str(value).replace("’", "'").replace("“", '"').replace("”", '"').split()).casefold()


def source_refs(value):
    if isinstance(value, dict):
        if {"source_id", "source_type"} <= value.keys():
            yield value
        else:
            for child in value.values():
                yield from source_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from source_refs(child)


def verify_sources(evidence, row, spec, by_type):
    visible = evidence.records
    request = evidence.request
    problems = []
    observations = {
        event["observation_id"] for event in by_type["tool_result"]
        if event.get("ok") and isinstance(event.get("observation_id"), str)
    }
    structured = {p["observation"]["observation_id"]: p["observation"] for p in by_type["media_observation"]
                  if isinstance(p.get("observation"), dict) and p["observation"].get("observation_id")}
    observations |= structured.keys()
    output_refs = row["evidence_refs_json"]
    if not output_refs:
        problems.append("no evidence references supplied")
    output_ids = {r["source_id"] for r in output_refs}
    for ref in output_ids:
        if ref not in visible and ref not in observations:
            problems.append(f"output cites invisible or unknown record {ref}")
    for item in row["creative_recommendations_json"]:
        if item.get("ad_variant_id") is not None and item["ad_variant_id"] not in evidence.catalog:
            problems.append(f"creative cites unrelated ad {item['ad_variant_id']}")
        ref = item.get("source_id")
        if ref and ref not in visible and ref not in observations:
            problems.append(f"creative source {ref} is invisible or unknown")
        if ref and item.get("ad_variant_id") and ref.startswith(("ad_", "video-segment_", "delivery_")):
            related = []
            for record in visible.get(ref, []):
                if "ad_id" in record:
                    related.append(record["ad_id"])
                elif record.get("delivery_id"):
                    related.extend(x["ad_id"] for x in visible.get(record["delivery_id"], []))
            if related and item["ad_variant_id"] not in related:
                problems.append(f"creative source {ref} belongs to a different ad")
    for ref in source_refs(spec):
        origin, key = ref["source_type"], ref["source_id"]
        field, quote = ref.get("field"), ref.get("quote")
        if origin == "calc":
            if not any(p.get("observation_id") == key or key in p.get("record_ids", [])
                       for p in by_type["tool_result"] if p.get("ok")):
                problems.append(f"unresolvable calculator receipt {key}")
            continue
        if origin == "media":
            if key not in observations:
                problems.append(f"unresolvable media receipt {key}")
            elif quote and key in structured and normalize_quote(quote) not in normalize_quote(
                structured[key].get("observation_text") or ""
            ):
                problems.append(f"{key} quote is absent from structured observation")
            elif quote and key not in structured and not any(
                p.get("observation_id") == key and normalize_quote(quote) in normalize_quote(p.get("summary", ""))
                for p in by_type["tool_result"]
            ):
                problems.append(f"{key} quote is absent from linked media receipt")
            continue
        candidates = visible.get(key, [])
        allowed = (
            key == request["case_id"] if origin == "request" else
            key == request["campaign_id"] and bool(evidence.brief) if origin == "brief" else
            key not in {request["case_id"], request["campaign_id"]}
        )
        if not candidates or not allowed:
            problems.append(f"decision specification cites invalid {origin} source {key}")
        elif quote and not any(
            normalize_quote(quote) in normalize_quote(r.get(field, "")) if field else
            any(normalize_quote(quote) in normalize_quote(v) for v in r.values() if v is not None)
            for r in candidates
        ):
            problems.append(f"{key}.{field or '*'} does not contain the quoted evidence")
    return check("evidence.references", list(dict.fromkeys(problems)),
                 "Citation IDs, case ownership and literal source spans checked.", severity="critical")
