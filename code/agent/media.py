"""Creative inspection bound to the delivered window (ADR D7).

inspect_media resolves (case, delivery, ad, asset, window) inside the case evidence boundary, decodes frames
from the original asset at original-content timestamps (OpenCV), builds one labelled contact sheet, and asks
the vision model a directed question. The MediaObservation keeps asset hash, requested bounds, actual decoded
timestamps and the observation text; approval/causal conclusions stay outside it.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from agent.evidence import DATASET_DIR, CaseEvidence
from agent.llm import Message, Provider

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
                "citing frame numbers. Quote on-screen text exactly. Never infer performance, approval or causality.")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fmt_ms(ms: int) -> str:
    s = ms / 1000
    return f"{int(s // 60):02d}:{s % 60:04.1f}" if ms % 1000 else f"{int(s // 60):02d}:{int(s % 60):02d}"


def extract_frames(video: Path, start_ms: int, end_ms: int, n: int = 8) -> list[tuple[int, np.ndarray]]:
    cap = cv2.VideoCapture(str(video))
    dur = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) / max(cap.get(cv2.CAP_PROP_FPS), 1e-6) * 1000)
    start_ms, end_ms = max(0, start_ms), min(end_ms, dur)
    pts = [start_ms + 80] + [int(start_ms + (end_ms - start_ms) * k / (n - 1)) for k in range(1, n - 1)] + [max(start_ms, end_ms - 80)]
    out = []
    for t in pts:
        cap.set(cv2.CAP_PROP_POS_MSEC, t)
        ok, frame = cap.read()
        if ok:
            out.append((int(cap.get(cv2.CAP_PROP_POS_MSEC)), frame))   # actual decoded timestamp
    cap.release()
    return out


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


def inspect_media(ev: CaseEvidence, provider: Provider, workdir: Path, *, ad_id: str, question: str,
                  delivery_id: Optional[str] = None, start_ms: Optional[int] = None, end_ms: Optional[int] = None,
                  frames: int = 8) -> dict:
    paths, window, basis = resolve_window(ev, ad_id, delivery_id, start_ms, end_ms)
    obs = {"ad_id": ad_id, "delivery_id": delivery_id, "basis": basis, "question": question,
           "assets": [{"path": str(p.relative_to(DATASET_DIR)).replace("\\", "/"), "sha256": _sha(p)} for p in paths]}
    if not paths:
        return obs | {"observation_id": None, "observation_text": "Text-only ad: no media asset.", "copy": ev.ads[ad_id]["ad_copy"]}
    workdir.mkdir(parents=True, exist_ok=True)
    if paths[0].suffix.lower() == ".mp4":
        w = window or (0, 10**9)
        fr = extract_frames(paths[0], w[0], w[1], frames)
        key = hashlib.sha256(f"{obs['assets'][0]['sha256']}:{w}:{frames}".encode()).hexdigest()[:16]
        sheet = contact_sheet(fr, workdir / f"sheet_{key}.jpg")
        obs |= {"requested_window_ms": list(w) if window else None, "frame_timestamps_ms": [t for t, _ in fr],
                "window_label": f"{fmt_ms(w[0])}–{fmt_ms(w[1])}" if window else "whole master (served window unknown)"}
        images, label = [sheet], f"Contact sheet of {len(fr)} frames from the ORIGINAL video {obs['assets'][0]['path']} " \
                                 f"between {obs['window_label']} (timestamps are from the start of the original video)."
        if basis == "master_unknown_window":
            label += " NOTE: the delivered window is unknown; this is the master, not necessarily what played."
    else:
        images, label = paths, f"{len(paths)} image(s) for {ad_id} in order (carousel order if several)."
        key = hashlib.sha256(":".join(a["sha256"] for a in obs["assets"]).encode()).hexdigest()[:16]
    res = provider.complete(MEDIA_SYSTEM, [Message(f"{label}\nAd copy: {ev.ads[ad_id]['ad_copy']!r}. CTA: {ev.ads[ad_id]['cta']!r}.\n"
                                                   f"Directed question: {question}", images)],
                            MEDIA_SCHEMA, role="media", case_id=ev.request.case_id)
    if res.status != "ok":
        return obs | {"observation_id": None, "error": res.error or res.status}
    qkey = hashlib.sha256(f"{key}:{question}".encode()).hexdigest()[:12]
    return obs | {"observation_id": f"media-obs:{qkey}"} | res.data
