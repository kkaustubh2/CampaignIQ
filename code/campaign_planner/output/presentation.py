"""Publish concise decisions and the dated records they use."""

import re
from collections import defaultdict
from copy import deepcopy

ID = re.compile(r"(?<![\w-])[\w-]+_\d+\b")
OFFER_TERMS = (
    r"\b(?:free|complimentary|no-cost)\s+(?:delivery|shipping)\b",
    r"\b(?:free|complimentary|no-cost)\s+gifts?\b",
    r"\b(?:free|complimentary|no-cost)\s+upgrades?\b",
    r"\b(?:cash[- ]on[- ]delivery|COD)\b",
    r"\b(?:easy|free)\s+returns?\b",
    r"\b(?:discount|rebate|coupon|cashback|bonus|buy one get one)\b",
)


def words(text):
    return " ".join(text.split())


def unique(items):
    seen, result = set(), []
    for item in items:
        item = words(item).strip(" .")
        if item and item.casefold() not in seen:
            seen.add(item.casefold())
            result.append(item)
    return result


def has_peer_terms(text, packet, ad):
    """Check for common peer offer terms absent from the client creative."""
    peer = " ".join(a["ad_copy"] or "" for a in packet["ads"] if a["ad_source"] == "peer")
    client = " ".join((ad["ad_copy"] or "", ad["cta"] or ""))
    return any(
        re.search(pattern, text, re.I)
        and re.search(pattern, peer, re.I)
        and not re.search(pattern, client, re.I)
        for pattern in OFFER_TERMS
    )


def peer_quote_free(text, packet):
    """Remove historical quoting wrappers while keeping the named source."""
    for ad in packet["ads"]:
        copy = ad["ad_copy"] or ad["cta"] or ""
        if ad["ad_source"] == "peer" and copy:
            for piece in (copy, copy[:105], copy[:160]):
                text = text.replace(" (“" + piece + "”)", "")
                text = text.replace("“" + piece + "”", "peer ad " + ad["ad_id"])
    return words(text)


def sentences(text):
    # Keep quoted copy and decimal numbers intact.
    active = None
    result, buffer = [], ""
    for part in re.split(r'([“”‘’"])', text):
        if part in {"“", "‘", '"'} and active is None:
            active = {"“": "”", "‘": "’", '"': '"'}[part]
            buffer += part
        elif part == active:
            active = None
            buffer += part
        elif active:
            buffer += part
        else:
            segments = re.split(r"(?<=[.!?])\s+(?=[A-Z])", part)
            buffer += segments[0]
            for segment in segments[1:]:
                result.append(buffer)
                buffer = segment
    return [words(s) for s in [*result, buffer] if s.strip()]


def treatment_labels(description):
    """Keep the recorded change and drop repetitive arm introductions."""
    parts = sentences(description)
    changes = [
        part
        for part in parts
        if not re.match(
            r"^(?:This is the|The caption opens with|The button reads|The ad has no CTA|"
            r"Arm [A-Z] contains the change)\b",
            part,
            re.I,
        )
    ]
    return unique(changes or parts)


def fixed_labels(description):
    text = description.strip()
    prefix = re.match(
        r"^(?:Both arms shared|Design controls and observed settings:)\s+", text, re.I
    )
    if prefix:
        text = sentences(text[prefix.end() :])[0].rstrip(".")
    if text.startswith("Retain ") and len(text) > 100:
        return ["Approved placement requirements"]
    return unique(re.split(r",\s*(?:and\s+)?", text))


def compact_designs(packet, comparisons):
    output = deepcopy(comparisons)
    groups = defaultdict(list)
    for assignment in packet["ab_tests"]:
        groups[assignment["comparison_id"]].append(assignment)
    for test in output:
        if test["status"] == "analyzed":
            raw = groups[test["comparison_id"]]
            source_fields = {assignment["changed_element"] for assignment in raw}
            recorded = [label for row in raw for label in treatment_labels(row["changed_element"])]
            extra = [x for x in test["varied"] if x not in source_fields]
            test["varied"] = unique([*recorded, *extra])
        else:
            edits, support, controls = [], [], []
            for item in test["varied"]:
                item = peer_quote_free(item, packet)
                interval = re.search(r"\s*\(([^()]+CTA clicks per [^()]+)\)\s*\.?$", item)
                if interval:
                    support.append(interval[1])
                    item = item[: interval.start()]
                for sentence in sentences(item):
                    if re.match(r"^Keep (?:every|all|the same)", sentence, re.I):
                        controls.append(sentence)
                    elif re.match(r"^[\d.]+% of starts|^This motivates", sentence, re.I):
                        support.append(sentence)
                    else:
                        edits.append(sentence)
            test["varied"] = unique(edits)
            test["held_fixed"] = [*test["held_fixed"], *controls]
            if support:
                test["evidence_note"] = ". ".join(unique(support)) + "."
        test["held_fixed"] = unique(
            label for item in test["held_fixed"] for label in fixed_labels(item)
        )
    return output


