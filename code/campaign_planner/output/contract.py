"""CSV types and coverage shared by the writer and verifier."""

import csv
import json
from collections import Counter

HEADER = "case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale".split(
    ","
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse(row):
    plan = dict(row)
    plan["unallocated_budget_usd"] = float(row["unallocated_budget_usd"])
    require(list(row) == HEADER, "header")
    for key in HEADER:
        if key.endswith("_json"):
            a = json.loads(row[key], parse_constant=lambda s: require(False, s))
            require(isinstance(a, list) and all(isinstance(v, dict) for v in a), key)
            plan[key] = a
    return plan


def read(path, requests):
    with path.open(newline="") as f:
        rows = csv.DictReader(f)
        require(rows.fieldnames == HEADER, "wrong header")
        data = list(rows)
    require(
        Counter(x["case_id"] for x in data) == Counter({r["case_id"]: 1 for r in requests}),
        "coverage",
    )
    return {x["case_id"]: parse(x) for x in data}
