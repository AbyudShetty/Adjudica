"""Read-only, case-scoped, cutoff-isolated evidence layer.

Records published after `as_of` never enter a CaseEvidence; only an ID-level exclusion receipt is kept
(trace-only, never model-facing). Free-text fields are business evidence, never instructions.
"""
from __future__ import annotations

import csv
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from campaign_agent.contracts import Request, sha256_json

DATASET_DIR = Path(__file__).resolve().parents[1] / "dataset"
DBS = ["ab_tests", "ad_limits", "ads", "case_scopes", "delivery_report", "outcome_reports",
       "secondary_reports", "video_segment_metrics"]
# record-id prefix -> (table, key column)
ID_TABLES = {
    "scope": ("case_scopes", "scope_id"), "delivery": ("delivery_report", "delivery_id"),
    "outcome-report": ("outcome_reports", "report_id"), "secondary-report": ("secondary_reports", "report_id"),
    "ad-limit": ("ad_limits", "limit_id"), "ad": ("ads", "ad_id"), "ab-test": ("ab_tests", "comparison_id"),
    "video-segment": ("video_segment_metrics", "segment_report_id"),
}
DELIVERY_REF = re.compile(r"\bdelivery_\d+\b")


def id_prefix(record_id: str) -> str:
    return record_id.rsplit("_", 1)[0]


class Dataset:
    """Thread-safe read-only access to the release inputs."""

    def __init__(self, root: Path = DATASET_DIR):
        self.root = root
        self._local = threading.local()
        self.briefs = self._load_briefs()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(":memory:", uri=True, check_same_thread=False)
            c.row_factory = sqlite3.Row
            for db in DBS:
                c.execute(f"ATTACH DATABASE ? AS {db}", ((self.root / f"{db}.sqlite").resolve().as_uri() + "?mode=ro",))
            self._local.conn = c
        return c

    def q(self, sql: str, *params) -> list[dict]:
        return [dict(r) for r in self._conn().execute(sql, params)]

    def _load_briefs(self) -> dict[str, dict]:
        out = {}
        for p in sorted((self.root / "campaign_briefs").glob("*.md")):
            text = p.read_text(encoding="utf-8")
            m = re.search(r"`(campaign_\d+)`", text)
            if m:
                out[m.group(1)] = {"path": f"campaign_briefs/{p.name}", "text": text}
        return out

    def requests(self, filename: str) -> list[Request]:
        with open(self.root / filename, encoding="utf-8-sig", newline="") as f:
            return [Request.from_csv_row(r) for r in csv.DictReader(f)]

    def case_view(self, req: Request) -> "CaseEvidence":
        return build_case_evidence(self, req)


@dataclass
class CaseEvidence:
    request: Request
    brief: Optional[dict]
    scopes: dict[str, dict]
    deliveries: dict[str, dict]
    outcome_reports: list[dict]
    secondary_reports: list[dict]
    ad_limits: list[dict]
    ab_tests: list[dict]
    video_segments: list[dict]
    ads: dict[str, dict]
    peer: dict[str, Any]                         # {"deliveries":{}, "scopes":{}, "outcome_reports":[], "secondary_reports":[]}
    receipts: list[dict] = field(default_factory=list)   # trace-only

    @property
    def as_of(self) -> str:
        return self.request.as_of

    # ---- record index (visible only) ----
    def records(self) -> dict[str, dict]:
        idx: dict[str, dict] = {}
        idx.update(self.scopes)
        idx.update(self.deliveries)
        idx.update({a: r for a, r in self.ads.items()})
        for r in self.outcome_reports + self.secondary_reports:
            idx[r["report_id"]] = r
        for r in self.ad_limits:
            idx[r["limit_id"]] = r
        for r in self.video_segments:
            idx[r["segment_report_id"]] = r
        for cid in {r["comparison_id"] for r in self.ab_tests}:
            idx[cid] = {"comparison_id": cid, "arms": [r for r in self.ab_tests if r["comparison_id"] == cid]}
        idx.update(self.peer["deliveries"])
        idx.update(self.peer["scopes"])
        for r in self.peer["outcome_reports"] + self.peer["secondary_reports"]:
            idx[r["report_id"]] = r
        idx[self.request.case_id] = self.request.model_dump()
        if self.brief:
            idx[self.request.campaign_id] = {"brief": self.brief["text"]}
        return idx

    def get_record(self, record_id: str) -> Optional[dict]:
        """Tool: original visible record lookup. Unknown/future/foreign IDs return None (receipt logged)."""
        rec = self.records().get(record_id)
        self.receipts.append({"kind": "lookup", "id": record_id, "found": rec is not None})
        return rec

    def client_ads(self) -> dict[str, dict]:
        return {a: r for a, r in self.ads.items() if r["ad_source"] == "campaign"}

    def fingerprint(self) -> str:
        return sha256_json({k: getattr(self, k) for k in (
            "scopes", "deliveries", "outcome_reports", "secondary_reports", "ad_limits", "ab_tests",
            "video_segments", "ads", "peer")} | {"request": self.request.model_dump(), "brief": self.brief})


