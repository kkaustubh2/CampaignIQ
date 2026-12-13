from collections import Counter
from decimal import Decimal

from campaign_planner.output.contract import require
from campaign_planner.output.presentation import output_citations, published_metrics
from campaign_planner.planning.allocation import allocate, shared


def validate(plan, p, lines):
    r = p["request"]
    require(plan["case_id"] == r["case_id"] and plan["rationale"], "case")
    for rows in p.values():
        if isinstance(rows, list):
            for row in rows:
                for key in ("delivery_date", "reported_on", "effective_on"):
                    require(row.get(key, "") <= r["as_of"], "future evidence")
    require(plan["evidence_refs_json"] == output_citations(p, lines, plan), "source mismatch")
    require(plan["decision_metrics_json"] == published_metrics(p, lines), "metric mismatch")
    spent = Counter()
    pairs = set()
    for b in plan["allocations_json"]:
        sid, aid = b["scope"]["scope_id"], b["ad_variant_id"]
        amount = Decimal(str(b["allocation_usd"]))
        require(amount > 0 and (sid, aid) not in pairs, "duplicate or invalid spend")
        pairs.add((sid, aid))
        x = next(x for x in lines if x["scope"]["scope_id"] == sid and x["ad"]["ad_id"] == aid)
        s = x["scope"]
        require(s["eligible"] == 1 and s["case_id"] == r["case_id"], "scope")
        require(
            x["ad"]["ad_source"] == "campaign" and x["ad"]["campaign_id"] == r["campaign_id"], "ad"
        )
        require(not x["issues"] and amount <= Decimal(str(x["cap"])), "ad clearance")
        sec = x["metric"]["secondary"]
        require(sec["meets_limit"] is True, "secondary")
        if sec["status"] == "confirmed":
            lhs = Decimal(100) * sec["numerator"]
            rhs = Decimal(r["secondary_limit_pct"]) * sec["denominator"]
            require(
                lhs <= rhs if r["secondary_operator"] == "<=" else lhs >= rhs, "secondary counts"
            )
        spent[sid] += amount
        require(
            s["max_spend_usd"] is None or spent[sid] <= Decimal(str(s["max_spend_usd"])),
            "scope cap",
        )
    left = Decimal(str(plan["unallocated_budget_usd"]))
    require(left >= 0 and sum(spent.values()) + left == Decimal(r["budget_usd"]), "budget")
    require(sum(spent.values()) <= Decimal(str(shared(r))), "combined cap")
    require(plan["allocations_json"] == allocate(r, lines)[0], "ranking or booking")
