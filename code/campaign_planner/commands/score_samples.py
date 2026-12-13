"""Compare generated sample plans to worked examples after generation only."""

import argparse
from collections import Counter
from pathlib import Path

from campaign_planner.evidence.archive import requests
from campaign_planner.output.contract import read
from campaign_planner.paths import DATA, sample_files


def placement(item):
    return item["ad_variant_id"], item["scope"]["scope_id"]


def score(path):
    cases = requests(True)
    expected = read(DATA / "sample_output.csv", cases)
    actual = read(path, cases)
    checked, correct = Counter(), Counter()
    failures = []

    def check(field, verdict):
        checked[field] += 1
        if verdict:
            correct[field] += 1
        else:
            failures.append((case, field))

    for case, plan in actual.items():
        ref = expected[case]

        def amounts(row):
            return sorted((placement(a), a["allocation_usd"]) for a in row["allocations_json"])

        check("allocation set", amounts(plan) == amounts(ref))
        check("balance", plan["unallocated_budget_usd"] == ref["unallocated_budget_usd"])
        metrics = {placement(m): m for m in plan["decision_metrics_json"]}
        for item in ref["decision_metrics_json"]:
            got = metrics.get(placement(item), {})
            for key in ("primary", "secondary"):
                a, b = item[key], got.get(key, {})
                value = a["value"]
                other = b.get("value")
                close = value == other or (
                    None not in (value, other) and abs(value - other) <= 0.01
                )
                check(key + " value/status", close and b.get("status") == a["status"])
                if key == "secondary":
                    check("limit result", a["meets_limit"] == b.get("meets_limit"))
        check(
            "creative presence",
            bool(ref["creative_recommendations_json"])
            == bool(plan["creative_recommendations_json"]),
        )

        def tests(row):
            return Counter((x["status"], x["comparison_id"]) for x in row["comparisons_json"])

        check("comparison types and IDs", tests(plan) == tests(ref))
        for reference in ref["comparisons_json"]:
            other = next(
                (
                    t
                    for t in plan["comparisons_json"]
                    if t["comparison_id"] == reference["comparison_id"]
                    and t["status"] == reference["status"]
                ),
                {},
            )
            if reference["status"] == "analyzed":
                check("recorded arm IDs", set(reference["arms"]) == set(other.get("arms", [])))
            for field in (
                "estimated_cost_usd",
                "available_for_test_usd",
                "fits_budget",
                "fits_deadline",
            ):
                if field in reference:
                    check(field, reference[field] == other.get(field))
        check("rationale present", bool(plan["rationale"].strip()))
        supplied = {x["source_id"] for x in plan["evidence_refs_json"]}
        for source in ref["evidence_refs_json"]:
            check("worked citation coverage", source["source_id"] in supplied)
    for field, n in checked.items():
        print(f"{field}: {correct[field]}/{n}")
    print("Differences by case:", dict(Counter(case for case, _ in failures)))
    return correct, checked


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py score-samples", description=__doc__)
    parser.add_argument("csv", nargs="?", type=Path, default=sample_files()[0])
    correct, checked = score(parser.parse_args(argv).csv)
    if correct != checked:
        raise SystemExit("Sample differences require review")
