"""Evidence obligations: deterministic detection of decisions/claims that depend on observable media.

An obligation names WHAT must be observed (ad, delivery, delivered window) and WHY (purpose + verbatim trigger).
Purposes:
  eligibility   - a signed limit/approval in force at the cutoff states a content requirement -> the pair's
                  funding decision must be grounded on an observation of the footage that played.
  treatment     - a completed comparison's design says the treatment must be verified from the creative.
  creative_claim- the request asks for creative details (timestamps, image details, footage, framing ...).
Detection is cue-based (general wording classes, no case ids); it is a trigger for investigation, not a verdict.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from campaign_agent.evidence import CaseEvidence
from campaign_agent.spec import DecisionSpec, effective_limit

# nouns "still"/"cut" count only after a determiner or modifier (the adverb "still" must not trigger)
_NOUN = r"(?:(?:the|this|that|which|winning|current|new|booth|video|shorter|longer|edited|same)\s+(?:still|cut)s?)"
MEDIA_CUE = re.compile(r"\b(?:footage|actually played|played|playback|frame|shot|scene|" + _NOUN + r"|image|photo|picture|visual|"
                       r"framing|framed|crop|caption|on-screen|overlay|visible|view|side-on|profile|close-up|render|camera|wearer|"
                       r"animation|demo shown|shows?|showing)\b", re.I)
REQUEST_CUE = re.compile(r"\b(?:timestamp|image detail|footage|actually played|playback|frame|shot|scene|" + _NOUN + r"|image|photo|"
                         r"visual|framing|crop|caption|on-screen|overlay|opening|render|look at the|read the actual|actual creative|"
                         r"peer creative)\b", re.I)
TREATMENT_CUE = re.compile(r"\b(?:verify the treatment|playback window|ad catalog|footage|presentation|visual|shot|framing|image|"
                           + _NOUN + r")\b", re.I)
AD_REF = re.compile(r"\bad_\d+\b")
MAX_OBLIGATIONS = 4


@dataclass
class EvidenceObligation:
    id: str
    purpose: str                      # eligibility | treatment | creative_claim
    ad_id: str
    scope_id: Optional[str]
    delivery_id: Optional[str]
    window_ms: Optional[tuple[int, int]]
    question: str
    trigger: dict                     # {source_type, source_id, field, quote}
    satisfied_by: list[str] = field(default_factory=list)
    status: str = "open"              # open | satisfied | failed

    def as_dict(self) -> dict:
        return {"id": self.id, "purpose": self.purpose, "ad_id": self.ad_id, "scope_id": self.scope_id,
                "delivery_id": self.delivery_id, "window_ms": list(self.window_ms) if self.window_ms else None,
                "question": self.question, "trigger": self.trigger, "satisfied_by": self.satisfied_by, "status": self.status}


def _has_media(ev: CaseEvidence, ad_id: str) -> bool:
    return bool((ev.ads.get(ad_id) or {}).get("media_path", "").strip())


def _window(ev: CaseEvidence, delivery_id: Optional[str]) -> Optional[tuple[int, int]]:
    segs = [s for s in ev.video_segments if s["delivery_id"] == delivery_id]
    return (min(s["segment_start_ms"] for s in segs), max(s["segment_end_ms"] for s in segs)) if segs else None


def _snippet(text: str, m: re.Match, width: int = 220) -> str:
    a, b = max(0, m.start() - width // 2), min(len(text), m.end() + width // 2)
    return text[a:b].strip()


REQUIREMENT_WORD = re.compile(r"\b(?:requires?|required|needs?|must|cannot|can't|insufficient|only|accepts?|exactly|maximum|excluded|"
                              r"does not (?:satisfy|meet|fit|qualify|establish)|do not establish|not (?:satisfy|allowed|cleared|approved)|cleared (?:only|for)|"
                              r"sold|keep|reserved|available if|actually played|apply the limit|show the|shown in|must show)\b", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
DATED_CLAUSE = re.compile(r"\b20\d\d-\d\d-\d\d\b")


def _content_requirement(reason: str) -> Optional[re.Match]:
    """First media cue in a sentence that is not a dated (clearance / scheduling-date) clause; the match is on `reason`."""
    pos = 0
    for sent in SENT_SPLIT.split(reason):
        start = reason.index(sent, pos)
        pos = start + len(sent)
        if DATED_CLAUSE.search(sent) or not REQUIREMENT_WORD.search(sent):
            continue   # scheduling clauses and mere mentions ("the existing cut remains approved") state no content requirement
        if m := MEDIA_CUE.search(reason, start, pos):
            return m
    return None


def detect(ev: CaseEvidence) -> list[EvidenceObligation]:
    out: list[EvidenceObligation] = []
    seen: set = set()

    def add(purpose, ad_id, scope_id, delivery_id, question, trigger):
        # a still image has no playback window: one observation of the asset covers every delivery of that ad
        is_image = _has_media(ev, ad_id) and not ev.ads[ad_id]["media_path"].strip().splitlines()[0].strip().lower().endswith(".mp4")
        k = (purpose, ad_id, None if is_image else delivery_id)
        if k in seen or not _has_media(ev, ad_id):
            return
        seen.add(k)
        out.append(EvidenceObligation(f"evob:{len(out) + 1}", purpose, ad_id, scope_id, delivery_id, _window(ev, delivery_id),
                                      question, trigger))

    # 1. eligibility: limits in force at the cutoff that state a content requirement
    for (a, s) in sorted({(l["ad_id"], l["scope_id"]) for l in ev.ad_limits}):
        lim = effective_limit([l for l in ev.ad_limits if l["ad_id"] == a and l["scope_id"] == s], ev.as_of)
        if lim is None or (m := _content_requirement(lim["reason"] or "")) is None:
            continue
        dels = [d for d in ev.deliveries.values() if d["ad_id"] == a and d["scope_id"] == s] or [None]
        for d in dels:
            add("eligibility", a, s, d["delivery_id"] if d else None,
                f"Placement requirement (verbatim): \"{lim['reason']}\". For the content actually shown in these frames, state feature by "
                "feature whether each required element is visible (yes/no/unclear) with frame numbers.",
                {"source_type": "record", "source_id": lim["limit_id"], "field": "reason", "quote": _snippet(lim["reason"], m)})
    # 2. treatment identity of completed comparisons
    for r in ev.ab_tests:
        txt = f"{r['changed_element']} {r['held_fixed']}"
        if not r.get("in_case") or not (m := TREATMENT_CUE.search(txt)):
            continue
        d = ev.deliveries.get(r["delivery_id"])
        if d:
            fld = "changed_element" if TREATMENT_CUE.search(r["changed_element"]) else "held_fixed"
            add("treatment", d["ad_id"], d["scope_id"], d["delivery_id"],
                f"Describe what this arm actually showed (subject, framing/orientation, setting, product visibility, on-screen text) so the "
                f"two arms of {r['comparison_id']} can be compared. Design note: \"{r['changed_element']}\"",
                {"source_type": "record", "source_id": r["comparison_id"], "field": fld, "quote": _snippet(r[fld], TREATMENT_CUE.search(r[fld]))})
    # 3. creative claims requested by the client
    q = ev.request.question
    if m := REQUEST_CUE.search(q):
        trig = {"source_type": "request", "source_id": ev.request.case_id, "field": "question", "quote": _snippet(q, m)}
        named = [a for a in dict.fromkeys(AD_REF.findall(q)) if a in ev.ads]
        named += [a for a, r in ev.ads.items() if r["ad_source"] == "peer" and r["brand"].lower() in q.lower() and a not in named]
        targets: list[tuple[str, Optional[str]]] = []
        for a in named:
            ds = [d for d in list(ev.deliveries.values()) + list(ev.peer["deliveries"].values()) if d["ad_id"] == a]
            ds_seg = [d for d in ds if _window(ev, d["delivery_id"])]
            targets.append((a, (ds_seg or ds or [{"delivery_id": None}])[0]["delivery_id"]))
        if not targets:   # unnamed: delivered windows with segment evidence first, then highest-spend client media ads
            seg_dels = sorted({s["delivery_id"] for s in ev.video_segments if s["delivery_id"] in ev.deliveries})
            targets = [(ev.deliveries[d]["ad_id"], d) for d in seg_dels][:2]
            if not targets:
                elig = sorted((d for d in ev.deliveries.values() if ev.scopes[d["scope_id"]]["eligible"] == 1
                               and ev.ads.get(d["ad_id"], {}).get("ad_source") == "campaign" and _has_media(ev, d["ad_id"])),
                              key=lambda d: (-d["spend_usd"], d["delivery_id"]))
                targets = [(d["ad_id"], d["delivery_id"]) for d in elig][:2]
        for a, d in targets:
            add("creative_claim", a, ev.deliveries[d]["scope_id"] if d in ev.deliveries else None, d,
                f"For the client question \"{q[:400]}\": describe the scene, people/product, framing, on-screen text and CTA moments "
                "with frame numbers, so creative claims and recommended edits can cite what was actually shown.", trig)
    prio = {"eligibility": 0, "treatment": 1, "creative_claim": 2}
    return sorted(out, key=lambda o: (prio[o.purpose], o.id))[:MAX_OBLIGATIONS]


def _relevant(feature: str | None, ob: EvidenceObligation) -> bool:
    """The answered feature must share a word stem with the requirement that triggered the obligation (lenient: 5-letter prefixes)."""
    stems = lambda s: {w[:5] for w in re.findall(r"[a-z]{4,}", (s or "").lower())} - {"video", "image", "shown", "visib", "frame", "which", "there", "their", "that", "this", "with", "from"}
    return bool(stems(feature) & stems((ob.trigger or {}).get("quote")))


def covers(obs: dict, ob: EvidenceObligation) -> bool:
    if obs.get("ad_id") != ob.ad_id or obs.get("extraction_status") != "ok" or obs.get("observation_status") != "ok":
        return False
    if ob.purpose == "eligibility" and obs.get("extraction_status") == "ok" and obs.get("features") is not None             and not any(f.get("present") in ("yes", "no") and _relevant(f.get("feature"), ob) for f in obs["features"]):
        return False   # an answer about an unrelated feature, or "unclear" throughout, establishes nothing; the pair stays held
    if ob.purpose == "eligibility" and obs.get("features") is None:
        return False
    if ob.delivery_id and obs.get("delivery_id") != ob.delivery_id:
        return False
    if ob.window_ms and obs.get("requested_window_ms"):
        w = obs["requested_window_ms"]
        return w[0] <= ob.window_ms[0] + 100 and w[1] >= ob.window_ms[1] - 100
    if ob.purpose == "eligibility" and obs.get("requested_window_ms") and not ob.window_ms:
        return False   # a video whose served window is unknown cannot certify what played; only images are window-free
    return True


def update(obligations: list[EvidenceObligation], media_obs: dict) -> None:
    for ob in obligations:
        ob.satisfied_by = [oid for oid, o in media_obs.items() if covers(o, ob)]
        failed = [o for o in media_obs.values() if o.get("ad_id") == ob.ad_id and o.get("observation_status") == "failed"]
        ob.status = "satisfied" if ob.satisfied_by else ("failed" if failed else "open")


def grounded(spec: DecisionSpec, ob: EvidenceObligation) -> bool:
    """Eligibility decisions must cite a satisfying observation somewhere in the spec."""
    ids = set(ob.satisfied_by)
    for coll in (spec.obligations, spec.prohibitions, spec.assessments, spec.spend_caps, spec.min_evidence):
        for item in coll:
            if any(r.source_type == "media" and r.source_id in ids for r in item.sources):
                return True
    return False
