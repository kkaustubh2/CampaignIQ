"""Build an offline case browser next to the supplied dataset."""

import argparse
import json
from pathlib import Path

from campaign_planner.paths import EVALUATION_DIR, TRACE


def build():
    verdicts = {}
    for line in (EVALUATION_DIR / "evaluation.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| "):
            key, verdict, note = line.strip("| ").split(" | ", 2)
            verdicts[key] = [verdict, note]
    cases = []
    with TRACE.open(encoding="utf-8") as traces:
        for trace in map(json.loads, traces):
            p = trace["packet"]
            plan = trace["plan"]
            r = p["request"]
            verdict, note = verdicts[r["case_id"]]
            rows = []
            for x in trace["candidates"]:
                ad = x["ad"]
                s = x["scope"]
                metric = x["metric"]
                allocation = sum(
                    b["allocation_usd"]
                    for b in plan["allocations_json"]
                    if b["ad_variant_id"] == ad["ad_id"] and b["scope"] == metric["scope"]
                )
                windows = [
                    v
                    for v in p["video_segment_metrics"]
                    if v["delivery_id"] in metric["delivery_ids"]
                ]
                start = min((v["segment_start_ms"] for v in windows), default=0)
                end = max((v["segment_end_ms"] for v in windows), default=0)
                rows.append(
                    dict(
                        id=ad["ad_id"],
                        scope=s["scope_id"],
                        market=s["region"] or s["country"],
                        dimensions=[
                            s[k]
                            for k in ("channel", "language", "os", "age_band", "audience")
                            if s[k]
                        ],
                        media=ad["media_path"].splitlines(),
                        text=ad["ad_copy"],
                        cta=ad["cta"],
                        cue=x["cue"],
                        start=start / 1000,
                        end=end / 1000,
                        reason=x.get("spec") or x["limit"].get("reason", ""),
                        issues=x["issues"],
                        amount=allocation,
                        metric=metric,
                    )
                )
            cases.append(
                dict(
                    case=r["case_id"],
                    brand=p["brief"].splitlines()[0].lstrip("# "),
                    question=r["question"],
                    budget=float(r["budget_usd"]),
                    left=plan["unallocated_budget_usd"],
                    asOf=r["as_of"],
                    verdict=verdict,
                    note=note,
                    rows=rows,
                    rationale=plan["rationale"],
                    tests=plan["comparisons_json"],
                    edits=plan["creative_recommendations_json"],
                    refs=plan["evidence_refs_json"],
                    inference=[trace["model"], *trace["steps"]],
                )
            )
    template = Path(__file__).with_name("review.template.html").read_text(encoding="utf-8")
    data = json.dumps(cases, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    Path("review.html").write_text(template.replace("/*CASES*/", data), encoding="utf-8")
    print("Created review.html for", len(cases), "cases")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py review", description=__doc__)
    parser.parse_args(argv)
    build()
