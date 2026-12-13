"""Campaign reasoning over a bounded, point-in-time evidence packet."""

import json
import os
import re
import unicodedata
from copy import deepcopy
from fractions import Fraction
from itertools import zip_longest

from campaign_planner.evidence.placement import LOCATION_BLOCKERS
from campaign_planner.output.contract import require
from campaign_planner.output.explanation import citations, explain
from campaign_planner.output.presentation import has_peer_terms
from campaign_planner.planning.comparisons import analyzed, feasibility
from campaign_planner.planning.request_terms import delivery_references, terms
from campaign_planner.reasoning.gemini import GeminiRequestError, generate, key_for
from campaign_planner.reasoning.prompt import ARRAY_LIMITS, INSTRUCTIONS, QUALITATIVE_RULE, SCHEMA


SOURCE_ID = re.compile(
    r"\b(?:scope|delivery|ad|case|campaign|ab-test|arm|outcome-report|secondary-report|ad-limit|video-segment|segment-report)_\d+\b"
)
PROSE_SOURCE_ID = re.compile(SOURCE_ID.pattern, re.IGNORECASE)
QUANTITY_WORD = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundreds?|thousands?|millions?|billions?|trillions?|"
    r"half|halves|quarters?|thirds?|dozens?|twice|thrice|"
    r"double[ds]?|triple[ds]?)\b",
    re.IGNORECASE,
)
CURRENCY_AND_RATE_MARKS = "$€£¥₹%‰‱"


class AssessmentError(ValueError):
    """An assessment row or its selection needs correction."""


class NumericClaim(ValueError):
    """The model supplied a quantity where only qualitative prose is allowed."""


