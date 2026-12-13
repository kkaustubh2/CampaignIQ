"""Synthetic Gemini replies for offline tests."""

import json

from campaign_planner.reasoning.prompt import SCHEMA


def sample_response(prompt, schema, *, model):
    """Build a synthetic response for integration tests. Never used in production."""
    p = json.JSONDecoder().raw_decode(prompt.split("\n\nCutoff evidence\n", 1)[1])[0]
    if schema != SCHEMA:
        raise AssertionError("Incorrect API schema")
    evidence = p["computed_candidates"]
    selected = next(
        (x for x in evidence if x["disposition"] == "funded"), evidence[0] if evidence else None
    )
    test_target = next(
        (t for t in p["test_targets"] if t["opening_segment_ids"]),
        p["test_targets"][0] if p["test_targets"] else None,
    )
    test = []
    if test_target:
        segment = next(iter(test_target["opening_segment_ids"]), "")
        test.append(
            dict(
                ad_id=test_target["ad_id"],
                scope_id=test_target["scope_id"],
                opening_segment_id=segment,
                control_request="",
                single_change="Show the qualifying action in the opening.",
                hypothesis="A more specific opening could improve the qualifying result.",
                source_ids=[test_target["ad_id"]] + ([segment] if segment else []),
            )
        )
    reasoning = {
        "intent": dict(
            summary="Select the supported rollout for the requested outcome.",
            explain_scope=False,
            compare_funnel=False,
            funnel_request="",
            stress_secondary=False,
            benchmark_delivery_id="",
        ),
        "uncertainty": "Review any unsettled evidence before changing the rollout.",
        "rationale": "Use the cleared placements and hold the remaining budget.",
        "assessments": [
            dict(
                ad_id=selected["ad_variant_id"],
                scope_id=selected["scope"]["scope_id"],
                disposition=selected["disposition"],
                reasoning="Check the verified results for this placement.",
                source_ids=[selected["ad_variant_id"]],
            )
        ]
        if selected
        else [],
        "comparisons": [
            dict(
                comparison_id=cid,
                interpretation="Use the recorded arms within their measured scope.",
                source_ids=[cid],
            )
            for cid in p["recorded_comparisons"]
        ],
        "creative": [],
        "test": test,
    }
    return dict(
        provider="Google Gemini",
        model=model,
        finish_reason="STOP",
        text=json.dumps(reasoning),
        input_tokens=1,
        output_tokens=1,
        cost_usd=None,
    )
