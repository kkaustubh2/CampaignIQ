"""Negative checks on freshly retrieved data and generated sample rows."""

import json
import unittest
from copy import deepcopy

from campaign_planner.agent import solve
from campaign_planner.evaluation.audit import check_audit_bounds, check_buy
from campaign_planner.evidence.archive import Archive, requests
from campaign_planner.evidence.placement import choose, proof
from campaign_planner.output.contract import HEADER, parse
from campaign_planner.output.validation import validate
from campaign_planner.planning.allocation import allocate, candidates
from campaign_planner.planning.benchmark import benchmark
from campaign_planner.planning.request_terms import delivery_references, terms
from campaign_planner.reasoning.decision import Evidence
from campaign_planner.reasoning.gemini import key_for
from campaign_planner.reasoning.prompt import SCHEMA

from tests.fixtures import sample_response


class Checks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Archive()
        cls.addClassCleanup(cls.archive.close)
        for request in requests(True):
            packet = cls.archive.packet(request)
            lines = candidates(packet)
            allocation = allocate(request, lines)
            if allocation[0]:
                model = "gemini-test"
                prompt = Evidence(packet, lines, *allocation).prompt()
                cache = {key_for(model, prompt, SCHEMA): sample_response(prompt, SCHEMA, model=model)}
                cls.packet, cls.lines = packet, lines
                cls.plan, _ = solve(packet, cache, model_id=model, offline=True)
                return
        raise AssertionError("No sample with a supported allocation")

    def test_mutations(self):
        for key in ("budget", "future", "allocation", "citation", "metric", "secondary"):
            with self.subTest(key=key):
                plan = deepcopy(self.plan)
                p = deepcopy(self.packet)
                if key == "budget":
                    plan["unallocated_budget_usd"] += 1
                elif key == "future":
                    p["deliveries"][0]["delivery_date"] = "9999-01-01"
                elif key == "allocation":
                    plan["allocations_json"][0]["scope"]["scope_id"] = "unknown"
                elif key == "citation":
                    plan["evidence_refs_json"].pop()
                elif key == "metric":
                    plan["decision_metrics_json"][0]["qualifying_outcomes"] = -1
                else:
                    plan["decision_metrics_json"][0]["secondary"]["value"] = -1
                with self.assertRaises((ValueError, StopIteration)):
                    validate(plan, p, self.lines)

    def test_complete_questions(self):
        archive = self.archive
        for request in requests(True):
            packet = archive.packet(request)
            with self.subTest(case=request["case_id"]):
                lines = candidates(packet)
                prompt = Evidence(packet, lines, *allocate(request, lines)).prompt()
                self.assertIn(request["question"], prompt)

    def test_independent_safety(self):
        for mutation in ("pending", "denominator", "ineligible", "cap", "peer", "missing", "cash"):
            with self.subTest(mutation=mutation):
                p = deepcopy(self.packet)
                plan = deepcopy(self.plan)
                b = plan["allocations_json"][0]
                aid = b["ad_variant_id"]
                sid = b["scope"]["scope_id"]
                scope = next(s for s in p["scopes"] if s["scope_id"] == sid)
                ad = next(a for a in p["ads"] if a["ad_id"] == aid)
                did = next(
                    d["delivery_id"]
                    for d in p["deliveries"]
                    if d["scope_id"] == sid and d["ad_id"] == aid
                )
                if mutation == "pending":
                    for t in p["outcome_reports"]:
                        if t["delivery_id"] == did:
                            t["count"] = None
                elif mutation == "denominator":
                    for t in p["secondary_reports"]:
                        if t["delivery_id"] == did:
                            t["denominator"] = 0
                elif mutation == "ineligible":
                    scope["eligible"] = 0
                elif mutation == "cap":
                    scope["max_spend_usd"] = b["allocation_usd"] - 1
                elif mutation == "peer":
                    ad["ad_source"] = "peer"
                elif mutation == "missing":
                    plan["evidence_refs_json"] = []
                else:
                    plan["unallocated_budget_usd"] += 1
                with self.assertRaises(ValueError):
                    check_buy(p, plan)

    def test_placement_constraints(self):
        ad = dict(media_path="example.mp4", cta="Learn More", ad_copy="English message")
        x = dict(ad=ad, limit={}, metric={"delivery_ids": ["d"]})
        packet = dict(
            ads=[ad, dict(cta="Book Now")],
            video_segment_metrics=[
                dict(delivery_id="d", segment_start_ms=3000, segment_end_ms=7001)
            ],
        )

        def check(rule):
            return proof(dict(x, spec=rule), packet, lambda *_: "observed")["failures"]

        for rule in (
            "caption-only",
            "gallery",
            "exactly one image",
            "Telugu body copy",
            "Uses Book Now",
            "maximum 4-second video",
        ):
            with self.subTest(rule=rule):
                self.assertTrue(check(rule))
        packet["video_segment_metrics"][0]["segment_end_ms"] = 7000
        self.assertFalse(check("maximum 4-second video"))
        self.assertFalse(check("English body copy"))

    def test_clearance_overrides_keyword_match(self):
        x = dict(fit=99, issues=[], proof={"failures": ["wrong language"]})
        y = dict(fit=1, issues=[], proof={"failures": []})
        choose([x, y])
        self.assertTrue(x["issues"])
        self.assertFalse(y["issues"])

    def test_conflicting_storefront_blocks_funding_even_with_a_matching_caption(self):
        request = next(r for r in requests() if r["case_id"] == "case_595")
        packet = self.archive.packet(request)
        lines = candidates(packet)
        self.assertEqual(allocate(request, lines), ([], 150.0))
        nashik = next(
            line for line in lines
            if line["scope"]["region"] == "Nashik" and line["scope"]["eligible"]
        )
        self.assertIn("Nashik", nashik["ad"]["ad_copy"])
        self.assertEqual(nashik["location"]["observed"], ["Sambhajinagar"])
        packet["deliveries"] = [d for d in packet["deliveries"] if d["ad_id"] == "ad_71"]
        self.assertEqual(allocate(request, candidates(packet)), ([], 150.0))

    def test_only_a_current_verified_crop_clears_conflicting_storefront_artwork(self):
        request = next(r for r in requests() if r["case_id"] == "case_595")
        packet = self.archive.packet(request)
        scope = next(s for s in packet["scopes"] if s["eligible"] and s["region"] == "Nashik")
        approved = dict(
            limit_id="signed-render",
            ad_id="ad_71",
            scope_id=scope["scope_id"],
            max_spend_usd=150,
            remaining_capacity=None,
            effective_on=request["as_of"],
            reported_on=request["as_of"],
            reason="The only cleared render is the top 76% of the image. No other crop is approved.",
        )
        for update in (
            {"reason": "Design suggested cropping to the top 76%."},
            {"reason": "A proposed signed placement crop would display the top 76%."},
            {"reason": "The only cleared render is the top 90% of the image."},
            {"reason": "Use the full image. No crop is approved."},
            {"reason": "Use a replacement once the new storefront image is signed off."},
            {"reported_on": "2026-05-22"},
            {"effective_on": "2026-05-22"},
        ):
            with self.subTest(update=update):
                packet["limits"] = [dict(approved, **update)]
                self.assertEqual(allocate(request, candidates(packet)), ([], 150.0))
        packet["limits"] = [approved]
        lines = candidates(packet)
        buys, left = allocate(request, lines)
        self.assertEqual(
            [(b["ad_variant_id"], b["allocation_usd"]) for b in buys], [("ad_71", 150)]
        )
        self.assertEqual(left, 0)

    def test_saved_matching_storefront_and_remediated_bookings_still_fund(self):
        expected = {"case_52": "ad_71", "case_452": "ad_72", "case_638": "ad_188", "case_639": None}
        for request in requests():
            case = request["case_id"]
            if case not in expected:
                continue
            with self.subTest(case=case):
                buys, _ = allocate(request, candidates(self.archive.packet(request)))
                self.assertEqual(
                    [b["ad_variant_id"] for b in buys], [expected[case]] if expected[case] else []
                )

    def test_reference_definitions(self):
        examples = [self.archive.packet(r) for r in requests() if delivery_references(r)]
        self.assertTrue(examples)
        for packet in examples:
            verdict = benchmark(packet)
            self.assertTrue("Reject" in verdict or "descriptive CTR" in verdict)
            if "descriptive CTR" in verdict:
                for scope in packet["scopes"]:
                    if scope["eligible"]:
                        scope["channel"] = "changed channel"
                self.assertIn("Reject", benchmark(packet))

    def test_partial_audit_mutations(self):
        count = 0
        for r in requests():
            if terms(r).partial_audit is None:
                continue
            packet = self.archive.packet(r)
            row = {"decision_metrics_json": [x["metric"] for x in candidates(packet)]}
            check_audit_bounds(packet, row)
            sec = next(
                m["secondary"]
                for m in row["decision_metrics_json"]
                if "worst_case_pct" in m["secondary"]
            )
            sec["worst_case_pct"] = sec["best_case_pct"]
            with self.assertRaises(ValueError):
                check_audit_bounds(packet, row)
            count += 1
        self.assertGreater(count, 0)

    def test_arm_order_invariance(self):
        from campaign_planner.planning.comparisons import analyzed

        verified = 0
        for r in requests(True):
            p = self.archive.packet(r)
            if not p["ab_tests"]:
                continue
            lines = candidates(p)

            def contrast(items):
                return [t["varied"] for t in analyzed(p, items)]

            self.assertEqual(contrast(lines), contrast(lines[::-1]))
            verified += 1
        self.assertGreater(verified, 0)

    def test_bad_json(self):
        row = {k: json.dumps(self.plan[k]) if k.endswith("_json") else self.plan[k] for k in HEADER}
        row["allocations_json"] = "{}"
        with self.assertRaises(ValueError):
            parse(row)


if __name__ == "__main__":
    unittest.main()