def mask_quantities(value):
    """For repair, remove quantities from the prompt while preserving evidence IDs."""
    if isinstance(value, dict):
        return {key: mask_quantities(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_quantities(entry) for entry in value]
    if type(value) in (int, float):
        return "[verified value]"
    if isinstance(value, str):
        text = unicodedata.normalize("NFKC", value)
        fields = []
        previous = 0
        for match in SOURCE_ID.finditer(text):
            fields.append(mask_text(text[previous : match.start()]))
            fields.append(match[0])
            previous = match.end()
        fields.append(mask_text(text[previous:]))
        return "".join(fields)
    return value


def mask_text(text):
    text = "".join(
        "#" if char.isnumeric() or char in CURRENCY_AND_RATE_MARKS else char for char in text
    )
    return re.sub(r"#+", "[value]", QUANTITY_WORD.sub("#", text))


class Evidence:
    def __init__(self, packet, lines, allocations, left):
        self.packet = packet
        self.request = packet["request"]
        self.lines = {(x["ad"]["ad_id"], x["scope"]["scope_id"]): x for x in lines}
        self.eligible = {
            pair: x
            for pair, x in self.lines.items()
            if x["scope"]["eligible"]
            and x["scope"]["case_id"] == self.request["case_id"]
            and x["ad"]["ad_source"] == "campaign"
            and x["ad"]["campaign_id"] == self.request["campaign_id"]
        }
        self.refs = {r["source_id"]: r["detail"] for r in citations(packet, lines)}
        self.allowed_source_ids = frozenset(self.refs)
        self.prose_ids = self.allowed_source_ids | {
            record["arm_id"] for record in packet["ab_tests"]
        }
        self.comparisons = analyzed(packet, lines)
        self.analyzed = {c["comparison_id"]: c for c in self.comparisons}
        self.terms = feasibility(packet, lines, left)
        self.rules = terms(self.request)
        peers = {ad["ad_id"] for ad in packet["ads"] if ad["ad_source"] == "peer"}
        self.reference_deliveries = tuple(
            dict.fromkeys(
                delivery_references(self.request)
                + tuple(
                    delivery["delivery_id"]
                    for delivery in packet["deliveries"]
                    if delivery["ad_id"] in peers
                )
            )
        )
        self.creative = []
        self.test_targets = {}
        for pair, x in self.eligible.items():
            if (LOCATION_BLOCKERS | {"placement mismatch"}).intersection(x["issues"]):
                continue
            if self.rules.zero_outcome_test_ad and (
                pair[0] != self.rules.zero_outcome_test_ad
                or x["metric"]["qualifying_outcomes"] != 0
            ):
                continue
            segments = {
                v["segment_report_id"]: v
                for v in packet["video_segment_metrics"]
                if v["delivery_id"] in x["metric"]["delivery_ids"]
            }
            self.test_targets[pair] = segments
            if x.get("spec"):
                self.creative.append(
                    dict(
                        ad_variant_id=pair[0],
                        element="approved placement",
                        reference=x["proof"]["evidence"],
                        proposed_change="Preserve the approved creative, subject to the rollout checks.",
                    )
                )
        self.refill = next(
            (a for a in packet["ab_tests"] if "refill delivery" in a["assignment_method"].lower()),
            None,
        )
        self.test_required = bool(self.terms or self.refill) and bool(self.test_targets)
        self.funnel_events = {
            report["event"]
            for report in packet["outcome_reports"]
            if report["stage"] == "funnel" and report["count"] is not None
        }
        self.left = left
        self.facts = explain(
            packet, lines, allocations, left, self.comparisons, intent={}
        )
        self.allocations = allocations
        funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in allocations}
        self.dispositions = {
            pair: (
                "funded" if pair in funded else "blocked" if x["issues"] else "eligible_unfunded"
            )
            for pair, x in self.lines.items()
        }

    def assessment_shortlist(self):
        priority = {"funded": 0, "eligible_unfunded": 2, "blocked": 3}
        pairs = sorted(
            self.lines,
            key=lambda pair: (
                priority[self.dispositions[pair]] if pair in self.eligible else 4,
                -self.lines[pair]["score"],
                pair,
            ),
        )
        return [
            dict(
                ad_id=pair[0],
                scope_id=pair[1],
                disposition=self.dispositions[pair],
                source_ids=[pair[0], *self.lines[pair]["metric"]["delivery_ids"][:1]],
            )
            for pair in pairs[: ARRAY_LIMITS["assessments"]]
        ]

    @staticmethod
    def opening_segment(segments):
        # Prefer a relevant observed replacement shot over the original opening.
        usable = [
            row
            for row in segments.values()
            if row["playbacks_at_start"] and row["cta_clicks"] is not None
        ]
        if not usable:
            return None
        later = [row for row in usable if row["segment_start_ms"] > 0]
        return min(
            later or usable,
            key=lambda row: (
                -Fraction(row["cta_clicks"], row["playbacks_at_start"]),
                -row["playbacks_at_start"],
                row["segment_start_ms"],
                row["segment_report_id"],
            ),
        )

    def default_opening_control(self):
        viable = [
            pair for pair, segments in self.test_targets.items() if self.opening_segment(segments)
        ]
        return min(
            viable,
            default=None,
            key=lambda pair: (
                self.dispositions[pair] != "funded",
                self.dispositions[pair] == "blocked",
                -self.lines[pair]["score"],
                pair,
            ),
        )

    def opening_guidance(self):
        pair = self.default_opening_control()
        if not pair:
            return None
        segment = self.opening_segment(self.test_targets[pair])
        return dict(
            ad_id=pair[0],
            scope_id=pair[1],
            opening_segment_id="auto",
            resolved_segment_id=segment["segment_report_id"],
        )

    def resolve_test(self, item):
        requested = (item["ad_id"], item["scope_id"])
        require(requested in self.test_targets, "Choose a listed test target")
        selection = item["opening_segment_id"]
        require(
            isinstance(selection, str), "Choose auto for a video opening or leave the segment empty"
        )
        require(
            not selection or selection == "auto" or selection in self.test_targets[requested],
            "Use auto or select a recorded segment from the listed control",
        )
        control = item["control_request"]
        question = self.request["question"]
        require(isinstance(control, str), "Use an exact request clause or empty control_request")
        if selection and selection != "auto" and selection in SOURCE_ID.findall(question):
            return requested, self.test_targets[requested][selection]
        if control:
            market = (
                self.lines[requested]["scope"]["region"]
                or self.lines[requested]["scope"]["country"]
            )
            has_market = bool(
                market and re.search(r"(?<!\w)" + re.escape(market) + r"(?!\w)", control, re.I)
            )
            require(
                control in question and (requested[0] in SOURCE_ID.findall(control) or has_market),
                "A specified test control must cite an exact request clause naming its ad or market",
            )
            pair = requested
        elif selection:
            pair = self.default_opening_control()
        else:
            pair = requested
        require(pair is not None, "Choose a supported control for the proposed treatment")
        segment = self.opening_segment(self.test_targets[pair]) if selection else None
        require(
            not selection or segment, "An opening experiment needs observed video from its control"
        )
        return pair, segment

    def funnel_requested(self, intent):
        quote = intent["funnel_request"]
        require(isinstance(quote, str), "Use exact request wording or empty funnel_request")
        if not intent["compare_funnel"] or not quote or quote not in self.request["question"]:
            return False
        # A completed primary or pending quality check is not an upstream
        # event. Validate the cue against the actual funnel vocabulary.
        tokens = {word.rstrip("s") for word in re.findall(r"[a-z]+", quote.lower())}
        event_words = {
            word.rstrip("s")
            for event in self.funnel_events
            for word in event.split("_")
            if word not in {"ad", "attributed", "new", "first", "next", "step", "eligible"}
        }
        primary_words = {word.rstrip("s") for word in self.request["success_event"].split("_")}
        return bool(tokens & (event_words - primary_words))

    def prompt(self, *, qualitative_repair=False, minimal=False):
        data = {
            "request": self.request,
            "brief": self.packet["brief"],
            "rollout": self.allocations,
            "computed_candidates": [
                {
                    **x["metric"],
                    "cap_usd": x["cap"],
                    "blockers": x["issues"],
                    "disposition": self.dispositions[(x["ad"]["ad_id"], x["scope"]["scope_id"])],
                    "creative_evidence": x.get("proof", {}).get("evidence") or x["cue"],
                    "placement_rule": x.get("spec"),
                    "limit_id": x["limit"].get("limit_id"),
                }
                for x in self.lines.values()
            ],
            "assessment_shortlist": self.assessment_shortlist(),
            "observed_funnel_events": sorted(self.funnel_events),
            "allowed_source_ids": sorted(self.allowed_source_ids),
            "source_index": self.refs,
            "verified_summary": self.facts,
            "creative_constraints_and_context": self.creative,
            "recorded_comparisons": self.analyzed,
            "reference_deliveries": self.reference_deliveries,
            "test_targets": [
                {"ad_id": aid, "scope_id": sid, "opening_segment_ids": sorted(segments)}
                for (aid, sid), segments in self.test_targets.items()
            ],
            "preferred_video_opening": self.opening_guidance(),
            "test_required": self.test_required,
            "required_retest_treatment": self.refill["changed_element"] if self.refill else None,
            "test_feasibility": self.terms,
        }
        if minimal:
            # Retry with fact fields and identifiers from the same case.
            # The full packet remains in Python for output validation.
            data.pop("brief")
            data.pop("verified_summary")
            data.pop("creative_constraints_and_context")
            data["source_index"] = {source: "Cutoff-filtered evidence ID" for source in self.refs}
            for row in data["computed_candidates"]:
                row.pop("creative_evidence", None)
                row["placement_rule"] = bool(row["placement_rule"])
            data["recorded_comparisons"] = {
                key: {"arms": comparison["arms"]} for key, comparison in self.analyzed.items()
            }
            data["required_retest_treatment"] = bool(self.refill)
        if qualitative_repair:
            data = mask_quantities(data)
        return (
            INSTRUCTIONS
            + "\n"
            + QUALITATIVE_RULE
            + "\n\nCutoff evidence\n"
            + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            + "\n\n"
            + QUALITATIVE_RULE
        )

    def check_text(self, item, fields, label):
        for field in fields:
            value = item.get(field)
            require(
                type(value) is str and 0 < len(value.strip()) <= 1200,
                f"{label}.{field} must be concise text",
            )
            text = unicodedata.normalize("NFKC", value)
            for ref in PROSE_SOURCE_ID.findall(text):
                require(ref.casefold() in self.prose_ids, f"{label}.{field} mentions an unavailable ID")
            prose = PROSE_SOURCE_ID.sub(" ", text)
            if any(
                char.isnumeric() or char in CURRENCY_AND_RATE_MARKS for char in prose
            ) or QUANTITY_WORD.search(prose):
                raise NumericClaim(f"{label}.{field} contains an unvalidated amount or rate")

    def check(self, item, fields, label):
        self.check_text(item, fields, label)
        refs = item.get("source_ids")
        require(
            isinstance(refs, list)
            and 0 < len(refs) <= 8
            and all(isinstance(ref, str) and ref in self.allowed_source_ids for ref in refs),
            f"{label} needs valid source IDs from the packet",
        )
        return " [" + ", ".join(dict.fromkeys(refs)) + "]"

    def summary_citations(self, decision):
        """Include request context, then take evidence in turn from each decision section."""
        refs = [self.request["case_id"], self.request["campaign_id"]]
        groups = []
        for key in ("assessments", "comparisons", "test", "creative"):
            groups.append(
                list(
                    dict.fromkeys(
                        ref
                        for item in decision[key]
                        for ref in item["source_ids"]
                        if ref not in refs
                    )
                )
            )
        refs.extend(ref for group in zip_longest(*groups) for ref in group if ref is not None)
        return list(dict.fromkeys(refs))[:8]

    def render(self, decision):
        if isinstance(decision, dict) and "assessments" not in decision:
            raise AssessmentError("The assessments list is missing")
        require(
            isinstance(decision, dict) and decision.keys() == SCHEMA["properties"].keys(),
            "Expected all structured campaign fields",
        )
        self.check_text(decision, ("uncertainty", "rationale"), "summary")
        intent = decision["intent"]
        require(
            isinstance(intent, dict)
            and intent.keys() == SCHEMA["properties"]["intent"]["properties"].keys(),
            "Use the structured intent fields",
        )
        self.check_text(intent, ("summary",), "intent")
        require(
            all(
                type(intent[key]) is bool
                for key in ("explain_scope", "compare_funnel", "stress_secondary")
            ),
            "Intent flags must be boolean",
        )
        reference = intent["benchmark_delivery_id"]
        require(
            reference == "" or reference in self.reference_deliveries,
            "Benchmark must use a listed reference delivery ID",
        )
        notes = []
        for key, limit in ARRAY_LIMITS.items():
            items = decision[key]
            if key == "assessments":
                if not isinstance(items, list) or len(items) > limit:
                    raise AssessmentError(
                        f"assessments must be an array with at most {limit} objects"
                    )
                if not all(isinstance(v, dict) for v in items):
                    raise AssessmentError("assessments must contain objects")
            else:
                require(
                    isinstance(items, list)
                    and len(items) <= limit
                    and all(isinstance(v, dict) for v in items),
                    f"Invalid {key}",
                )
        if not decision["assessments"] and self.lines:
            raise AssessmentError("Assess at least one candidate")
        assessed = set()
        for item in decision["assessments"]:
            if item.keys() != SCHEMA["properties"]["assessments"]["items"]["properties"].keys():
                raise AssessmentError("Use all required assessment fields")
            pair = (item["ad_id"], item["scope_id"])
            if not all(isinstance(part, str) for part in pair) or pair not in self.lines:
                raise AssessmentError("Assessment references an unknown ad and scope")
            if pair in assessed or self.dispositions[pair] != item["disposition"]:
                raise AssessmentError("Use each assessed pair once with its computed disposition")
            assessed.add(pair)
            try:
                cite = self.check(item, ("reasoning",), "assessment")
                require(
                    bool(
                        set(item["source_ids"])
                        & {*pair, *self.lines[pair]["metric"]["delivery_ids"]}
                    ),
                    "Assessment needs a source for the selected candidate",
                )
            except NumericClaim:
                raise
            except ValueError as exc:
                raise AssessmentError(str(exc)) from exc
            notes.append(f"{pair[0]} in {pair[1]}. {item['reasoning']}{cite}")
        if self.allocations and not any(self.dispositions[pair] == "funded" for pair in assessed):
            raise AssessmentError("Assess at least one funded candidate")

        comparisons, creative = deepcopy(self.comparisons), deepcopy(self.creative)
        comparisons_by_id = {
            c["comparison_id"]: c for c in comparisons if c["status"] == "analyzed"
        }
        used = set()
        for item in decision["comparisons"]:
            cid = item["comparison_id"]
            require(
                cid in comparisons_by_id and cid in item["source_ids"] and cid not in used,
                "Interpret each recorded comparison at most once and cite its ID",
            )
            cite = self.check(item, ("interpretation",), "comparison")
            comparisons_by_id[cid]["finding"] += " " + item["interpretation"] + cite
            used.add(cid)

        for item in decision["creative"]:
            pair = (item["ad_id"], item["scope_id"])
            require(pair in self.eligible, "Creative advice requires an eligible client placement")
            cite = self.check(item, ("recommendation",), "creative")
            require(pair[0] in item["source_ids"], "Cite the creative ad ID")
            x = self.eligible[pair]
            require(
                not has_peer_terms(item["recommendation"], self.packet, x["ad"]),
                "Use only the client offer in creative recommendations",
            )
            require(type(item["new_concept"]) is bool, "Set new_concept to true or false")
            if item["new_concept"]:
                inspiration = next(
                    (
                        a
                        for a in self.packet["ads"]
                        if a["ad_source"] == "peer"
                        and a["ad_id"] in item["source_ids"]
                        and a["ad_copy"]
                    ),
                    None,
                )
                require(inspiration, "A new concept needs a cited peer creative")
                creative.append(
                    dict(
                        ad_variant_id=None,
                        element="new creative",
                        reference=inspiration["ad_copy"],
                        proposed_change="For review only. " + item["recommendation"] + cite,
                    )
                )
                continue
            detail = (
                x.get("proof", {}).get("evidence")
                or x["cue"]
                or x["ad"]["ad_copy"]
                or x["ad"]["cta"]
            )
            require(detail, "No creative evidence for the proposed placement")
            current = next((c for c in creative if c["ad_variant_id"] in (pair[0], None)), None)
            if current:
                current["proposed_change"] += " For review only. " + item["recommendation"] + cite
            elif not any("spec" in y for y in self.eligible.values()):
                creative.append(
                    dict(
                        ad_variant_id=pair[0],
                        element="creative",
                        reference=detail,
                        proposed_change="For review only. " + item["recommendation"] + cite,
                    )
                )

        require(
            not self.test_required or decision["test"], "Supply the priced test or assignment rerun"
        )
        for item in decision["test"]:
            cite = self.check(item, ("single_change", "hypothesis"), "test")
            require(item["ad_id"] in item["source_ids"], "Cite the listed control ad")
            pair, segment = self.resolve_test(item)
            change = item["single_change"]
            require(
                not has_peer_terms(change, self.packet, self.eligible[pair]["ad"]),
                "Use only the client offer in the proposed treatment",
            )
            segment_id = ""
            if segment:
                segment_id = segment["segment_report_id"]
                start = segment["segment_start_ms"] / 1000
                end = segment["segment_end_ms"] / 1000
                change = (
                    f"Move the observed shot at {start:g}–{end:g}s ({segment_id}) to the opening."
                )
                refs = list(dict.fromkeys([pair[0], segment_id, pair[1]]))
                if pair == (item["ad_id"], item["scope_id"]):
                    refs = list(dict.fromkeys([*refs, *item["source_ids"]]))
                cite = " [" + ", ".join(refs[:8]) + "]"
            fixed = [
                pair[1] + " audience and placement",
                "offer",
                "destination",
                "CTA",
                "equal spend",
                "same reporting window",
            ]
            if self.eligible[pair].get("spec"):
                fixed.append("currently approved creative cues and placement requirements")
            if crop := self.eligible[pair].get("location", {}).get("crop_percent"):
                fixed.append(f"signed top {crop:g}% storefront crop")
            if self.refill:
                segment_id = ""
                change = self.refill["changed_element"]
                fixed.extend(
                    ["original assignment roster", "no refills or post-assignment targeting"]
                )
            r = self.request
            direction = "lower" if r["objective"] == "cost_per_outcome" else "higher"
            comparisons.append(
                dict(
                    status="proposed",
                    comparison_id=None,
                    target_ad_id=pair[0],
                    target_scope_id=pair[1],
                    opening_segment_id=segment_id,
                    arms=[pair[0] + " unchanged", "same ad with one edit"],
                    varied=[change],
                    held_fixed=fixed,
                    decision_rule=f"Randomize disjoint users after budget, scope and placement approval. "
                    f"Switch only after both arms settle with {direction} {r['objective']} "
                    f"for {r['success_event']} and {r['secondary_metric']} "
                    f"{r['secondary_operator']} {r['secondary_limit_pct']}%.",
                    hypothesis=item["hypothesis"] + cite,
                    **self.terms,
                )
            )
        summary_refs = " [" + ", ".join(self.summary_citations(decision)) + "]"
        notes.insert(
            0, intent["summary"].strip() + " " + decision["rationale"].strip() + summary_refs
        )
        flags = dict(
            intent,
            compare_funnel=self.funnel_requested(intent),
            benchmark_deliveries=[reference] if reference else [],
        )
        facts = explain(
            self.packet,
            list(self.lines.values()),
            self.allocations,
            self.left,
            comparisons,
            intent=flags,
        )
        notes.extend([decision["uncertainty"] + summary_refs, facts])
        return creative, comparisons, " ".join(notes)


