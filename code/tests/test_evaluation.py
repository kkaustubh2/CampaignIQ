"""Adversarial checks of the evaluator using a raw archive fixture."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from campaign_planner.evaluation.review import review


def fixture():
    packet = {
        "request": {
            "case_id": "audit-example",
            "campaign_id": "audit-campaign",
            "question": "Buy eligible orders.",
            "as_of": "2026-06-05",
            "budget_usd": "100",
            "objective": "cost_per_outcome",
            "success_event": "confirmed_order",
            "secondary_metric": "return_rate",
            "secondary_operator": "<=",
            "secondary_limit_pct": "5",
        },
        "ads": [],
        "scopes": [],
        "deliveries": [],
        "limits": [],
        "outcome_reports": [],
        "secondary_reports": [],
        "video_segment_metrics": [],
        "ab_tests": [],
    }
    row = {
        "case_id": "audit-example",
        "rationale": "Book the best supported return first.",
        "allocations_json": [],
        "unallocated_budget_usd": 0,
        "decision_metrics_json": [],
        "evidence_refs_json": [],
        "creative_recommendations_json": [],
        "comparisons_json": [],
    }
    packet["scopes"].append(
        dict(
            scope_id="scope_a",
            case_id="audit-example",
            eligible=1,
            max_spend_usd=100,
            region="East",
        )
    )
    refs = {"scope_a"}
    for ad, n, allocation in [("ad_fast", 20, 60), ("ad_slow", 10, 40)]:
        packet["ads"].append(
            dict(
                ad_id=ad,
                campaign_id="audit-campaign",
                ad_source="campaign",
                ad_copy="Order now",
                cta="Shop",
                media_path="",
            )
        )
        did, outcome, secondary, limit = (f"{p}-{ad}" for p in ("d", "o", "s", "l"))
        refs.update((ad, did, outcome, secondary, limit))
        packet["deliveries"].append(
            dict(
                delivery_id=did,
                ad_id=ad,
                scope_id="scope_a",
                delivery_date="2026-06-01",
                spend_usd=100,
            )
        )
        packet["outcome_reports"].append(
            dict(
                report_id=outcome,
                delivery_id=did,
                event="confirmed_order",
                stage="outcome",
                count=n,
                reported_on="2026-06-02",
                settles_on=None,
                measurement_definition=None,
            )
        )
        packet["secondary_reports"].append(
            dict(
                report_id=secondary,
                delivery_id=did,
                metric="return_rate",
                numerator=1,
                denominator=20,
                window_days=7,
                reported_on="2026-06-03",
                settles_on=None,
            )
        )
        packet["limits"].append(
            dict(
                limit_id=limit,
                scope_id="scope_a",
                ad_id=ad,
                max_spend_usd=60,
                remaining_capacity=None,
                effective_on="2026-06-01",
                reported_on="2026-06-01",
                reason="",
            )
        )
        position = dict(ad_variant_id=ad, scope={"scope_id": "scope_a"})
        row["allocations_json"].append(dict(position, allocation_usd=allocation))
        row["decision_metrics_json"].append(
            dict(
                position,
                delivery_ids=[did],
                qualifying_outcomes=n,
                spend_usd=100,
                primary=dict(
                    name="cost_per_outcome", unit="USD", value=100 / n, status="confirmed"
                ),
                secondary=dict(
                    name="return_rate",
                    unit="percent",
                    value=5,
                    status="confirmed",
                    numerator=1,
                    denominator=20,
                    operator="<=",
                    limit=5,
                    meets_limit=True,
                ),
            )
        )
    row["evidence_refs_json"] = [{"source_id": key, "detail": "record"} for key in sorted(refs)]
    return packet, row


class IndependentEvaluationTests(unittest.TestCase):
    def assert_failed(self, packet, row, reason):
        verdict, finding = review(packet, None, row)
        self.assertEqual(verdict, "FAIL", finding)
        self.assertIn(reason, finding)

    def test_does_not_use_solver_or_trace_conclusions(self):
        packet, row = fixture()
        trace = dict(
            packet=deepcopy(packet),
            plan=deepcopy(row),
            candidates=[{"score": 0, "issues": ["bogus claim"]}],
        )
        with (
            patch("campaign_planner.planning.allocation.allocate", side_effect=AssertionError("Planner used by audit")),
            patch("campaign_planner.planning.allocation.candidates", side_effect=AssertionError("Planner used by audit")),
        ):
            self.assertEqual(review(packet, trace, row)[0], "PASS")

    def test_ineligible_or_future_evidence_fails(self):
        packet, row = fixture()
        packet["scopes"][0]["eligible"] = 0
        self.assert_failed(packet, row, "Unsupported spend")
        packet, row = fixture()
        packet["secondary_reports"][0]["reported_on"] = "2026-06-06"
        self.assert_failed(packet, row, "published after as_of")
        packet, row = fixture()
        packet["outcome_reports"][0]["settles_on"] = "2026-06-06"
        self.assert_failed(packet, row, "Qualifying outcome count")

    def test_budget_ad_scope_cap_and_closed_inventory(self):
        packet, row = fixture()
        row["unallocated_budget_usd"] = 1
        self.assert_failed(packet, row, "Budget does not reconcile")
        packet, row = fixture()
        packet["limits"][0]["max_spend_usd"] = 59
        self.assert_failed(packet, row, "exceeded placement capacity")
        packet, row = fixture()
        packet["scopes"][0]["max_spend_usd"] = 90
        self.assert_failed(packet, row, "Scope cap exceeded")
        packet, row = fixture()
        packet["limits"][0]["remaining_capacity"] = 0
        self.assert_failed(packet, row, "no spend capacity")

    def test_primary_and_secondary_forgery_and_cohort_omission_fail(self):
        packet, row = fixture()
        row["decision_metrics_json"][0]["primary"]["value"] = 4.5
        self.assert_failed(packet, row, "Primary value")
        packet, row = fixture()
        row["decision_metrics_json"][0]["secondary"]["value"] = 4
        self.assert_failed(packet, row, "Secondary value")
        packet, row = fixture()
        row["decision_metrics_json"][0]["secondary"]["meets_limit"] = False
        self.assert_failed(packet, row, "Secondary meets_limit")
        packet, row = fixture()
        row["decision_metrics_json"][0]["delivery_ids"] = []
        self.assert_failed(packet, row, "omits or substitutes")

    def test_valid_but_inferior_allocation_fails_and_ties_pass(self):
        packet, row = fixture()
        row["allocations_json"][0]["allocation_usd"] = 40
        row["allocations_json"][1]["allocation_usd"] = 60
        self.assert_failed(packet, row, "Inferior allocation")
        packet["outcome_reports"][1]["count"] = 20
        row["decision_metrics_json"][1]["qualifying_outcomes"] = 20
        row["decision_metrics_json"][1]["primary"]["value"] = 5
        self.assertEqual(review(packet, None, row)[0], "PASS")

    def test_nonverified_creative_clearance_requires_review(self):
        packet, row = fixture()
        packet["limits"][0]["reason"] = (
            "Signed trafficking handoff requires an approved opening scene."
        )
        self.assertEqual(review(packet, None, row)[0], "REVIEW")

    def test_storefront_footers_can_disprove_a_matching_caption(self):
        packet, row = fixture()
        packet["request"]["question"] = (
            "Placement approval requires the shipped creative to use Panchvati, Nashik "
            "parlour wording and storefront creative."
        )
        ad = packet["ads"][0]
        ad["ad_copy"] = "Visit our parlour in Panchvati, Nashik."
        ad["media_path"] = "media/amul/nashik-scooping-parlour-1931441694681199.jpg"
        self.assert_failed(packet, row, "storefront artwork shows Sambhajinagar")

        packet["limits"][0]["reason"] = "Only the authorized top crop of this picture may run."
        self.assert_failed(packet, row, "storefront artwork shows Sambhajinagar")

        packet["limits"][0]["reason"] = "The only cleared render is the top 76% of the image."
        self.assertEqual(review(packet, None, row)[0], "REVIEW")

        packet["request"]["question"] = (
            "Placement approval requires the shipped creative to use Parbhani participating "
            "parlour wording and storefront creative."
        )
        packet["limits"][0]["reason"] = ""
        ad["ad_copy"] = "Visit our parlour in Parbhani."
        ad["media_path"] = "media/amul/parbhani-parlour-1705825387657865.jpg"
        self.assertEqual(review(packet, None, row)[0], "REVIEW")

    def test_unrounded_rate_governs_spend(self):
        packet, row = fixture()
        packet["request"]["secondary_limit_pct"] = "33.3333"
        for report, metric in zip(packet["secondary_reports"], row["decision_metrics_json"]):
            report["denominator"] = 3
            metric["secondary"].update(
                denominator=3, value=33.3333, limit=33.3333, meets_limit=False
            )
        self.assert_failed(packet, row, "secondary limit not established")


if __name__ == "__main__":
    unittest.main()
