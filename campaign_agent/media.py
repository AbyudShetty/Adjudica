"""Creative inspection bound to the delivered window (ADR D7), with structured observation receipts.

inspect_media resolves (case, delivery, ad, asset, window) inside the case evidence boundary, decodes frames
from the ORIGINAL asset at original-content timestamps (OpenCV), builds one labelled contact sheet, and asks
the vision model a directed question. The receipt (contracts/1.1 `media_observation`) records the asset
hashes, ad/delivery/segment ids, requested window, each frame's requested and decoded timestamp and frame id,
extraction status, the observation and its uncertainty. Approval / causal conclusions stay outside it.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from campaign_agent.evidence import DATASET_DIR, CaseEvidence
from campaign_agent.llm import Message, Provider

MEDIA_SCHEMA = {
    "type": "object",
    "properties": {
        "observation_text": {"type": "string"},
        "features": {"type": "array", "items": {"type": "object", "properties": {
            "feature": {"type": "string"}, "present": {"type": "string", "enum": ["yes", "no", "unclear"]},
            "frames": {"type": "array", "items": {"type": "integer"}}}, "required": ["feature", "present"]}},
        "visible_text": {"type": "array", "items": {"type": "string"}},
        "uncertainty": {"type": "string"},
    },
    "required": ["observation_text", "features", "uncertainty"],
}
MEDIA_SYSTEM = ("You inspect advertising creatives. Describe only what is visible in the provided frames (labelled with frame "
                "number and original-video timestamp) or images. Answer the directed question feature by feature: yes / no / unclear, "
                "citing frame numbers. Quote on-screen text exactly. Sparse frames cannot prove absence across a whole window: say "
                "'unclear' rather than 'no' when a feature could appear between sampled frames. Never infer performance, approval "
                "or causality.")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fmt_ms(ms: int) -> str:
    s = ms / 1000
    return f"{int(s // 60):02d}:{s % 60:04.1f}" if ms % 1000 else f"{int(s // 60):02d}:{int(s % 60):02d}"


def video_duration_ms(video: Path) -> int:
    cap = cv2.VideoCapture(str(video))
    d = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) / max(cap.get(cv2.CAP_PROP_FPS), 1e-6) * 1000)
    cap.release()
    return d


def sample_points(start_ms: int, end_ms: int, n: int, extra: tuple[int, ...] = ()) -> list[int]:
    """Window bounds (inset by 80 ms), evenly spaced interior points, and explicit boundaries (e.g. segment edges)."""
    pts = {start_ms + 80, max(start_ms, end_ms - 80)}
    pts |= {int(start_ms + (end_ms - start_ms) * k / (n - 1)) for k in range(1, n - 1)}
    pts |= {min(max(e, start_ms), end_ms) for e in extra}
    return sorted(pts)


def extract_frames_ex(video: Path, points_ms: list[int]) -> list[dict]:
    cap = cv2.VideoCapture(str(video))
    fps = max(cap.get(cv2.CAP_PROP_FPS), 1e-6)
    out = []
    for t in points_ms:
        cap.set(cv2.CAP_PROP_POS_MSEC, t)
        ok, frame = cap.read()
        if ok:   # POS_MSEC after read points at the next frame; the decoded frame is one frame earlier
            out.append({"requested_ms": t, "decoded_ms": max(0, int(cap.get(cv2.CAP_PROP_POS_MSEC) - 1000 / fps)), "frame": frame})
    cap.release()
    return out


def extract_frames(video: Path, start_ms: int, end_ms: int, n: int = 8) -> list[tuple[int, np.ndarray]]:
    end_ms = min(end_ms, video_duration_ms(video))
    return [(f["decoded_ms"], f["frame"]) for f in extract_frames_ex(video, sample_points(max(0, start_ms), end_ms, n))]


def contact_sheet(frames: list[tuple[int, np.ndarray]], out: Path, cell_w: int = 360) -> Path:
    cells = []
    for i, (ts, f) in enumerate(frames, 1):
        h, w = f.shape[:2]
        c = cv2.resize(f, (cell_w, int(h * cell_w / w)))
        cv2.rectangle(c, (0, 0), (cell_w, 26), (0, 0, 0), -1)
        cv2.putText(c, f"#{i}  t={ts / 1000:.2f}s", (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
        cells.append(c)
    hmax = max(c.shape[0] for c in cells)
    cells = [cv2.copyMakeBorder(c, 0, hmax - c.shape[0], 0, 0, cv2.BORDER_CONSTANT) for c in cells]
    cols = 4
    while len(cells) % cols:
        cells.append(np.zeros_like(cells[0]))
    grid = np.vstack([np.hstack(cells[r:r + cols]) for r in range(0, len(cells), cols)])
    cv2.imwrite(str(out), grid, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return out


def resolve_window(ev: CaseEvidence, ad_id: str, delivery_id: Optional[str], start_ms: Optional[int], end_ms: Optional[int]):
    """Returns (asset paths, window, basis) or raises ValueError for out-of-boundary requests."""
    ad = ev.ads.get(ad_id)
    if ad is None:
        raise ValueError(f"{ad_id} is not in this case's evidence")
    paths = [DATASET_DIR / p for p in (ad["media_path"] or "").split("\n") if p.strip()]
    if not paths:
        return [], None, "no_media (text-only ad)"
    if delivery_id is not None:
        d = ev.deliveries.get(delivery_id) or ev.peer["deliveries"].get(delivery_id)
        if d is None or d["ad_id"] != ad_id:
            raise ValueError(f"{delivery_id} is not a visible delivery of {ad_id} in this case")
    if paths[0].suffix.lower() != ".mp4":
        return paths, None, "image"
    if start_ms is None or end_ms is None:
        segs = [s for s in ev.video_segments if s["delivery_id"] == delivery_id] if delivery_id else []
        if segs:
            return paths, (min(s["segment_start_ms"] for s in segs), max(s["segment_end_ms"] for s in segs)), "delivered_window_from_segments"
        return paths, None, "master_unknown_window"
    if end_ms <= start_ms:
        raise ValueError("end_ms must exceed start_ms")
    return paths, (int(start_ms), int(end_ms)), "requested_window"


def _can_see(provider: Provider) -> bool:
    try:
        return provider.capabilities().images
    except NotImplementedError:   # test doubles without a capability declaration
        return True


def inspect_media(ev: CaseEvidence, provider: Provider, workdir: Path, *, ad_id: str, question: str,
                  delivery_id: Optional[str] = None, start_ms: Optional[int] = None, end_ms: Optional[int] = None,
                  frames: int = 8, purpose: str = "creative_claim", origin: str = "model") -> dict:
    paths, window, basis = resolve_window(ev, ad_id, delivery_id, start_ms, end_ms)
    obs = {"schema": "media-observation/1", "ad_id": ad_id, "delivery_id": delivery_id, "basis": basis, "purpose": purpose,
           "origin": origin, "question": question,
           "assets": [{"path": str(p.relative_to(DATASET_DIR)).replace("\\", "/"), "sha256": _sha(p)} for p in paths]}
    if not paths:
        return obs | {"observation_id": None, "extraction_status": "no_media", "observation_text": "Text-only ad: no media asset.",
                      "copy": ev.ads[ad_id]["ad_copy"]}
    if not _can_see(provider):   # never ask a text-only provider to "look": it would return an empty, plausible-looking observation
        return obs | {"observation_id": None, "extraction_status": "ok", "observation_status": "failed",
                      "error": f"provider {provider.name} cannot inspect images"}
    workdir.mkdir(parents=True, exist_ok=True)
    if paths[0].suffix.lower() == ".mp4":
        dur = video_duration_ms(paths[0])
        w = window or (0, dur)
        w = (max(0, w[0]), min(w[1], dur))
        segs = [s for s in ev.video_segments if s["delivery_id"] == delivery_id
                and s["segment_start_ms"] < w[1] and s["segment_end_ms"] > w[0]] if delivery_id else []
        edges = tuple(e for s in segs for e in (s["segment_start_ms"] + 80, s["segment_end_ms"] - 80))
        fr = extract_frames_ex(paths[0], sample_points(w[0], w[1], frames, edges))
        if not fr:
            return obs | {"observation_id": None, "extraction_status": "failed", "requested_window_ms": list(w)}
        key = hashlib.sha256(f"{obs['assets'][0]['sha256']}:{w}:{[f['requested_ms'] for f in fr]}".encode()).hexdigest()[:16]
        sheet = contact_sheet([(f["decoded_ms"], f["frame"]) for f in fr], workdir / f"sheet_{key}.jpg")
        qkey = hashlib.sha256(f"{key}:{delivery_id}:{ad_id}:{question}".encode()).hexdigest()[:12]
        obs |= {"requested_window_ms": list(w), "window_label": f"{fmt_ms(w[0])}–{fmt_ms(w[1])}",
                "video_duration_ms": dur, "segment_ids": [s["segment_report_id"] for s in segs],
                "frames": [{"frame_id": f"media-obs:{qkey}#f{i}", "index": i, "requested_ms": f["requested_ms"],
                            "decoded_ms": f["decoded_ms"]} for i, f in enumerate(fr, 1)],
                "contact_sheet_sha256": _sha(sheet)}
        images = [sheet]
        label = (f"Contact sheet of {len(fr)} frames from the ORIGINAL video {obs['assets'][0]['path']} between "
                 f"{obs['window_label']} (timestamps are from the start of the original video; frame #i labels).")
        if basis == "master_unknown_window":
            label += " NOTE: the delivered window is unknown; this is the master, not necessarily what played."
    else:
        images = paths
        key = hashlib.sha256(":".join(a["sha256"] for a in obs["assets"]).encode()).hexdigest()[:16]
        qkey = hashlib.sha256(f"{key}:{delivery_id}:{ad_id}:{question}".encode()).hexdigest()[:12]   # per delivery: receipts must not collide
        obs["frames"] = [{"frame_id": f"media-obs:{qkey}#img{i}", "index": i, "asset": a["path"]} for i, a in enumerate(obs["assets"], 1)]
        label = f"{len(paths)} image(s) for {ad_id} in order (carousel order if several; image #i = position i)."
    res = provider.complete(MEDIA_SYSTEM, [Message(f"{label}\nAd copy: {ev.ads[ad_id]['ad_copy']!r}. CTA: {ev.ads[ad_id]['cta']!r}.\n"
                                                   f"Directed question: {question}", images)],
                            MEDIA_SCHEMA, role="media", case_id=ev.request.case_id)
    obs |= {"observation_id": f"media-obs:{qkey}", "model_attempt_ids": [a["attempt_id"] for a in res.attempts],
            "provider": provider.name, "model": provider.model}
    if res.status != "ok":
        return obs | {"extraction_status": "ok", "observation_status": "failed", "error": res.error or res.status}
    return obs | {"extraction_status": "ok", "observation_status": "ok"} | res.data