class ResponseReplayError(ValueError):
    def __init__(self, message, calls, *, exhausted=False):
        super().__init__(message)
        self.calls = calls
        self.exhausted = exhausted


def reason(evidence, model, cache, *, offline=False, checkpoint=None):
    prompt = evidence.prompt()
    calls = []
    max_attempts = 4
    attempt = 0
    minimal = False
    while attempt < max_attempts:
        key = key_for(model, prompt, SCHEMA)
        if key not in cache:
            if offline:
                raise ResponseReplayError(
                    f"Missing Gemini replay response for {evidence.request['case_id']}", calls
                )
            try:
                cache[key] = generate(model, prompt, SCHEMA)
            except GeminiRequestError as exc:
                if exc.code != "recitation" or minimal:
                    raise
                cache[key] = {
                    "provider": "Google Gemini",
                    "model": model,
                    "finish_reason": "REQUEST_BLOCKED",
                    "provider_code": "recitation",
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cost_usd": None,
                }
                print(
                    f"{evidence.request['case_id']}: Gemini rejected the prompt. "
                    "Retrying with the same model and a shorter evidence packet.",
                    flush=True,
                )
            if checkpoint:
                with checkpoint.open("a", encoding="utf-8") as f:
                    print(json.dumps({key: cache[key]}), file=f)
                    f.flush()
                    os.fsync(f.fileno())
        response = cache[key]
        call = dict(key=key, prompt=prompt, response=response)
        calls.append(call)
        if response.get("provider_code") == "recitation":
            require(not minimal, "Gemini rejected even the shortened prompt")
            call["rejection"] = "Provider recitation block"
            minimal = True
            prompt = evidence.prompt(minimal=True)
            continue
        numeric_rejection = False
        assessment_rejection = False
        try:
            require(
                response["finish_reason"] == "STOP", "Gemini did not finish the structured answer"
            )
            decision = json.loads(response["text"])
            rendered = evidence.render(decision)
        except AssessmentError as exc:
            assessment_rejection = True
            call["rejection"] = str(exc)
        except NumericClaim as exc:
            numeric_rejection = True
            call["rejection"] = str(exc)
        except (TypeError, KeyError, IndexError, AttributeError):
            call["rejection"] = (
                "Invalid field types or missing fields. Match the requested JSON schema."
            )
        except ValueError as exc:
            call["rejection"] = str(exc)
        else:
            call["effective_intent"] = {
                **{
                    key: decision["intent"][key]
                    for key in ("explain_scope", "stress_secondary", "benchmark_delivery_id")
                },
                "compare_funnel": evidence.funnel_requested(decision["intent"]),
            }
            return rendered, calls
        prompt = (
            evidence.prompt(qualitative_repair=numeric_rejection, minimal=minimal)
            + "\n\nPrevious answer was rejected. Regenerate the full JSON. Correct this issue: "
            + call["rejection"]
        )
        if assessment_rejection:
            example = evidence.assessment_shortlist()[:1]
            for row in example:
                row["reasoning"] = (
                    "Use the verified outcome and secondary result for this placement."
                )
            prompt += (
                "\nCorrect assessments before rewriting anything else. Use exactly this compact "
                "list shape. Keep its row IDs, disposition, and source IDs. Give a concise "
                "evidence-specific qualitative reason. Do not add other assessment rows."
                "\nAssessments example: " + json.dumps(example)
            )
        if numeric_rejection:
            prompt += (
                "\nRewrite the flagged field as qualitative reasoning. Remove every quantity "
                "rather than paraphrasing the number in words. Keep the causal or decision "
                "explanation and its valid source IDs. Python will insert the exact figures."
            )
        if attempt:
            prompt += (
                "\nFinal repair. Keep the verified rollout. Use a short assessment of a "
                "listed candidate and preserve all required test or comparison evidence. "
                "For an optional creative recommendation without a cited peer creative, "
                "use an existing client ad and set new_concept=false, or leave creative empty "
                "if the recommendation is unsupported. Do not invent a peer or cite internal "
                "labels. Omit any unsupported optional claim. Return the complete schema."
                "\nRejections so far: " + json.dumps([prior["rejection"] for prior in calls])
            )
        if attempt == max_attempts - 2:
            prompt += (
                "\nIn prose, describe placements by market, audience, format, or role. "
                "Keep identifiers in the structured ID fields and source_ids only. "
                "Write a short sentence for each prose field and use the provided evidence "
                "to explain the decision qualitatively."
            )
        attempt += 1
    raise ResponseReplayError(
        f"{evidence.request['case_id']}: Gemini plan rejected after {max_attempts - 1} repairs: {calls[-1]['rejection']}",
        calls,
        exhausted=True,
    )
