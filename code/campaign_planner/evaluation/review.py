"""Audit submitted decisions against SQLite records and check trace bookkeeping."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from campaign_planner.evaluation.audit import Audit, cash
from campaign_planner.evidence.archive import Archive, requests
from campaign_planner.evidence.creative_location import OBSERVATIONS
from campaign_planner.output.contract import read, require
from campaign_planner.output.presentation import treatment_labels
from campaign_planner.paths import DATA, EVALUATION_DIR, OUTPUT, TRACE, sample_files
from campaign_planner.planning.request_terms import test_economics
from campaign_planner.reasoning.gemini import key_for
from campaign_planner.reasoning.prompt import SCHEMA
from campaign_planner.reasoning.trace import call_groups

GEMINI_LIST_RATES = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-4-hydrogen": (1.50, 7.50),
}
GEMINI_PRICING = "https://aistudio.google.com/docs/pricing"


def creative_reference(ad, reference, packet):
    if reference in {ad["ad_copy"], ad["cta"], "caption-only text placement"}:
        return reference != "caption-only text placement" or not ad["media_path"]
    for path in (ad["media_path"] or "").splitlines():
        asset = (DATA / path).resolve()
        if not asset.is_relative_to((DATA / "media").resolve()) or not asset.is_file():
            continue
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        # A note belongs to its exact hashed asset; any stated playback window
        # must correspond to the dated segment reports for this ad.
        for key, description in OBSERVATIONS.items():
            if key.startswith(digest + ":") and description and description in reference:
                start, end = map(int, key.split(":")[1:])
                if not end:
                    return True
                ids = {d["delivery_id"] for d in packet["deliveries"] if d["ad_id"] == ad["ad_id"]}
                segments = [v for v in packet["video_segment_metrics"] if v["delivery_id"] in ids]
                if any(v["segment_start_ms"] == start for v in segments) and any(
                    v["segment_end_ms"] == end for v in segments
                ):
                    return True
    # Composite placement references sometimes quote both the actual copy and
    # button. Require the underlying text, not the planner's proof object.
    copy = (ad["ad_copy"] or "").strip().replace("\n", " / ")
    return bool(copy and copy in reference)


def check_support(packet, row, refs):
    comparisons = row["comparisons_json"]
    analyzed = {c["comparison_id"]: c for c in comparisons if c["status"] == "analyzed"}
    proposed = [c for c in comparisons if c["status"] == "proposed"]
    require(
        len(analyzed) + len(proposed) == len(comparisons), "Duplicate comparison or invalid status"
    )
    groups = {}
    for record in packet["ab_tests"]:
        groups.setdefault(record["comparison_id"], []).append(record)
    expected = {cid for cid, cohort in groups.items() if len({a["arm_id"] for a in cohort}) >= 2}
    require(set(analyzed) == expected, "Recorded comparison coverage")
    flags = []
    for cid in expected:
        cohort, finding = groups[cid], analyzed[cid]
        require(
            cid in refs and set(finding["arms"]) == {a["arm_id"] for a in cohort},
            "Comparison arm IDs or citation",
        )
        require(all(a["delivery_id"] in finding["finding"] for a in cohort), "Missing arm delivery")
        for arm in sorted({a["arm_id"] for a in cohort}):
            raw = next(a["changed_element"] for a in cohort if a["arm_id"] == arm)
            require(
                raw in finding["varied"] or set(treatment_labels(raw)) <= set(finding["varied"]),
                "Comparison treatment differs from assignment record",
            )
        if any("refill delivery" in a["assignment_method"].casefold() for a in cohort):
            flags.append(f"{cid} has a refill assignment that needs causal review.")
    notes = " ".join(l["reason"] for l in packet["limits"])
    arm, fee, _ = test_economics(packet["request"], notes)
    require(arm is None or proposed, "Missing priced test proposal")
    for c in proposed:
        require(
            c["comparison_id"] is None and len(c["arms"]) == 2 and c["varied"] and c["held_fixed"],
            "Incomplete proposed experiment",
        )
        require(
            all(
                packet["request"][k] in c["decision_rule"]
                for k in ("objective", "secondary_metric")
            ),
            "Experiment switch rule lacks the requested metrics",
        )
        if arm is not None and "slots" not in c:
            expected_cost = 2 * cash(arm) + cash(fee)
            remaining = cash(row["unallocated_budget_usd"])
            require(
                cash(c["estimated_cost_usd"]) == expected_cost
                and cash(c["available_for_test_usd"]) == remaining
                and c["fits_budget"] is (expected_cost <= remaining),
                "Test price or budget mismatch",
            )
        if "fits_deadline" in c or "slots" in c:
            flags.append("Signed experiment delivery and reporting schedule needs review.")

    ads = {a["ad_id"]: a for a in packet["ads"]}
    for creative in row["creative_recommendations_json"]:
        ref, aid = creative["reference"], creative["ad_variant_id"]
        require(isinstance(ref, str) and ref.strip(), "Missing creative reference")
        if aid is None:
            require(
                any(
                    a["ad_source"] == "peer"
                    and a["ad_id"] in refs
                    and ref in (a["ad_copy"], "Peer creative " + a["ad_id"])
                    for a in ads.values()
                ),
                "Creative concept lacks a cited peer reference",
            )
        else:
            require(
                aid in ads and aid in refs and ads[aid]["ad_source"] == "campaign",
                "Unknown or uncited client creative",
            )
            if not creative_reference(ads[aid], ref, packet):
                flags.append(f"Creative reference for {aid} needs media review.")
    return flags


def review(packet, trace, row):
    """Return a verdict from raw evidence and the submitted row.

    The trace is optional. Its raw packet and plan are checked for integrity,
    but its candidate scores, blocker flags and model responses never enter
    the audit.
    """
    try:
        if trace is not None:
            require(packet == trace["packet"], "Trace evidence differs from the archive")
            require(row == trace["plan"], "Trace plan differs from the CSV")
        audit = Audit(packet)
        require(
            row["case_id"] == packet["request"]["case_id"] and row["rationale"].strip(),
            "Case ID or rationale",
        )
        refs = [r["source_id"] for r in row["evidence_refs_json"]]
        require(
            len(refs) == len(set(refs)) and set(refs) <= audit.ids,
            "Duplicated or unknown source citation at cutoff",
        )
        refs = set(refs)
        audit.check_metrics(row["decision_metrics_json"], refs)
        buys = audit.check_buy(row, refs)
        quality = audit.check_quality(row, buys)
        flags = check_support(packet, row, refs)
        if quality is None:
            flags.append("Signed creative or placement conditions prevent a definitive rank check.")
        if any("worst_case_pct" in c.secondary for c in audit.cohorts.values()):
            flags.append("Partial audit cleared or blocked using independently computed bounds.")
        summary = (
            f"Checked {len(audit.cohorts)} cohorts, {len(buys)} buys and "
            f"USD {row['unallocated_budget_usd']} held."
        )
        return ("REVIEW" if flags else "PASS"), " ".join([summary, quality or "", *flags]).strip()
    except (ValueError, KeyError, StopIteration, TypeError, ArithmeticError) as exc:
        return "FAIL", str(exc)


def evaluate(*, sample=False, csv_path=None, trace_path=None, report_path=None, no_trace=False):
    cases = requests(sample)
    default_csv, default_trace = sample_files() if sample else (OUTPUT, TRACE)
    csv_path = csv_path or default_csv
    trace_path = trace_path or default_trace
    EVALUATION_DIR.mkdir(exist_ok=True)
    report_path = report_path or EVALUATION_DIR / ("sample_evaluation.md" if sample else "evaluation.md")
    rows = read(csv_path, cases)
    traces = [] if no_trace else [json.loads(line) for line in trace_path.read_text().splitlines()]
    lookup = {t["packet"]["request"]["case_id"]: t for t in traces}
    if not no_trace:
        require(len(traces) == len(rows) and lookup.keys() == rows.keys(), "trace coverage")
    seen = {}
    repair_keys = set()
    shortened_keys = set()
    for trace_calls in (group for trace in traces for group in call_groups(trace)):
        for index, call in enumerate(trace_calls):
            response = call["response"]
            model = response["model"]
            require(
                response.get("provider") == "Google Gemini" and model.startswith("gemini-"),
                "Expected a Gemini trace",
            )
            key = key_for(model, call["prompt"], SCHEMA)
            cost = response["cost_usd"]
            require(cost is None or isinstance(cost, (int, float)) and cost >= 0, "invalid Gemini cost")
            if index:
                previous = trace_calls[index - 1]["response"]
                retries = shortened_keys if previous.get("provider_code") == "recitation" else repair_keys
                retries.add(key)
            require(key == call["key"] and call["reused"] == (key in seen), "inference cache key")
            if key in seen:
                require(seen[key] == call["response"], "inconsistent cached response")
            seen[key] = call["response"]
            for field in ("input_tokens", "output_tokens"):
                require(
                    type(call["response"][field]) is int
                    and call["response"][field] >= 0,
                    "usage fields",
                )
    archive = Archive()
    counts = Counter()
    report_header = [
        "# Sample evaluation" if sample else "# Scored evaluation",
        "",
        "The auditor recalculates cohorts, metrics, eligibility, budgets, caps and allocation quality from cutoff-filtered archive rows. PASS means the available independent checks support the decision. REVIEW identifies unresolved creative or comparison constraints. FAIL means a source, arithmetic, legality or proven quality check failed.",
        "",
    ]
    report = []
    for r in cases:
        key = r["case_id"]
        try:
            trace = lookup.get(key)
            verdict, reason = review(archive.packet(r), trace, rows[key])
        except Exception as e:
            verdict, reason = "FAIL", repr(e)
        counts[verdict] += 1
        note = " ".join(reason.replace("|", "/").split())
        report.append(f"| {key} | {verdict} | {note} |")
    archive.close()
    report_header += [
        f"**{counts['PASS']} PASS · {counts['REVIEW']} REVIEW · {counts['FAIL']} FAIL**",
        "",
        "| Case | Verdict | Checks and caveats |",
        "|---|---|---|",
    ]
    report_path.write_text("\n".join(report_header + report) + "\n", encoding="utf-8")
    if sample or no_trace:
        print(counts, report_path)
        require(not counts["FAIL"], f"See {report_path}")
        return
    calls = list(seen.values())
    accounting = (
        "Usage comes from Gemini API metadata. Output includes reported reasoning tokens. "
        "Each distinct recorded API interaction counts once, including repairs and provider blocks. "
        "Transport failures and quota rejections without usage metadata are outside these totals. "
        "Costs use configured rates when supplied."
    )
    usage = ["# Scored inference usage", "", accounting, ""]
    accepted_models = Counter(trace["model"]["response"]["model"] for trace in traces)
    accepted = ", ".join(f"{model} ({count})" for model, count in sorted(accepted_models.items()))
    usage += [f"Final plans by model: {accepted}.", ""]
    blocked = sum(c.get("provider_code") == "recitation" for c in calls)
    reasoning = sum(c.get("reasoning_tokens", 0) for c in calls)
    usage += [
        f"Repair calls ({len(repair_keys)}) and retries with shortened evidence "
        f"({len(shortened_keys)}) are included in the totals. Provider blocks ({blocked}) "
        f"are also included. Output includes {reasoning:,} reasoning tokens.",
        "",
    ]
    if any(c["cost_usd"] is None and c["model"] in GEMINI_LIST_RATES for c in calls):
        inferred_rates = ", ".join(
            f"{model} (USD {price[0]:.2f} input and USD {price[1]:.2f} output per million tokens)"
            for model, price in GEMINI_LIST_RATES.items()
            if any(c["model"] == model and c["cost_usd"] is None for c in calls)
        )
        usage += [
            f"Where configured prices were unavailable, the estimate uses standard paid rates "
            f"for {inferred_rates}, as checked December 13, 2026. [Google pricing]({GEMINI_PRICING})",
            "",
        ]
    usage += [
        "| Provider / model | Calls | Input | Output | Total | Tokens/request | Estimated USD | USD/request |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in sorted({c["model"] for c in calls}) + ["Overall"]:
        group = [c for c in calls if name in ("Overall", c["model"])]
        i = sum(c["input_tokens"] for c in group)
        o = sum(c["output_tokens"] for c in group)
        costs = []
        for call in group:
            estimate = call["cost_usd"]
            if estimate is None and call["model"] in GEMINI_LIST_RATES:
                input_rate, output_rate = GEMINI_LIST_RATES[call["model"]]
                estimate = (
                    call["input_tokens"] * input_rate + call["output_tokens"] * output_rate
                ) / 1e6
            costs.append(estimate)
        cost = (
            "unavailable | unavailable"
            if None in costs
            else f"{sum(costs):.2f} | {sum(costs) / len(rows):.4f}"
        )
        model_label = (
            name if name == "Overall" else group[0]["provider"] + " / " + name
        )
        usage.append(
            f"| {model_label} | {len(group)} | {i} | {o} | {i + o} | {(i + o) / len(rows):.2f} | {cost} |"
        )
    (EVALUATION_DIR / "usage_report.md").write_text(
        "\n".join(usage) + f"\n\nDenominator is {len(rows)} requests.\n", encoding="utf-8"
    )
    print(counts, usage[-1])
    require(not counts["FAIL"], "see evaluation.md")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py evaluate", description=__doc__)
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--no-trace", action="store_true", help="Audit the CSV against the archive alone"
    )
    args = parser.parse_args(argv)
    evaluate(
        sample=args.sample,
        csv_path=args.csv,
        trace_path=args.trace,
        report_path=args.report,
        no_trace=args.no_trace,
    )
