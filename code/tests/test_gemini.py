"""Offline tests for the Gemini API contract and deterministic plan boundary."""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from campaign_planner.agent import replay_case, solve
from campaign_planner.evaluation.review import review
from campaign_planner.evidence.archive import Archive, requests
from campaign_planner.output.contract import require
from campaign_planner.planning.allocation import allocate, candidates
from campaign_planner.reasoning.decision import Evidence
from campaign_planner.reasoning.gemini import generate, key_for, model_name
from campaign_planner.reasoning.prompt import SCHEMA
from campaign_planner.reasoning.trace import call_groups

from tests.fixtures import sample_response


class GeminiChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"HR_OFFLINE": "0"}))

    def test_sdk_interactions_contract(self):
        result = SimpleNamespace(
            status="completed",
            model="gemini-test",
            output_text="{}",
            usage=SimpleNamespace(
                total_input_tokens=100, total_output_tokens=20, total_thought_tokens=30
            ),
        )
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "test-key",
                    "GEMINI_INPUT_USD_PER_MILLION": "1",
                    "GEMINI_OUTPUT_USD_PER_MILLION": "2",
                },
            ),
            patch("campaign_planner.reasoning.gemini.load_sdk") as load,
        ):
            sdk = MagicMock()
            load.return_value = (sdk, (Exception,))
            client = sdk.Client.return_value.__enter__.return_value
            client.interactions.create.return_value = result
            response = generate("gemini-test", "prompt", SCHEMA)
        sdk.Client.assert_called_once_with(api_key="test-key")
        client.interactions.create.assert_called_once_with(
            model="gemini-test",
            input="prompt",
            response_format={"type": "text", "mime_type": "application/json", "schema": SCHEMA},
            store=False,
            timeout=120,
        )
        self.assertEqual(response["finish_reason"], "STOP")
        self.assertEqual(response["text"], "{}")
        self.assertEqual(response["output_tokens"], 50)
        self.assertAlmostEqual(response["cost_usd"], 0.0002)
        self.assertNotIn("test-key", repr(response))

    def test_api_error_keeps_status_and_redacts_credentials(self):
        class APIError(Exception):
            code = 429
            status = "RESOURCE_EXHAUSTED"
            message = "Quota exceeded for test-key"

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch("campaign_planner.reasoning.gemini.load_sdk") as load,
        ):
            sdk = MagicMock()
            load.return_value = (sdk, (APIError,))
            client = sdk.Client.return_value.__enter__.return_value
            client.interactions.create.side_effect = APIError()
            with self.assertRaisesRegex(ValueError, "429 RESOURCE_EXHAUSTED") as caught:
                generate("gemini-test", "prompt", SCHEMA)
        self.assertIn("Quota exceeded", str(caught.exception))
        self.assertNotIn("test-key", str(caught.exception))

    def test_interactions_bad_request_keeps_status(self):
        class BadRequestError(Exception):
            status_code = 400
            message = "The schema produces too many states for serving."

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch("campaign_planner.reasoning.gemini.load_sdk") as load,
        ):
            sdk = MagicMock()
            load.return_value = (sdk, (BadRequestError,))
            client = sdk.Client.return_value.__enter__.return_value
            client.interactions.create.side_effect = BadRequestError()
            with self.assertRaisesRegex(ValueError, r"\(400\).*too many states"):
                generate("gemini-test", "prompt", SCHEMA)

    def test_model_default_and_override(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(model_name(), "gemini-3.5-flash-lite")
        with patch.dict(os.environ, {"ORCHESTRATE_MODEL": "models/gemini-exp"}):
            self.assertEqual(model_name(), "gemini-exp")

    def test_sample_requests_and_evaluator_with_mock_responses(self):
        archive = Archive()
        self.addCleanup(archive.close)
        with patch("campaign_planner.reasoning.decision.generate", side_effect=lambda m, p, s: sample_response(p, s, model=m)):
            for r in requests(True):
                with self.subTest(case_id=r["case_id"]):
                    packet = archive.packet(r)
                    plan, trace = solve(packet, {}, model_id="gemini-test")
                    self.assertIn(review(packet, trace, plan)[0], ("PASS", "REVIEW"))
                    self.assertIn("Select the supported rollout", plan["rationale"])

    def test_case_allowlist_and_first_response(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        alloc, left = allocate(packet["request"], lines)
        evidence = Evidence(packet, lines, alloc, left)
        props = SCHEMA["properties"]
        self.assertNotIn("source_ids", props)
        role_props = [
            props[key]["items"]["properties"]
            for key in ("assessments", "comparisons", "creative", "test")
        ]
        for fields in role_props:
            self.assertEqual(fields["source_ids"]["items"], {"type": "string"})
            self.assertNotIn("maxItems", fields["source_ids"])
        data = json.JSONDecoder().raw_decode(
            evidence.prompt().split("\n\nCutoff evidence\n", 1)[1]
        )[0]
        self.assertEqual(set(data["allowed_source_ids"]), evidence.allowed_source_ids)
        self.assertEqual(set(data["source_index"]), evidence.allowed_source_ids)
        self.assertNotIn("reference_test_design", data["allowed_source_ids"])
        self.assertIn("ab-test_01", data["allowed_source_ids"])
        model = "gemini-test"
        response = sample_response(evidence.prompt(), SCHEMA, model=model)
        with patch("campaign_planner.reasoning.decision.generate", return_value=response) as generate_stub:
            plan, trace = solve(packet, {}, model_id=model)
        generate_stub.assert_called_once_with(model, evidence.prompt(), SCHEMA)
        self.assertEqual(trace["steps"], [])
        self.assertEqual(review(packet, trace, plan)[0], "PASS")

    def test_summary_citations_deduplicate_and_cap_valid_child_ids(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        alloc, left = allocate(packet["request"], lines)
        evidence = Evidence(packet, lines, alloc, left)
        response = sample_response(evidence.prompt(), SCHEMA, model="gemini-test")
        decision = json.loads(response["text"])
        ad_id = decision["assessments"][0]["ad_id"]
        report_ids = sorted(
            ref for ref in evidence.allowed_source_ids if ref.startswith("outcome-report_")
        )
        decision["assessments"][0]["source_ids"] = [ad_id, *report_ids[:7]]
        request_test = decision["test"][0]
        segment_id = request_test["opening_segment_id"]
        request_test["source_ids"] = list(dict.fromkeys([request_test["ad_id"], ad_id, segment_id]))
        _, _, rationale = evidence.render(decision)
        summary = rationale.split("[", 1)[1].split("]", 1)[0].split(", ")
        self.assertEqual(len(summary), 8)
        self.assertEqual(len(set(summary)), 8)
        expected = {ad_id, "ab-test_01", "case_01", segment_id}
        self.assertLessEqual(expected, set(summary))
        self.assertLessEqual(set(summary), evidence.allowed_source_ids)

    def test_paraphrase_does_not_route_rollout_or_test(self):
        archive = Archive()
        self.addCleanup(archive.close)
        request = requests(True)[0]
        reworded = dict(
            request,
            question=(
                "Recommend spending in Seattle and Boston using eligible fulfilled app orders. "
                "Explain the delayed secondary review. Suggest a video scene that could lead a later experiment."
            ),
        )
        with patch("campaign_planner.reasoning.decision.generate", side_effect=lambda m, p, s: sample_response(p, s, model=m)):
            original, _ = solve(archive.packet(request), {}, model_id="gemini-test")
            paraphrase, _ = solve(archive.packet(reworded), {}, model_id="gemini-test")
        self.assertEqual(original["allocations_json"], paraphrase["allocations_json"])
        self.assertEqual(original["decision_metrics_json"], paraphrase["decision_metrics_json"])
        self.assertEqual(original["comparisons_json"], paraphrase["comparisons_json"])
        proposed = next(c for c in paraphrase["comparisons_json"] if c["status"] == "proposed")
        self.assertIn("3–4s", proposed["varied"][0])
        self.assertEqual(proposed["opening_segment_id"], "video-segment_02")

    def test_default_video_experiment_resolves_different_segment_suggestions(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        evidence = Evidence(packet, lines, *allocate(packet["request"], lines))
        model = "gemini-test"
        response = sample_response(evidence.prompt(), SCHEMA, model=model)
        decision = json.loads(response["text"])
        item = decision["test"][0]
        target = (item["ad_id"], item["scope_id"])
        original = item["opening_segment_id"]
        alternative = next(sid for sid in evidence.test_targets[target] if sid != original)
        plans = []
        for sid in (original, alternative, "auto"):
            item["opening_segment_id"] = sid
            item["source_ids"] = [item["ad_id"]] + ([sid] if sid != "auto" else [])
            _, tests, _ = evidence.render(decision)
            plans.append(next(c for c in tests if c["status"] == "proposed"))
        for plan in plans:
            self.assertEqual(plan["opening_segment_id"], "video-segment_02")
            self.assertEqual(plan["target_scope_id"], target[1])
            self.assertEqual(plan["varied"], plans[0]["varied"])

    def test_pending_quality_comparison_does_not_enable_funnel_report(self):
        archive = Archive()
        self.addCleanup(archive.close)
        request = next(r for r in requests(True) if "tomorrow's pending variant" in r["question"])
        packet = archive.packet(request)
        lines = candidates(packet)
        evidence = Evidence(packet, lines, *allocate(packet["request"], lines))
        response = sample_response(evidence.prompt(), SCHEMA, model="gemini-test")
        decision = json.loads(response["text"])
        decision["intent"].update(compare_funnel=True, funnel_request="cost per fulfilled order")
        decision["test"] = []
        with patch("campaign_planner.reasoning.decision.generate", return_value=dict(response, text=json.dumps(decision))):
            _, trace = solve(packet, {}, model_id="gemini-test")
        self.assertFalse(trace["model"]["effective_intent"]["compare_funnel"])

    def test_assessment_overflow_repair_supplies_verified_short_answer(self):
        archive = Archive()
        self.addCleanup(archive.close)
        request = next(r for r in requests(True) if "confirmed gift claims" in r["question"])
        packet = archive.packet(request)
        lines = candidates(packet)
        evidence = Evidence(packet, lines, *allocate(packet["request"], lines))
        response = sample_response(evidence.prompt(), SCHEMA, model="gemini-test")
        decision = json.loads(response["text"])
        decision["assessments"] *= 7
        bad = dict(response, text=json.dumps(decision))
        with patch("campaign_planner.reasoning.decision.generate", side_effect=[bad, response]) as api:
            plan, trace = solve(packet, {}, model_id="gemini-test")
        self.assertIn("at most 6", trace["model"]["rejection"])
        repair = api.call_args.args[1]
        self.assertIn("Assessments example:", repair)
        self.assertIn('"disposition": "funded"', repair)
        self.assertEqual(review(packet, trace, plan)[0], "PASS")

    def test_generated_test_context_is_not_a_source(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        alloc, left = allocate(packet["request"], lines)
        evidence = Evidence(packet, lines, alloc, left)
        response = sample_response(evidence.prompt(), SCHEMA, model="gemini-test")
        decision = json.loads(response["text"])
        decision["test"][0]["source_ids"].append("reference_test_design")
        with self.assertRaisesRegex(ValueError, "test needs valid source IDs"):
            evidence.render(decision)

    def test_unknown_evidence_repairs_and_replays(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        alloc, left = allocate(packet["request"], lines)
        evidence = Evidence(packet, lines, alloc, left)
        model = "gemini-test"
        good = sample_response(evidence.prompt(), SCHEMA, model=model)
        invented = json.loads(good["text"])
        invented["assessments"][0]["source_ids"] = ["delivery_9999999"]
        bad = dict(good, text=json.dumps(invented))
        with patch("campaign_planner.reasoning.decision.generate", side_effect=[bad, good]) as api:
            plan, trace = solve(packet, {}, model_id=model)
        require(api.call_count == 2, "repair did not occur")
        self.assertIn("valid source IDs", trace["model"]["rejection"])
        self.assertEqual(review(packet, trace, plan)[0], "PASS")

    def test_unsupported_spend_and_candidate_status(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        alloc, left = allocate(packet["request"], lines)
        evidence = Evidence(packet, lines, alloc, left)
        good = sample_response(evidence.prompt(), SCHEMA, model="gemini-test")
        decision = json.loads(good["text"])
        for claim in (
            "Release $1000 to the trial.",
            "Allocate $110 to the Seattle video.",  # Even exact figures belong to Python.
            "The adverse rate is ten percent.",
            "The rate is 12 per hundred.",
            "The Boston scope has a sixty dollar cap.",
            "Expect fifteen fulfilled orders.",
            "The adverse count is 3/25.",
            "The campaign delivered ١٥ orders.",
        ):
            with self.subTest(claim=claim):
                decision["rationale"] = claim
                with self.assertRaisesRegex(ValueError, "unvalidated amount"):
                    evidence.render(decision)
        decision = json.loads(good["text"])
        decision["assessments"][0]["disposition"] = "invalid"
        with self.assertRaisesRegex(ValueError, "computed disposition"):
            evidence.render(decision)

    def test_numeric_repair_keeps_qualitative_reasoning_and_verified_amounts(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        alloc, left = allocate(packet["request"], lines)
        evidence = Evidence(packet, lines, alloc, left)
        model = "gemini-test"
        good = sample_response(evidence.prompt(), SCHEMA, model=model)
        decision = json.loads(good["text"])
        qualitative = (
            "The cheaper Boston arm misses the uninstall gate. Seattle text remains pending."
        )
        decision["rationale"] = qualitative
        good = dict(good, text=json.dumps(decision))
        decision["rationale"] += " Release $1000 despite the limit."
        bad = dict(good, text=json.dumps(decision))
        with patch("campaign_planner.reasoning.decision.generate", side_effect=[bad, good]) as api:
            plan, trace = solve(packet, {}, model_id=model)
        self.assertEqual(api.call_count, 2)
        repair = api.call_args.args[1]
        self.assertIn("Rewrite the flagged field as qualitative reasoning", repair)
        self.assertIn("ab-test_01", repair)
        self.assertNotIn("$110", repair)
        self.assertNotIn("3.3333", repair)
        self.assertNotIn("$1000", repair)
        self.assertIn(qualitative, plan["rationale"])
        self.assertIn("$110", plan["rationale"])
        self.assertIn("3.3333%", plan["rationale"])
        self.assertEqual(plan["allocations_json"], alloc)
        self.assertEqual(plan["unallocated_budget_usd"], left)
        self.assertEqual(review(packet, trace, plan)[0], "PASS")

    def test_resume_after_cached_repairs_fail(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        evidence = Evidence(packet, lines, *allocate(packet["request"], lines))
        model = "gemini-test"
        good = sample_response(evidence.prompt(), SCHEMA, model=model)
        decision = json.loads(good["text"])
        decision["rationale"] = "Spend $999 on the rollout."
        bad = dict(good, text=json.dumps(decision))
        cache = {}
        with patch("campaign_planner.reasoning.decision.generate", side_effect=[bad, bad, bad, good]) as api:
            expected_plan, expected_trace = solve(packet, cache, model_id=model)
            self.assertEqual(api.call_count, 4)
        last_call = expected_trace["steps"][-1]
        self.assertIn("Keep identifiers in the structured ID fields", last_call["prompt"])
        del cache[last_call["key"]]
        with patch("campaign_planner.reasoning.decision.generate", return_value=good) as api:
            plan, trace = solve(packet, cache, model_id=model)
            api.assert_called_once_with(model, last_call["prompt"], SCHEMA)
        self.assertEqual((plan, trace), (expected_plan, expected_trace))

    def test_replay_keeps_earlier_model_calls_when_another_model_supplies_the_plan(self):
        archive = Archive()
        self.addCleanup(archive.close)
        packet = archive.packet(requests(True)[0])
        lines = candidates(packet)
        prompt = Evidence(packet, lines, *allocate(packet["request"], lines)).prompt()
        first, second = "gemini-first", "gemini-second"
        bad = dict(sample_response(prompt, SCHEMA, model=first), text="{}")
        good = sample_response(prompt, SCHEMA, model=second)
        cache = {key_for(first, prompt, SCHEMA): bad, key_for(second, prompt, SCHEMA): good}
        with patch("campaign_planner.reasoning.decision.generate", side_effect=AssertionError("Offline replay made a call")):
            plan, trace = replay_case(packet, cache, (first, second))
        self.assertEqual([g[0]["response"]["model"] for g in call_groups(trace)], [first, second])
        self.assertEqual(review(packet, trace, plan)[0], "PASS")


if __name__ == "__main__":
    unittest.main()
