"""Separate literal inventory rules from relative creative relevance."""

import re

from campaign_planner.evidence.creative_location import LOCATION_CONFLICT, LOCKED_LOCATION_CONFLICT

LOCATION_BLOCKERS = {LOCATION_CONFLICT, LOCKED_LOCATION_CONFLICT}


def body_language(ad):
    text = ad["ad_copy"] or ""
    if re.search(r"[\u0c00-\u0c7f]", text):
        return "Telugu"
    if text.isascii() or re.search(r"[A-Za-z]{3}", text):
        return "English"
    return "unknown"


def proof(x, packet, inspect):
    """Identify the served content and any non-negotiable format constraints."""
    ad = x["ad"]
    paths = ad["media_path"].splitlines()
    spec = x["spec"].lower()
    copy = ad["ad_copy"] or ""
    ids = x["metric"]["delivery_ids"]
    segments = [v for v in packet["video_segment_metrics"] if v["delivery_id"] in ids]
    notes = []
    for pos, path in enumerate(paths, 1):
        observation = inspect(dict(ad, media_path=path), segments)
        if observation:
            notes.append((f"card {pos}: " if len(paths) > 1 else "") + observation)
    failures = []
    if "caption-only" in spec or "temporary text placement" in spec:
        if paths:
            failures.append("attachments prohibited")
    if "exactly one image" in spec and (
        len(paths) != 1 or not paths[0].lower().endswith((".jpg", ".jpeg", ".png"))
    ):
        failures.append("requires one still")
    if "gallery" in spec and len(paths) < 2:
        failures.append("requires multiple cards")
    duration = re.search(r"maximum (\d+(?:\.\d+)?)-second", spec)
    if duration:
        if not segments or max(v["segment_end_ms"] for v in segments) - min(
            v["segment_start_ms"] for v in segments
        ) > 1000 * float(duration[1]):
            failures.append("playback length exceeds or lacks slot clearance")
    if "video clearance" in spec and not any(path.endswith(".mp4") for path in paths):
        failures.append("video required")
    lang = re.search(r"(english|telugu) body copy", spec)
    if lang and body_language(ad).lower() != lang[1]:
        failures.append("wrong body language")
    if "no checklist" in spec and "checklist" in copy.lower():
        failures.append("checklist excluded")
    if "with checklist" in spec and "checklist" not in copy.lower():
        failures.append("missing checklist")
    if "with no " in spec:
        prohibited = re.search(r"with no “([^”]+)”", spec)
        if prohibited and prohibited[1] in " ".join(notes).lower():
            failures.append("excluded wording on cover")
    # Match explicit button names to the catalog rather than the caption.
    for a in packet["ads"]:
        cta = a["cta"]
        if (
            cta
            and cta.lower() in spec
            and len(cta.split()) >= 2
            and (ad["cta"] or "").lower() != cta.lower()
        ):
            failures.append("different CTA required")
            break
    if (
        not paths
        or lang
        or "wording" in spec
        or "caption" in spec
        or "copy" in spec
        or not x["limit"]
    ):
        if copy:
            prefix = body_language(ad) + " body" if lang else "copy"
            notes.append(prefix + " “" + copy.strip().replace("\n", " / ") + "”")
    if ad["cta"]:
        notes.append("button “" + ad["cta"] + "”")
    if not paths:
        notes.append("no attachment")
    return {"evidence": " · ".join(notes), "failures": failures, "assets": len(paths)}


def choose(matches):
    """A failed hard constraint cannot be outweighed by keyword overlap."""
    candidates = [x for x in matches if not LOCATION_BLOCKERS.intersection(x["issues"])]
    allowed = [x for x in candidates if not x["proof"]["failures"]]
    score = max((x["fit"] for x in allowed), default=0)
    for x in candidates:
        if x not in allowed or not score or x["fit"] < score:
            if "placement mismatch" not in x["issues"]:
                x["issues"].append("placement mismatch")