def compact_creative(packet, recommendations):
    output = []
    for item in recommendations:
        item = dict(item)
        copy = item["reference"] or ""
        if item["ad_variant_id"] is None:
            peer = next(
                (
                    ad
                    for ad in packet["ads"]
                    if ad["ad_source"] == "peer" and (ad["ad_copy"] == copy or ad["ad_id"] == copy)
                ),
                None,
            )
            if peer:
                item["reference"] = "Peer creative " + peer["ad_id"]
        text = peer_quote_free(item["proposed_change"], packet)
        if copy and text.startswith("Keep " + copy + ". "):
            text = text[len("Keep " + copy + ". ") :]
        hold = "Hold for now. For a later approved booking preserve " + copy + ". "
        if copy and text.startswith(hold):
            text = "Hold until clearance. " + text[len(hold) :]
        text = re.sub(r"\s*\([^()]+CTA clicks per [^()]+\)", "", text)
        text = re.sub(r"For review only\.\s+(?=For review only\.)", "", text)
        text = text.replace("For a later trial only, ", "Test later: ")
        text = text.replace(".”.", ".”").replace("?”.", "?”")
        item["proposed_change"] = words(text)
        if item not in output:
            output.append(item)
    return output


def published_metrics(packet, lines):
    request = packet["request"]
    return [
        line["metric"]
        for line in lines
        if line["scope"]["eligible"] == 1
        and line["scope"]["case_id"] == request["case_id"]
        and line["ad"]["campaign_id"] == request["campaign_id"]
        and line["ad"]["ad_source"] == "campaign"
    ]


