"""Turn dated delivery cohorts into comparable, capped placements."""

import hashlib
import math
import re
from collections import defaultdict
from functools import lru_cache

from campaign_planner.evidence.creative_location import (
    LOCATION_CONFLICT,
    LOCKED_LOCATION_CONFLICT,
    OBSERVATIONS,
    location_check,
)
from campaign_planner.evidence.placement import choose, proof
from campaign_planner.paths import DATA
from campaign_planner.planning.request_terms import terms


@lru_cache(None)
def digest(path):
    return hashlib.sha256((DATA / path).read_bytes()).hexdigest()


def visual(ad, segments):
    if not ad["media_path"]:
        return "caption-only text placement"
    path = ad["media_path"].splitlines()[0]
    start = min((x["segment_start_ms"] for x in segments), default=0)
    end = max((x["segment_end_ms"] for x in segments), default=0)
    note = OBSERVATIONS.get(f"{digest(path)}:{start}:{end}", "")
    return (f"{start / 1000:g}–{end / 1000:g}s " if end else "") + note


def latest(rows):
    return max(rows, key=lambda x: (x.get("effective_on", ""), x["reported_on"]), default={})


def shared(r):
    caps = [(day, price) for day, price in terms(r).shared_caps if day <= r["as_of"]]
    return max(caps)[1] if caps else float(r["budget_usd"])


def match_score(spec, text):
    # Prioritize affirmative requirements before exclusions.
    spec = re.split(r" cannot | is excluded| not a | with no ", spec.lower())[0]

    def words(s):
        return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2} - {
            "the",
            "and",
            "with",
            "for",
            "thi",
            "from",
            "only",
            "use",
            "that",
            "creative",
            "placement",
        }

    return len(words(spec) & words(text))


def indivisible(limit):
    reason = limit.get("reason", "").lower()
    return "indivisible" in reason or bool(re.search(r"\bfull \$[\d.]+ booking\b", reason))


