from campaign_planner.evidence.creative_location import LOCATION_CONFLICT
from campaign_planner.planning.allocation import shared
from campaign_planner.planning.benchmark import benchmark
from campaign_planner.planning.request_terms import terms


def citations(p, lines):
    r = p["request"]
    refs = {
        r["campaign_id"]: p["brief"].splitlines()[0],
        r["case_id"]: f"{r['objective']} on {r['success_event']}, budget ${r['budget_usd']}.",
    }
    for x in lines:
        s, a, l = x["scope"], x["ad"], x["limit"]
        refs[s["scope_id"]] = (
            f"{s['country']} {s['region']} {s['audience']}, {s['channel']} {s['language']} {s['os']} {s['age_band']}, eligible={s['eligible']}, cap={s['max_spend_usd']}."
        )
        refs[a["ad_id"]] = (
            refs.get(a["ad_id"])
            or f"{a['ad_source']} {a['brand']} | {a['ad_copy'] or ''} | {a['cta'] or ''}"
        )
        if x["cue"] and x["cue"] not in refs[a["ad_id"]]:
            refs[a["ad_id"]] += " " + s["scope_id"] + " " + x["cue"]
        if x.get("proof"):
            refs[a["ad_id"]] = f"{a['brand']} {s['scope_id']} · " + x["proof"]["evidence"]
            if a["ad_copy"] and a["ad_copy"] not in refs[a["ad_id"]]:
                refs[a["ad_id"]] += " · " + a["ad_copy"]
        if l:
            refs[l["limit_id"]] = f"{l['ad_id']} {l['scope_id']} cap ${x['cap']:g}. " + l["reason"]
    for ad in p["ads"]:
        if ad["ad_source"] == "peer":
            refs.setdefault(
                ad["ad_id"], ad["brand"] + " creative inspiration only. " + str(ad["ad_copy"])
            )
    for d in p["deliveries"]:
        refs[d["delivery_id"]] = (
            f"{d['ad_id']} {d['scope_id']}, ${d['spend_usd']:g}, {d['clicks']} clicks / {d['impressions']} impressions."
        )
    for t in p["outcome_reports"] + p["secondary_reports"]:
        if "metric" in t:
            value = (
                f"{t['metric']} {t['numerator']}/{t['denominator']} over {t['window_days']} days"
            )
        else:
            value = f"{t['event']} {t['count']}. {t['measurement_definition'] or ''}"
        refs[t["report_id"]] = (
            f"{t['delivery_id']} {t['reported_on']} {value.replace('None', 'pending')}"
        )
    for t in p["ab_tests"]:
        refs[t["comparison_id"]] = (
            refs.get(t["comparison_id"], "")
            + f"{t['arm_id']} {t['delivery_id']} {t['assignment_method']} "
        )
    for t in p["video_segment_metrics"]:
        start = t["playbacks_at_start"]
        clicks = t["cta_clicks"]
        rate = round(100 * clicks / start, 3) if start and clicks is not None else "unknown"
        refs[t["segment_report_id"]] = (
            f"{t['delivery_id']} {t['segment_start_ms']}–{t['segment_end_ms']} ms, {start} starts, {t['playbacks_at_end']} finishes, {rate} CTA clicks per 100 starts."
        )
    return [dict(source_id=k, detail=v) for k, v in refs.items()]