def output_citations(packet, lines, plan):
    request = packet["request"]
    refs = {}

    def cite(source, detail):
        refs.setdefault(source, words(detail))

    cite(request["case_id"], "Client objective, cutoff and budget.")
    cite(request["campaign_id"], "Campaign brief and qualifying outcome definition.")
    evidence_text = " ".join(
        [
            request["question"],
            plan["rationale"],
            *(str(c) for c in plan["creative_recommendations_json"] + plan["comparisons_json"]),
        ]
    )
    mentioned = set(ID.findall(evidence_text))
    metrics = plan["decision_metrics_json"]
    metric_positions = {(m["scope"]["scope_id"], m["ad_variant_id"]) for m in metrics}
    active = {d for m in metrics for d in m["delivery_ids"]}
    funded = {(b["scope"]["scope_id"], b["ad_variant_id"]) for b in plan["allocations_json"]}
    funded_deliveries = {
        did
        for x in lines
        if (x["scope"]["scope_id"], x["ad"]["ad_id"]) in funded
        for did in x["metric"]["delivery_ids"]
    }
    source_ads = {a["ad_id"]: a for a in packet["ads"]}
    scopes = {s["scope_id"]: s for s in packet["scopes"]}
    compared = {c["comparison_id"] for c in plan["comparisons_json"] if c["status"] == "analyzed"}
    for assignment in packet["ab_tests"]:
        if assignment["comparison_id"] in compared:
            active.add(assignment["delivery_id"])
    shot_ads = {
        c["ad_variant_id"]
        for c in plan["creative_recommendations_json"]
        if re.search(r"\d+(?:\.\d+)?[–-]\d+(?:\.\d+)?s", c["reference"])
    }
    shot_ads.update(
        c["target_ad_id"]
        for c in plan["comparisons_json"]
        if c.get("opening_segment_id") and c.get("target_ad_id")
    )
    by_id = {d["delivery_id"]: d for d in packet["deliveries"]}
    all_reports = packet["outcome_reports"] + packet["secondary_reports"]
    for row in all_reports + packet["video_segment_metrics"]:
        if row.get("report_id", row.get("segment_report_id")) in mentioned:
            mentioned.add(row["delivery_id"])
    ref_deliveries = active | (mentioned & by_id.keys())
    for source in sorted(ref_deliveries):
        delivery = by_id[source]
        scope = scopes[delivery["scope_id"]]
        ad = source_ads[delivery["ad_id"]]
        purpose = (
            "Cohort delivery"
            if scope["eligible"] and ad["ad_source"] == "campaign"
            else "Comparison or exclusion evidence"
        )
        cite(
            source,
            f"{purpose}. {delivery['ad_id']} in {delivery['scope_id']}, USD {delivery['spend_usd']:g} spend.",
        )
        mentioned.update((scope["scope_id"], ad["ad_id"]))
    for source in sorted(mentioned & scopes.keys()):
        s = scopes[source]
        kind = (
            "Eligible scope"
            if s["eligible"] and s["case_id"] == request["case_id"]
            else "Excluded scope"
        )
        cite(source, f"{kind}. {s['region'] or s['country']}, {s['channel']} · {s['audience']}.")
    for source in sorted(mentioned & source_ads.keys()):
        ad = source_ads[source]
        detail = "Peer creative context" if ad["ad_source"] == "peer" else "Client ad catalog"
        cite(source, f"{detail}. {ad['brand']}.")
    for x in lines:
        limit = x["limit"]
        if limit and (
            (x["scope"]["scope_id"], x["ad"]["ad_id"]) in metric_positions
            or limit["limit_id"] in mentioned
        ):
            cite(
                limit["limit_id"],
                f"Signed ceiling for {limit['ad_id']} in {limit['scope_id']}: USD {x['cap']:g}.",
            )
    latest = {}
    for report in sorted(all_reports, key=lambda r: r["reported_on"]):
        did, source = report["delivery_id"], report["report_id"]
        primary = (
            report.get("event") == request["success_event"]
            and report.get("stage") == "outcome"
            and not (report.get("measurement_definition") or "")
            .lower()
            .startswith("operational dashboard")
        )
        secondary = report.get("metric") == request["secondary_metric"]
        separate_gate = (
            request["secondary_metric"] == "first_attempt_assigned_test_link_share"
            and report.get("metric") == "live_mode_misrouting_rate"
        )
        funnel = report.get("stage") == "funnel" and did in funded_deliveries
        key = (did, report.get("metric") or report.get("event"), report.get("stage"))
        if did in active and (primary or secondary or separate_gate or funnel):
            if key not in latest or latest[key]["reported_on"] < report["reported_on"]:
                latest[key] = report
    selected = {r["report_id"] for r in latest.values()} | mentioned
    for report in all_reports:
        did, source = report["delivery_id"], report["report_id"]
        if source not in selected:
            continue
        if "metric" in report:
            num, den = report["numerator"], report["denominator"]
            value = f"{num}/{den}" if num is not None else "pending"
            label = report["metric"]
        else:
            value = report["count"] if report["count"] is not None else "pending"
            label = report["event"]
        cite(source, f"{did} · {label.replace('_', ' ')} {value} ({report['reported_on']}).")
    for source in sorted(compared):
        cite(source, "Recorded comparison arms and controls.")
    for v in packet["video_segment_metrics"]:
        did, source = v["delivery_id"], v["segment_report_id"]
        if source in mentioned or (did in active and by_id[did]["ad_id"] in shot_ads):
            start, end = v["segment_start_ms"] / 1000, v["segment_end_ms"] / 1000
            cite(source, f"{did} · observed segment {start:g}–{end:g}s.")
    return [dict(source_id=key, detail=value) for key, value in refs.items()]


def format_plan(packet, lines, plan):
    plan = dict(plan)
    plan["decision_metrics_json"] = published_metrics(packet, lines)
    plan["comparisons_json"] = compact_designs(packet, plan["comparisons_json"])
    plan["creative_recommendations_json"] = compact_creative(
        packet, plan["creative_recommendations_json"]
    )
    plan["evidence_refs_json"] = output_citations(packet, lines, plan)
    return plan
