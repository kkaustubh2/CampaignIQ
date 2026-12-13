"""Run from the checkout root. See README.md for Gemini inference and offline replay."""

import argparse
import csv
import json
import os
from pathlib import Path

from campaign_planner.agent import replay_case, solve
from campaign_planner.evidence.archive import Archive, requests
from campaign_planner.output.contract import HEADER, read
from campaign_planner.output.validation import validate
from campaign_planner.paths import DATA, EVALUATION_DIR, OUTPUT, TRACE, sample_files
from campaign_planner.planning.allocation import candidates
from campaign_planner.reasoning.gemini import model_name
from campaign_planner.reasoning.trace import call_groups, load_cache, replay_models


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def run(sample=False, source=None, *, offline=False, checkpoint=None):
    offline = offline or os.getenv("HR_OFFLINE") == "1"
    cache = load_cache(source) if source else {}
    if checkpoint and checkpoint.exists():
        cache.update(load_cache(checkpoint))
    models = replay_models(cache) if offline else ()
    model_id = None if offline else model_name()
    archive = Archive()
    cases = requests(sample)
    output, trace = sample_files() if sample else (OUTPUT, TRACE)
    if not sample:
        EVALUATION_DIR.mkdir(exist_ok=True)
    plans = []
    records = []
    used = set()
    for index, r in enumerate(cases, 1):
        packet = archive.packet(r)
        if offline:
            plan, t = replay_case(packet, cache, models)
        else:
            plan, t = solve(packet, cache, model_id=model_id, checkpoint=checkpoint)
        for group in call_groups(t):
            for call in group:
                key = call["key"]
                call["reused"] = key in used
                used.add(key)
        records.append(compact(t))
        plans.append({k: compact(v) if k.endswith("_json") else v for k, v in plan.items()})
        if not offline and index % 25 == 0:
            print(f"Validated {index}/{len(cases)} cases", flush=True)
    tmp = output.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADER, lineterminator="\n")
        writer.writeheader()
        writer.writerows(plans)
    checked = read(tmp, cases)
    for r in cases:
        packet = archive.packet(r)
        validate(checked[r["case_id"]], packet, candidates(packet))
    archive.close()
    tmp.replace(output)
    trace.write_text("\n".join(records) + "\n", encoding="utf-8")
    print(len(checked), "validated plans,", len(used), "distinct model prompts")
    if sample:
        worked = read(DATA / "sample_output.csv", cases)

        def amounts(y):
            return sorted(
                (x["ad_variant_id"], x["scope"]["scope_id"], x["allocation_usd"])
                for x in y["allocations_json"]
            )

        print(
            sum(amounts(checked[k]) == amounts(worked[k]) for k in worked),
            "matching sample allocation sets",
        )


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py run", description=__doc__)
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--cache", type=Path, help="Read saved model responses")
    parser.add_argument("--checkpoint", type=Path, help="Resume and append new Gemini responses")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--fresh", action="store_true", help="Ignore saved model responses")
    modes.add_argument("--replay", action="store_true", help="Read Gemini cache without API calls")
    args = parser.parse_args(argv)
    if args.fresh and (args.cache or (args.checkpoint and args.checkpoint.exists())):
        parser.error("--fresh needs an empty cache and a new checkpoint path")
    paths = (TRACE, OUTPUT, *sample_files())
    if args.checkpoint and args.checkpoint.resolve() in [path.resolve() for path in paths]:
        parser.error("Use a separate checkpoint file")
    source = args.cache or (
        TRACE if TRACE.exists() and not args.fresh and not args.sample else None
    )
    try:
        run(
            args.sample,
            source,
            offline=args.replay or os.getenv("HR_OFFLINE") == "1",
            checkpoint=args.checkpoint,
        )
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
