"""Synthetic dataset builder: same SQLite schemas (copied from the release DDL), tiny controlled rows."""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from campaign_agent.evidence import DATASET_DIR, DBS

HEADER = ["case_id", "campaign_id", "question", "as_of", "decision_deadline", "budget_usd", "objective", "success_event",
          "outcome_value_usd", "incentive_cost_usd", "secondary_metric", "secondary_operator", "secondary_limit_pct"]


def _ddl(db: str) -> list[str]:
    c = sqlite3.connect((DATASET_DIR / f"{db}.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    return [r[0] for r in c.execute("SELECT sql FROM sqlite_master WHERE type='table'")]


def build(root: Path, tables: dict[str, list[dict]], requests: list[dict], briefs: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for db in DBS:
        p = root / f"{db}.sqlite"
        p.unlink(missing_ok=True)
        c = sqlite3.connect(p)
        for ddl in _ddl(db):
            c.execute(ddl)
        for row in tables.get(db, []):
            c.execute(f"INSERT INTO {db} ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        c.commit(); c.close()
    (root / "campaign_briefs").mkdir(exist_ok=True)
    for cid, text in (briefs or {"campaign_90": "# Synth\n\n- **Campaign ID** `campaign_90`\n"}).items():
        (root / "campaign_briefs" / f"{cid}.md").write_text(text, encoding="utf-8")
    with open(root / "requests.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, HEADER, lineterminator="\n")
        w.writeheader()
        for r in requests:
            w.writerow({k: r.get(k, "") for k in HEADER})
    return root


def request(**kw) -> dict:
    base = dict(case_id="case_900", campaign_id="campaign_90", question="Fund the best placement.", as_of="2026-05-10",
                decision_deadline="2026-05-12", budget_usd="100", objective="cost_per_outcome", success_event="sale",
                secondary_metric="return_rate", secondary_operator="<=", secondary_limit_pct="10")
    return base | kw


def scope(sid, case="case_900", eligible=1, cap=100.0, region="R1"):
    return dict(scope_id=sid, case_id=case, country="US", region=region, audience="a", platform="p", channel="c",
                device="mobile", os="iOS", language="en-US", age_band="18+", eligible=eligible if case else None,
                max_spend_usd=cap if case else None)


def ad(aid, source="campaign", campaign="campaign_90", copy="Buy now"):
    return dict(ad_id=aid, campaign_id=campaign, ad_copy=copy, cta="Shop", media_path="", ad_source=source, brand="B")


def delivery(did, sid, aid, spend=50.0, date="2026-05-01"):
    return dict(delivery_id=did, scope_id=sid, delivery_date=date, impressions=1000, clicks=50, interactions=60,
                video_starts=None, spend_usd=spend, ad_id=aid)


def outcome(rid, did, count, on="2026-05-03", event="sale", stage="outcome", settles=None, definition=None):
    return dict(report_id=rid, delivery_id=did, event=event, stage=stage, count=count, reported_on=on,
                settles_on=settles, measurement_definition=definition)


def secondary(rid, did, num, den, on="2026-05-04", metric="return_rate", window=3, settles=None):
    return dict(report_id=rid, delivery_id=did, metric=metric, numerator=num, denominator=den, window_days=window,
                reported_on=on, settles_on=settles)


def limit(lid, sid, aid, cap, eff="2026-05-01", rep="2026-05-01", reason="Approved.", capacity=None):
    return dict(limit_id=lid, scope_id=sid, ad_id=aid, max_spend_usd=cap, remaining_capacity=capacity,
                effective_on=eff, reported_on=rep, reason=reason)


def base_tables() -> dict[str, list[dict]]:
    """Two eligible scopes, two ads; ad_1 cheaper in S1, both pass the limit."""
    return {
        "case_scopes": [scope("scope_1", cap=60.0), scope("scope_2", cap=80.0, region="R2"), scope("scope_3", eligible=0, cap=None)],
        "ads": [ad("ad_1"), ad("ad_2"), ad("ad_9", source="peer")],
        "delivery_report": [delivery("delivery_1", "scope_1", "ad_1", 50.0), delivery("delivery_2", "scope_2", "ad_2", 40.0),
                            delivery("delivery_3", "scope_3", "ad_1", 30.0)],
        "outcome_reports": [outcome("outcome-report_1", "delivery_1", 10), outcome("outcome-report_2", "delivery_2", 5),
                            outcome("outcome-report_3", "delivery_3", 30)],
        "secondary_reports": [secondary("secondary-report_1", "delivery_1", 1, 20), secondary("secondary-report_2", "delivery_2", 1, 25),
                              secondary("secondary-report_3", "delivery_3", 0, 30)],
    }
