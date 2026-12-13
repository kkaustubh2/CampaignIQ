"""Compare verified storefront artwork to the location cleared for this buy."""

import hashlib
import json
import re
from pathlib import Path

from campaign_planner.paths import DATA

MEDIA_EVIDENCE = json.loads(Path(__file__).with_name("observations.json").read_text(encoding="utf-8"))
OBSERVATIONS = {
    window: entry["description"] if isinstance(entry, dict) else entry
    for window, entry in MEDIA_EVIDENCE.items()
}
LOCATION_CONFLICT = "storefront location conflict"
LOCKED_LOCATION_CONFLICT = "conflicting address in locked artwork"

STOREFRONT_SPEC = re.compile(
    r"(.+?) (?:participating )?(?:parlour|parlor|store) (?:wording|copy) and "
    r"storefront (?:creative|artwork|image)",
    re.I,
)
LOCAL_ADDRESS = re.compile(
    r"\b(?:(?:no other|no conflicting|another) (?:store )?address|"
    r"(?:correct|matching) (?:storefront|store) address)\b",
    re.I,
)
CROP_APPROVAL = re.compile(
    r"\b(?:only cleared render|(?:can ship|use|approved) (?:a |the )?signed placement crop)"
    r"\b[^.!?]*?\btop (\d+(?:\.\d+)?)%",
    re.I,
)
CROP_PROHIBITION = re.compile(
    r"\b(?:must run in full|(?:must|shall) be (?:shown|used|displayed) uncropped|"
    r"no\s+(?!\s*(?:other|additional)\b)[^.!?]*\bcrop\b[^.!?]*\b(?:is|are) approved|"
    r"do not use\b[^.!?]*\bcrop|"
    r"crop(?:ping)?\s+(?:is not approved|is prohibited|was revoked))\b",
    re.I,
)


def location_check(ad, scope, request, rules, limit):
    """Return observed conflicts and a verified crop only when explicitly cleared."""
    reason = ""
    if limit and all(limit[date] <= request["as_of"] for date in ("effective_on", "reported_on")):
        reason = limit["reason"]
    question = request["question"]
    requirement = STOREFRONT_SPEC.fullmatch(rules.placement_spec or "")
    if requirement:
        target = requirement[1].rsplit(",", 1)[-1].strip()
    elif rules.prohibit_conflicting_address or LOCAL_ADDRESS.search(question + "\n" + reason):
        target = scope.get("region")
    else:
        return None
    if not target:
        return None

    paths = (ad["media_path"] or "").splitlines()
    conflicts = []
    for path in paths:
        asset = (DATA / path).resolve()
        if not asset.is_relative_to((DATA / "media").resolve()) or not asset.is_file():
            continue
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        entry = MEDIA_EVIDENCE.get(f"{digest}:0:0")
        storefront = entry.get("storefront") if isinstance(entry, dict) else None
        if storefront and storefront["city"].casefold() != target.casefold():
            conflicts.append((entry["description"], storefront))
    if not conflicts:
        return None

    allowed_crop = None
    signed = reason + "\n" + question
    if len(paths) == 1 and not rules.prohibit_conflicting_address and not CROP_PROHIBITION.search(signed):
        approved = CROP_APPROVAL.search(reason) or CROP_APPROVAL.search(question)
        reviewed_crop = conflicts[0][1].get("verified_top_crop_percent")
        if approved and reviewed_crop == float(approved[1]):
            allowed_crop = reviewed_crop
    return dict(
        target=target,
        evidence=[note for note, _ in conflicts],
        observed=list(dict.fromkeys(storefront["city"] for _, storefront in conflicts)),
        crop_percent=allowed_crop,
    )