def measure(p, scope, ad, ds):
    r = p["request"]
    rules, obj = terms(r), r["objective"]
    aid, sid = ad["ad_id"], scope["scope_id"]
    ids = [d["delivery_id"] for d in ds]
    spend = round(sum(d["spend_usd"] for d in ds), 2)
    limit = latest(
        [
            l
            for l in p["limits"]
            if l["scope_id"] == sid and l["ad_id"] == aid
            and l["effective_on"] <= r["as_of"] and l["reported_on"] <= r["as_of"]
        ]
    )
    reason = limit.get("reason", "")
    cap = limit.get("max_spend_usd")
    if cap is None:
        cap = float(r["budget_usd"])
    if limit.get("remaining_capacity") == 0:
        cap = 0
    outcomes, rates = [], []
    for did in ids:
        outcomes.append(
            latest(
                [
                    t
                    for t in p["outcome_reports"]
                    if t["delivery_id"] == did
                    and t["stage"] == "outcome"
                    and t["event"] == r["success_event"]
                    and not (t["measurement_definition"] or "")
                    .lower()
                    .startswith("operational dashboard")
                ]
            )
        )
        rates.append(
            latest(
                [
                    t
                    for t in p["secondary_reports"]
                    if t["delivery_id"] == did and t["metric"] == r["secondary_metric"]
                ]
            )
        )

    def total(rows, k):
        values = [x.get(k) for x in rows]
        return None if None in values else sum(values)

    def status(rows, k):
        if not all(rows):
            return "unavailable"
        return "pending" if total(rows, k) is None else "confirmed"

    n = total(outcomes, "count")
    num, den = total(rates, "numerator"), total(rates, "denominator")
    op, bound = r["secondary_operator"], float(r["secondary_limit_pct"])
    rate = 100 * num / den if den and num is not None else None
    ss = status(rates, "numerator") if den != 0 else "unavailable"
    if any(x.get("window_days", 7) < 7 for x in rates) and "seven_day" in r["secondary_metric"]:
        ss = "partial_window"
    ok = None if ss != "confirmed" else (rate <= bound if op == "<=" else rate >= bound)
    sec = dict(
        name=r["secondary_metric"],
        unit="percent",
        value=None if rate is None else round(rate, 4),
        status=ss,
        operator=op,
        limit=bound,
        meets_limit=ok,
        numerator=num,
        denominator=den,
    )
    audit = rules.partial_audit
    if audit and den and num is None:
        bad, done = audit
        if not 0 <= bad <= done <= den:
            raise ValueError("Impossible fixed audit counts")
        worst = 100 * (bad + den - done) / den
        ok = worst <= bound
        sec.update(
            best_case_pct=100 * bad / den,
            worst_case_pct=worst,
            tolerable_additional=math.floor(den * bound / 100) - bad,
            meets_limit=ok,
            status="partial_window",
        )
    ps = status(outcomes, "count")
    value, score = None, 0
    block = indivisible(limit)
    extra = {}
    if n is not None and spend:
        volume = n
        price = spend
        if block:
            volume = int(cap * 100) * n // round(spend * 100)
            price = cap
            ps = "projected"
            extra.update(projected_outcomes=volume, reservation_usd=cap)
        score = n / spend
        if obj == "cost_per_outcome":
            value = spend / n if n else None
            if not n:
                ps = "unavailable"
        elif obj == "net_value":
            signed_value = re.search(r"Contribution is \$([\d.]+)", reason)
            unit = float(
                signed_value[1]
                if signed_value
                else r["outcome_value_usd"] or rules.contribution_by_ad.get(aid, 0)
            )
            margin = unit - float(r["incentive_cost_usd"] or 0)
            value = round(margin * volume - price, 2)
            score = value / price if price else 0
            extra.update(margin_per_outcome_usd=round(margin, 4))
        else:
            value = volume
            score = volume if block else n / spend
    primary = dict(
        name=obj,
        value=round(value, 4) if value is not None else None,
        unit="outcomes" if obj == "max_confirmed_outcomes" else "USD",
        status=ps,
    )
    metric = dict(
        ad_variant_id=aid,
        scope={"scope_id": sid},
        delivery_ids=ids,
        spend_usd=spend,
        qualifying_outcomes=n,
        primary=primary,
        secondary=sec,
        **extra,
    )
    issues = []
    if (
        not scope["eligible"]
        or scope["case_id"] != r["case_id"]
        or ad["ad_source"] != "campaign"
        or ad["campaign_id"] != r["campaign_id"]
    ):
        issues.append("outside eligible inventory")
    if r["secondary_metric"] == "first_attempt_assigned_test_link_share":
        audit = latest(
            [
                t
                for t in p["secondary_reports"]
                if t["delivery_id"] in ids and t["metric"] == "live_mode_misrouting_rate"
            ]
        )
        sec["live_mode_misroutes"] = audit.get("numerator")
        if audit.get("numerator") != 0:
            issues.append("live routing audit not clean")
    if not n or score <= 0:
        issues.append("pending outcome" if ps == "pending" else "no supported positive return")
    if rules.outcome_floor > 1 and (n or 0) < rules.outcome_floor:
        issues.append("below evidence minimum")
    if not ok:
        issues.append("secondary " + (ss if ok is None else "fails"))
    if not cap:
        issues.append("closed capacity")
    if any(
        "refill delivery" in t["assignment_method"].lower()
        for t in p["ab_tests"]
        if t["delivery_id"] in ids
    ):
        issues.append("refill assignment needs a clean retest")
    segments = [x for x in p["video_segment_metrics"] if x["delivery_id"] in ids]
    cue = (
        visual(ad, segments)
        if segments
        or len(reason) > 65
        or rules.prohibit_conflicting_address
        else ""
    )
    location = (
        location_check(ad, scope, r, rules, limit)
        if "outside eligible inventory" not in issues
        else None
    )
    if location and location["crop_percent"] is None:
        issues.append(
            LOCKED_LOCATION_CONFLICT if rules.prohibit_conflicting_address else LOCATION_CONFLICT
        )
    if location and not cue:
        cue = " · ".join(location["evidence"])
    line = dict(
        metric=metric,
        score=score,
        cap=cap,
        block=block,
        issues=issues,
        scope=scope,
        ad=ad,
        limit=limit,
        cue=cue,
    )
    if location:
        line["location"] = location
    return line


