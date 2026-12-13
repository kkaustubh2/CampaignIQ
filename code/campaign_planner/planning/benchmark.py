"""Match engagement definitions, scope dimensions, windows and denominators."""

import re
from datetime import date

from campaign_planner.planning.request_terms import delivery_references


def window(report):
    bounds = re.search(
        r"Reporting window (\d{4}-\d\d-\d\d) through (\d{4}-\d\d-\d\d)",
        report["measurement_definition"] or "",
    )
    if not bounds:
        return None
    return (date.fromisoformat(bounds[2]) - date.fromisoformat(bounds[1])).days + 1


def benchmark(p, did=None):
    ref = delivery_references(p["request"])
    if did is None and not ref:
        return "No reference delivery specified."
    did = did or ref[0]
    scopes = {s["scope_id"]: s for s in p["scopes"]}
    deliveries = {d["delivery_id"]: d for d in p["deliveries"]}
    reports = [t for t in p["outcome_reports"] if t["stage"] == "funnel" and t["count"] is not None]
    past = {
        t["event"]: t
        for t in sorted(reports, key=lambda x: x["reported_on"])
        if t["delivery_id"] == did
    }
    current = [
        t
        for t in reports
        if t["event"] == "outbound_click"
        and scopes[deliveries[t["delivery_id"]]["scope_id"]]["eligible"]
    ]
    if did not in deliveries or not current or not past:
        return f"No complete comparison for {did} at cutoff."
    cur = max(current, key=lambda x: x["reported_on"])
    now = deliveries[cur["delivery_id"]]
    old = deliveries[did]
    if not old["impressions"] or not now["impressions"]:
        return f"An impression denominator is missing or zero. Do not benchmark {did}."
    rate = 100 * cur["count"] / now["impressions"]
    base = f"{now['delivery_id']} has {cur['count']}/{now['impressions']} paid outbound clicks per impression ({rate:.2f}%, {window(cur)} days)."
    if "landing_engaged_session" in past:
        den = past.get("landing_page_session", {}).get("count")
        n = past["landing_engaged_session"]["count"]
        value = f"{n}/{den} ({100 * n / den:.2f}%)" if den else "undefined"
        return f"{base} Reject {did} as a benchmark. Its {value} is engaged sessions per landing session with an incomplete final day."
    if "engagement_interaction" in past:
        event = past["engagement_interaction"]
        return f"{base} Reject {did}: {event['count']}/{old['impressions']} interactions ({100 * event['count'] / old['impressions']:.2f}%) include reactions and span {window(event)} days."
    other = past.get("outbound_click")
    if not other:
        return f"{base} No matching click event in {did}."
    past_rate = 100 * other["count"] / old["impressions"]
    different = [
        k
        for k in (
            "country",
            "region",
            "channel",
            "platform",
            "audience",
            "device",
            "os",
            "language",
            "age_band",
        )
        if scopes[old["scope_id"]][k] != scopes[now["scope_id"]][k]
    ]
    if not window(other) or window(other) != window(cur):
        different.append("window length")
    rates = f"{base} {did} has {other['count']}/{old['impressions']} ({past_rate:.2f}%)."
    if different:
        return rates + " Reject direct benchmarking because " + ", ".join(different) + " differs."
    return (
        rates
        + f" Matched audience, placement and window length support a descriptive CTR benchmark ({past_rate - rate:+.2f} points versus current). Separate flights cannot establish incremental qualifying outcomes."
    )