def _visible(rows: list[dict], as_of: str, table: str, receipts: list, date_col: str = "reported_on") -> list[dict]:
    keep = []
    for r in rows:
        if r[date_col] <= as_of:
            keep.append(r)
        else:  # excluded, never model-facing
            key = next(iter(r.values()))
            receipts.append({"kind": "excluded", "table": table, "id": key, "reason": "published_after_cutoff"})
    return keep


def build_case_evidence(ds: Dataset, req: Request) -> CaseEvidence:
    as_of, receipts = req.as_of, []
    scopes = {r["scope_id"]: r for r in ds.q("SELECT * FROM case_scopes WHERE case_id=? ORDER BY scope_id", req.case_id)}
    sids = list(scopes)
    ph = ",".join("?" * len(sids)) or "NULL"
    dels = _visible(ds.q(f"SELECT * FROM delivery_report WHERE scope_id IN ({ph}) ORDER BY delivery_id", *sids),
                    as_of, "delivery_report", receipts, "delivery_date")
    deliveries = {d["delivery_id"]: d for d in dels}
    dids = list(deliveries)
    dph = ",".join("?" * len(dids)) or "NULL"
    outs = _visible(ds.q(f"SELECT * FROM outcome_reports WHERE delivery_id IN ({dph}) ORDER BY report_id", *dids), as_of, "outcome_reports", receipts)
    secs = _visible(ds.q(f"SELECT * FROM secondary_reports WHERE delivery_id IN ({dph}) ORDER BY report_id", *dids), as_of, "secondary_reports", receipts)
    lims = _visible(ds.q(f"SELECT * FROM ad_limits WHERE scope_id IN ({ph}) ORDER BY limit_id", *sids), as_of, "ad_limits", receipts)
    segs = _visible(ds.q(f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({dph}) ORDER BY segment_report_id", *dids), as_of, "video_segment_metrics", receipts)
    # comparisons: complete membership of visible comparisons touching this case; flag foreign arms
    cmp_ids = sorted({r["comparison_id"] for r in ds.q(f"SELECT comparison_id FROM ab_tests WHERE delivery_id IN ({dph})", *dids)})
    cph = ",".join("?" * len(cmp_ids)) or "NULL"
    abs_ = _visible(ds.q(f"SELECT * FROM ab_tests WHERE comparison_id IN ({cph}) ORDER BY comparison_id, arm_id, delivery_id", *cmp_ids), as_of, "ab_tests", receipts)
    for r in abs_:
        r["in_case"] = r["delivery_id"] in deliveries
    ad_ids = {d["ad_id"] for d in dels} | {l["ad_id"] for l in lims}
    aph = ",".join("?" * len(ad_ids)) or "NULL"
    ads = {a["ad_id"]: a for a in ds.q(
        f"SELECT * FROM ads WHERE (ad_id IN ({aph}) AND campaign_id=?) OR (ad_source='peer' AND campaign_id=?)",
        *ad_ids, req.campaign_id, req.campaign_id)}
    for a in ad_ids - set(ads):
        receipts.append({"kind": "excluded", "table": "ads", "id": a, "reason": "not_in_campaign_catalog"})

    # explicitly referenced deliveries: own case -> already present; null-case scope -> peer research; else reject
    peer = {"deliveries": {}, "scopes": {}, "outcome_reports": [], "secondary_reports": []}
    for ref in sorted(set(DELIVERY_REF.findall(req.question))):
        if ref in deliveries:
            continue
        row = ds.q("SELECT d.*, s.case_id AS _case FROM delivery_report d JOIN case_scopes s USING(scope_id) WHERE delivery_id=?", ref)
        if not row:
            receipts.append({"kind": "rejected_reference", "id": ref, "reason": "unknown"})
            continue
        d = row[0]
        if d.pop("_case") is not None:
            receipts.append({"kind": "rejected_reference", "id": ref, "reason": "other_case"})
            continue
        if d["delivery_date"] > as_of:
            receipts.append({"kind": "rejected_reference", "id": ref, "reason": "delivered_after_cutoff"})
            continue
        peer["deliveries"][ref] = d
        peer["scopes"][d["scope_id"]] = ds.q("SELECT * FROM case_scopes WHERE scope_id=?", d["scope_id"])[0]
        peer["outcome_reports"] += _visible(ds.q("SELECT * FROM outcome_reports WHERE delivery_id=?", ref), as_of, "outcome_reports", receipts)
        peer["secondary_reports"] += _visible(ds.q("SELECT * FROM secondary_reports WHERE delivery_id=?", ref), as_of, "secondary_reports", receipts)
        if d["ad_id"] not in ads:
            ads.update({a["ad_id"]: a for a in ds.q("SELECT * FROM ads WHERE ad_id=? AND ad_source='peer'", d["ad_id"])})
    brief = ds.briefs.get(req.campaign_id)
    receipts.append({"kind": "retrieved", "scopes": len(scopes), "deliveries": len(deliveries), "outcome_reports": len(outs),
                     "secondary_reports": len(secs), "ad_limits": len(lims), "ab_tests": len(abs_), "segments": len(segs),
                     "ads": len(ads), "peer_deliveries": len(peer["deliveries"]), "brief": brief["path"] if brief else None})
    return CaseEvidence(req, brief, scopes, deliveries, outs, secs, lims, abs_, segs, ads, peer, receipts)