def candidates(p):
    groups = defaultdict(list)
    for d in p["deliveries"]:
        groups[d["scope_id"], d["ad_id"]].append(d)
    ads = {x["ad_id"]: x for x in p["ads"]}
    lines = []
    req = terms(p["request"]).placement_spec
    for s in p["scopes"]:
        local = [
            measure(p, s, ads[a], ds)
            for (sid, a), ds in groups.items()
            if sid == s["scope_id"]
        ]
        note = max((x["limit"].get("reason", "") for x in local), key=len, default="")
        note = note.split("this placement. ", 1)[-1].removeprefix(
            "Cross-check this unit against the same placement sign-off. "
        )
        if len(local) > 1 and (
            req
            or (
                len(note) > 65
                and not re.search(
                    "Signed account|Signed indivisible|available stock|operations|clearance for the current rollout|allocation|slots attach|top 76%",
                    note,
                )
            )
        ):
            spec = req if req else note
            for x in local:
                a = x["ad"]
                copy = (a["ad_copy"] or "") + " " + (a["cta"] or "")
                content = copy + " " + a["media_path"] if req else x["cue"] + " " + copy
                if re.search("[\u0c00-\u0c7f]", copy):
                    content += " Telugu"
                else:
                    content += " English"
                x["fit"] = match_score(spec, content) + 2 * match_score(spec, x["cue"])
                lead = spec.split(".")[0].lower()
                x["fit"] += match_score(lead, x["cue"])
                if "gallery" in lead:
                    x["fit"] += 10 * int(len(a["media_path"].splitlines()) > 1)
                if a["cta"] and a["cta"].lower() in lead:
                    x["fit"] += 8
                if "caption-only" in lead or "text placement" in lead:
                    x["fit"] += 20 * int(not a["media_path"])
                for language in ("Telugu", "English"):
                    if language.lower() in lead and language in content:
                        x["fit"] += 12
                if req:
                    phrase = " ".join(re.findall("[a-z]+", lead)[:2])
                    x["fit"] += 4 * int(phrase in content.lower().replace("-", " "))
                x["spec"] = spec
                x["proof"] = proof(x, p, visual)
            choose(local)
        lines.extend(local)
    # A request-wide creative clearance can span multiple eligible markets.
    if req:
        approved = [x for x in lines if x["scope"]["eligible"]]
        if len({x["scope"]["scope_id"] for x in approved}) > 1:
            for x in approved:
                x["spec"] = req
                x["fit"] = match_score(
                    req, (x["ad"]["ad_copy"] or "") + " " + x["ad"]["media_path"]
                )
                x["proof"] = proof(x, p, visual)
            choose(approved)
    return lines


def allocate(r, lines):
    if terms(r).standalone:
        return fixed_options(r, lines)
    left = float(r["budget_usd"])
    room = shared(r)
    used = defaultdict(float)
    allocations = []
    for x in sorted(lines, key=lambda x: -x["score"]):
        s = x["scope"]
        sid = s["scope_id"]
        if x["issues"]:
            continue
        amount = min(
            left,
            room,
            x["cap"],
            (s["max_spend_usd"] if s["max_spend_usd"] is not None else left) - used[sid],
        )
        if amount <= 0 or x["block"] and amount != x["cap"]:
            continue
        allocations.append(
            dict(ad_variant_id=x["ad"]["ad_id"], scope={"scope_id": sid}, allocation_usd=amount)
        )
        used[sid] += amount
        room -= amount
        left -= amount
        if x["block"]:
            break
    return allocations, round(left, 2)


def fixed_options(r, lines):
    """Enumerate disjoint standalone buys and the mutually exclusive package."""
    from itertools import combinations

    rules = terms(r)
    single = rules.standalone
    options = [list(group) for n in range(1, len(single) + 1) for group in combinations(single, n)]
    if rules.bundle:
        options.append(rules.bundle)
    local = rules.market_rate_limit
    best, chosen = 0, []
    for option in options:
        plans = []
        for cost, aid, region, n, den, num in option:
            x = next(
                (
                    x
                    for x in lines
                    if (x["scope"]["region"] or "").casefold() == region.casefold()
                    and x["ad"]["ad_id"] == aid
                ),
                None,
            )
            if not x or x["issues"] or cost > min(x["cap"], x["scope"]["max_spend_usd"]):
                break
            if local is not None and 100 * int(num) > local * int(den):
                break
            plans.append(
                dict(
                    ad_variant_id=aid,
                    scope=x["metric"]["scope"],
                    allocation_usd=cost,
                    projected_outcomes=int(n),
                    projected_numerator=int(num),
                    projected_denominator=int(den),
                )
            )
        if len(plans) != len(option):
            continue

        def total(field):
            return sum(x[field] for x in plans)

        if total("allocation_usd") > float(r["budget_usd"]) or 100 * total(
            "projected_numerator"
        ) > float(r["secondary_limit_pct"]) * total("projected_denominator"):
            continue
        if total("projected_outcomes") > best:
            best, chosen = total("projected_outcomes"), plans
    return chosen, float(r["budget_usd"]) - sum(x["allocation_usd"] for x in chosen)