def explain(p, lines, alloc, left, comparisons, *, intent):
    r = p["request"]
    has_shared_cap = bool(terms(r).shared_caps)
    parts = []
    # Explain the opportunity cost rather than restating only the winning score.
    funded = {(b["scope"]["scope_id"], b["ad_variant_id"]) for b in alloc}
    eligible = [x for x in lines if not x["issues"]]
    for b in alloc:
        x = next(
            x
            for x in lines
            if x["metric"]["scope"] == b["scope"] and x["ad"]["ad_id"] == b["ad_variant_id"]
        )
        m = x["metric"]
        s = x["scope"]
        sec = m["secondary"]
        rate = sec.get("worst_case_pct", sec["value"])
        name = r["secondary_metric"].replace("_", " ")
        place = f"{s['region'] or s['country']} ({s['channel']}, {s['os'] or s['device']})"
        actual = m["primary"]["value"]
        if r["objective"] == "cost_per_outcome":
            why = f"${m['spend_usd']:g} for {m['qualifying_outcomes']} qualifying outcomes, or ${actual:.2f} each"
        elif r["objective"] == "net_value":
            volume = m.get("projected_outcomes", m["qualifying_outcomes"])
            price = m.get("reservation_usd", m["spend_usd"])
            why = f"{volume} × ${m['margin_per_outcome_usd']:g} less ${price:g} media = ${actual:.2f} net"
        elif "projected_outcomes" in m:
            why = f"{m['projected_outcomes']} whole outcomes projected for this indivisible buy"
        else:
            why = f"{m['qualifying_outcomes']} historical outcomes on ${m['spend_usd']:g}"
        evidence = (
            "worst case" if "worst_case_pct" in sec else f"{sec['numerator']}/{sec['denominator']}"
        )
        decision = f"Book ${b['allocation_usd']:g} on {b['ad_variant_id']} in {place}."
        value = why[0].upper() + why[1:] + "."
        check = f"The {name} clears at {rate:g}% ({evidence}, limit {sec['operator']} {sec['limit']:g}%)."
        parts.extend([decision, value, check])
        if not has_shared_cap and left and b["allocation_usd"] == x["cap"] and x["limit"]:
            parts.append(f"{x['limit']['limit_id']} caps this buy at ${x['cap']:g}.")
        if intent.get("stress_secondary"):
            if sec["denominator"] and sec["numerator"] is not None and sec["operator"] == "<=":
                stressed = 100 * (1 + sec["numerator"]) / sec["denominator"]
                parts.append(
                    f"One more adverse event at fixed volume would give {stressed:.2f}% and "
                    + ("still pass." if stressed <= sec["limit"] else "block release.")
                )
        if x.get("spec"):
            rule = x["limit"].get("limit_id", "Request")
            parts.append(
                f"{rule} requires "
                + x["spec"].split("The approved package")[0].strip().rstrip(".")
                + "."
            )
            if x["ad"]["cta"]:
                parts.append("Retain the “" + x["ad"]["cta"] + "” button.")
        if crop := x.get("location", {}).get("crop_percent"):
            parts.append(
                f"Use only the approved top {crop:g}% crop to exclude the conflicting bottom address."
            )
    alternatives = [x for x in eligible if (x["scope"]["scope_id"], x["ad"]["ad_id"]) not in funded]
    if alternatives and alloc and "projected_numerator" not in alloc[0]:
        runner = max(alternatives, key=lambda x: x["score"])
        other = runner["metric"]
        scope = runner["scope"]
        label = f"{other['ad_variant_id']} in {scope['region'] or scope['country']} ({scope['os'] or scope['channel']})"
        if r["objective"] == "cost_per_outcome":
            parts.append(
                f"The strongest unused alternative, {label}, costs ${other['primary']['value']:.2f} per qualifying outcome."
            )
        elif r["objective"] == "net_value":
            parts.append(f"{label} yields ${other['primary']['value']:.2f} net on its own spend.")
        elif runner["block"]:
            parts.append(
                f"The competing block for {label} projects {other['projected_outcomes']} outcomes."
            )
    if intent.get("explain_scope"):
        dimensions = [
            key
            for key in ("region", "os", "age_band", "channel", "language")
            if len({x["scope"][key] for x in lines}) > 1
        ]
        if dimensions:
            parts.append(
                "Keep "
                + ", ".join(dimensions)
                + " separate. Pooling across scopes mixes different eligible and excluded cohorts."
            )
    if intent.get("compare_funnel"):
        for x in lines:
            if x["scope"]["eligible"]:
                m = x["metric"]
                steps = [
                    t
                    for t in p["outcome_reports"]
                    if t["delivery_id"] in m["delivery_ids"]
                    and t["stage"] == "funnel"
                    and t["count"] is not None
                ]
                if steps and m["qualifying_outcomes"] is not None:
                    step = max(steps, key=lambda t: t["reported_on"])
                    parts.append(
                        f"{m['ad_variant_id']} recorded {step['count']} {step['event'].replace('_', ' ')} events and {m['qualifying_outcomes']} qualifying outcomes."
                    )
    if alloc and "projected_numerator" in alloc[0]:
        n, d, y = [
            sum(x[k] for x in alloc)
            for k in ("projected_numerator", "projected_denominator", "projected_outcomes")
        ]
        parts.append(f"Fixed plan projects {y} orders and {n}/{d} uninstalls ({100 * n / d:.2f}%).")
    for x in lines:
        audit = x["metric"]["secondary"]
        if "worst_case_pct" in audit:
            room = audit["tolerable_additional"]
            parts.append(
                f"{x['ad']['ad_id']} spans {audit['best_case_pct']:g}% to {audit['worst_case_pct']:g}%. At most {room} more misroute{'s' if room != 1 else ''} can be tolerated. "
                + (
                    "Every unresolved outcome fits. Only a corrected audit outside those bounds could overturn approval."
                    if audit["meets_limit"]
                    else f"Reconsider after adjudication only if at most {room} unresolved checkouts are misrouted."
                )
            )
    if has_shared_cap:
        parts.append(f"Combined ceiling ${shared(r):g}.")
    for x in lines:
        if x["scope"]["eligible"] and x["issues"]:
            sec = x["metric"]["secondary"]
            reason = ", ".join(x["issues"])
            if LOCATION_CONFLICT in x["issues"]:
                location = x["location"]
                reason += (
                    f" (requires {location['target']}. The supplied artwork shows "
                    + ", ".join(location["observed"])
                    + ". No approved render resolves the address)"
                )
            if "placement mismatch" in x["issues"]:
                proof = x["proof"]
                reason += (
                    " ("
                    + (
                        ", ".join(proof["failures"])
                        or x["cue"]
                        or (x["ad"]["ad_copy"] or "").split(".")[0]
                    )
                    + ")"
                )
            if "secondary fails" in reason and sec["value"] is not None:
                reason += f" ({sec['value']:g}% against {sec['operator']} {sec['limit']:g}%)"
            if "pending" in reason:
                dates = sorted(
                    {
                        t["settles_on"]
                        for t in p["outcome_reports"] + p["secondary_reports"]
                        if t["delivery_id"] in x["metric"]["delivery_ids"]
                        and t["settles_on"]
                        and t["settles_on"] > r["as_of"]
                    }
                )
                if dates:
                    reason += f", revisit {dates[-1]} " + (
                        "before booking"
                        if dates[-1] <= r["decision_deadline"]
                        else "after the deadline"
                    )
            parts.append(
                x["ad"]["ad_id"]
                + " in "
                + str(x["scope"]["region"] or x["scope"]["country"])
                + " — "
                + reason
                + "."
            )
    for did in intent.get("benchmark_deliveries", []):
        parts.append(benchmark(p, did))
    if intent.get("compare_funnel"):
        parts.append(
            "Starts are intermediate events. Rank spend against "
            + r["success_event"]
            + " after reconciliation."
        )
    if comparisons and comparisons[-1]["status"] == "proposed":
        t = comparisons[-1]
        if "fits_budget" in t:
            feasible = all(
                t.get(k, True) for k in ("fits_budget", "fits_deadline", "fits_inventory")
            )
            parts.append(
                f"Separate test ${t['estimated_cost_usd']} against ${left:g} left. "
                + (
                    "Feasible."
                    if feasible
                    else "Defer until funding, delivery and review requirements are met."
                )
            )
        else:
            parts.append("Keep the trial separate until approved and measured.")
    if left:
        parts.append(
            f"Hold ${left:g} until further eligible capacity or qualifying evidence is available."
        )
    return " ".join(parts)
