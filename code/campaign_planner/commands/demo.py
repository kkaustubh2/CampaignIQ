"""Explain a single campaign without modifying the submission."""

import argparse
import json
from pathlib import Path

from campaign_planner.agent import replay_case, solve
from campaign_planner.evidence.archive import Archive, requests
from campaign_planner.paths import TRACE
from campaign_planner.reasoning.trace import load_cache, replay_models


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py demo", description=__doc__)
    parser.add_argument("--case", help="Case ID. Live mode defaults to the first sample.")
    parser.add_argument("--live", action="store_true", help="Query the configured Gemini API")
    parser.add_argument("--cache", type=Path, help="Read a Gemini checkpoint or trace for offline replay")
    args = parser.parse_args(argv)
    case = args.case
    scored = requests()
    available = requests(sample=True) + scored
    if not case and args.live:
        case = available[0]["case_id"]
    source = args.cache or TRACE
    if not args.live and not source.is_file():
        parser.error("Provide a saved Gemini checkpoint with --cache and select a case with --case")
    if not case:
        if args.cache:
            parser.error("Select a case with --case when using an explicit cache")
        with source.open() as f:
            example = max(map(json.loads, f), key=lambda trace: len(trace["steps"]))
        case = example["plan"]["case_id"]
    request = next((r for r in available if r["case_id"] == case), None)
    if not request:
        parser.error("Unknown case for the selected mode")
    archive = Archive()
    try:
        packet = archive.packet(request)
        if args.live:
            plan, trace = solve(packet, {})
        else:
            cache = load_cache(source)
            plan, trace = replay_case(packet, cache, replay_models(cache))
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        archive.close()
    print("Live inference" if args.live else "Offline replay", case, request["as_of"])
    print(request["question"])
    calls = [trace["model"], *trace["steps"]]
    for call in calls:
        response = call["response"]
        print(
            "\n",
            response["model"],
            response["input_tokens"],
            "input tokens,",
            response["output_tokens"],
            "output tokens",
        )
        print(call["prompt"])
        print("=>", response.get("text", response["finish_reason"]))
        if call.get("rejection"):
            print("Rejected.", call["rejection"])
    if args.live:
        responses = [call["response"] for call in calls]
        input_tokens = sum(response["input_tokens"] for response in responses)
        output_tokens = sum(response["output_tokens"] for response in responses)
        reasoning_tokens = sum(response.get("reasoning_tokens", 0) for response in responses)
        print(f"\nGemini API calls {len(calls)} · repair calls {len(calls) - 1}")
        print(
            f"Tokens {input_tokens} input · {output_tokens} output including "
            f"{reasoning_tokens} reasoning · {input_tokens + output_tokens} total"
        )
    print("\nValidated plan")
    print(plan["rationale"])
    for rec in plan["creative_recommendations_json"]:
        print(rec["proposed_change"])
