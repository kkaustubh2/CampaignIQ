"""Read recorded model calls from scored traces and checkpoints."""

import json
from graphlib import TopologicalSorter

from campaign_planner.output.contract import require


def call_groups(trace):
    return [*trace.get("earlier_attempts", []), [trace["model"], *trace.get("steps", [])]]


def replay_models(cache):
    models = tuple(dict.fromkeys(item["model"] for item in cache.values()))
    require(models, "Gemini replay requires saved Gemini responses.")
    return models


def load_cache(path):
    cache = {}
    model_order = None
    with path.open(encoding="utf-8") as f:
        for row in f:
            obj = json.loads(row)
            if "model" in obj:
                if model_order is None:
                    model_order = TopologicalSorter()
                groups = call_groups(obj)
                previous = ()
                # Scored traces follow case order. Each case records its model order.
                for group in groups:
                    model = group[0]["response"]["model"]
                    model_order.add(model, *previous)
                    previous = (model,)
                obj = {call["key"]: call["response"] for group in groups for call in group}
            cache.update(obj)
    require(
        all(entry.get("provider") == "Google Gemini" for entry in cache.values()),
        "Expected a Gemini cache",
    )
    if model_order is not None:
        rank = {model: index for index, model in enumerate(model_order.static_order())}
        cache = dict(sorted(cache.items(), key=lambda item: rank.get(item[1]["model"], len(rank))))
    return cache
