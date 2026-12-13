"""Build a validated plan and replay recorded model responses."""

import os

from campaign_planner.output.contract import HEADER
from campaign_planner.output.presentation import format_plan
from campaign_planner.output.validation import validate
from campaign_planner.planning.allocation import allocate, candidates
from campaign_planner.reasoning.decision import Evidence, reason, ResponseReplayError
from campaign_planner.reasoning.gemini import model_name


def solve(packet, cache, *, model_id=None, offline=False, checkpoint=None):
    r = packet["request"]
    lines = candidates(packet)
    alloc, left = allocate(r, lines)
    evidence = Evidence(packet, lines, alloc, left)
    (creative, tests, rationale), calls = reason(
        evidence,
        model_id or model_name(),
        cache,
        offline=offline or os.getenv("HR_OFFLINE") == "1",
        checkpoint=checkpoint,
    )
    model, *steps = calls
    plan = dict(
        zip(
            HEADER,
            [
                r["case_id"],
                alloc,
                left,
                [x["metric"] for x in lines],
                creative,
                tests,
                [],
                rationale,
            ],
        )
    )
    plan = format_plan(packet, lines, plan)
    validate(plan, packet, lines)
    return plan, dict(packet=packet, candidates=lines, model=model, steps=steps, plan=plan)


class CaseReplayError(ValueError):
    def __init__(self, case, errors):
        super().__init__(f"Missing a validated Gemini response for {case}")
        self.errors = errors


def replay_case(packet, cache, models):
    errors = {}
    for model in models:
        try:
            plan, trace = solve(packet, cache, model_id=model, offline=True)
        except ResponseReplayError as exc:
            errors[model] = exc
        else:
            if earlier := [exc.calls for exc in errors.values() if exc.calls]:
                trace["earlier_attempts"] = earlier
            return plan, trace
    raise CaseReplayError(packet["request"]["case_id"], errors)
