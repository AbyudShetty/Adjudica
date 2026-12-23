"""Media resolution is bound to the case boundary and the delivered window (sample case_01, no model)."""
import os

import pytest

from campaign_agent.llm import AntigravityCLIProvider
from campaign_agent.media import extract_frames, fmt_ms, inspect_media, resolve_window


def test_delivered_window_resolution_and_boundaries(ds, sample_requests):
    ev = ds.case_view(sample_requests["case_01"])
    paths, window, basis = resolve_window(ev, "ad_13", "delivery_03", None, None)
    assert basis == "delivered_window_from_segments" and window == (0, 10005) and paths[0].suffix == ".mp4"
    _, w2, b2 = resolve_window(ev, "ad_13", "delivery_03", 3000, 4000)
    assert (w2, b2) == ((3000, 4000), "requested_window")
    _, w3, b3 = resolve_window(ev, "ad_13", None, None, None)
    assert w3 is None and b3 == "master_unknown_window"            # never silently equated with the served window
    assert resolve_window(ev, "ad_12", None, None, None)[2].startswith("no_media")
    with pytest.raises(ValueError):
        resolve_window(ev, "ad_13", "delivery_04", None, None)     # delivery_04 ran ad_12, not ad_13
    with pytest.raises(ValueError):
        resolve_window(ev, "ad_999", None, None, None)


def test_frames_come_from_requested_window(ds, sample_requests):
    ev = ds.case_view(sample_requests["case_01"])
    paths, _, _ = resolve_window(ev, "ad_13", "delivery_03", 3000, 4000)
    ts = [t for t, _ in extract_frames(paths[0], 3000, 4000, n=4)]
    assert len(ts) == 4 and all(2900 <= t <= 4100 for t in ts)
    assert fmt_ms(3000) == "00:03" and fmt_ms(7800) == "00:07.8"


@pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="live model smoke test (set RUN_LIVE=1)")
def test_text_only_provider_is_never_asked_to_inspect_images(ds, sample_requests, tmp_path):
    ev = ds.case_view(sample_requests["case_01"])
    provider = AntigravityCLIProvider(exe="agy-not-installed")   # images=False; any model call would raise
    obs = inspect_media(ev, provider, tmp_path, ad_id="ad_13", delivery_id="delivery_03", question="Is a product shown?")
    assert obs["observation_status"] == "failed" and "cannot inspect images" in obs["error"] and obs["observation_id"] is None


def test_live_provider_smoke():
    from campaign_agent.evidence import DATASET_DIR
    from campaign_agent.llm import ClaudeCLIProvider, Message
    p = ClaudeCLIProvider("claude-sonnet-5-5")
    img = next((DATASET_DIR / "media" / "dunkin").glob("*.jpg"))
    r = p.complete("Return JSON only.", [Message("n = 2+3", [img])], {"type": "object", "properties": {"n": {"type": "integer"}},
                                                                       "required": ["n"]}, role="smoke", case_id=None)
    assert r.status == "ok" and r.data == {"n": 5} and r.usage.get("output_tokens")
