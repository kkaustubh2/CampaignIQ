"""Exercise literal contract parsing outside the robustness rewriter grammar."""

import unittest

from campaign_planner.planning.allocation import shared
from campaign_planner.planning.comparisons import feasibility
from campaign_planner.planning.request_terms import terms, test_economics


def request(question):
    return {"as_of": "2026-10-14", "budget_usd": "1000", "question": question}


class ContractChecks(unittest.TestCase):
    def test_dated_caps_switch_at_cutoff(self):
        r = request(
            "The joint spending limit effective October 11, 2026 is USD 850. "
            "USD 720 is the shared ceiling effective 14 October 2026. "
            "The aggregate cap effective 2026-10-15 will be $1,200."
        )
        self.assertEqual(
            terms(r).shared_caps, (("2026-10-11", 850), ("2026-10-14", 720), ("2026-10-15", 1200))
        )
        self.assertEqual(shared(r), 720)

    def test_audit_does_not_mix_independent_clauses(self):
        r = request("The West audit logged 4 routing errors. In the East 92 were adjudicated.")
        self.assertIsNone(terms(r).partial_audit)
        r["question"] = "For this cohort 92 were adjudicated, with 4 observed misroutes."
        self.assertEqual(terms(r).partial_audit, (4, 92))

    def test_test_deadline_is_separate_from_cap_dates(self):
        r = request(
            "A shared cap effective on 2026-10-10 is $400. Allow USD 32.50 per test group "
            "and a setup charge of USD 7.25. The readout is due 20 October 2026."
        )
        self.assertEqual(test_economics(r, ""), (32.5, 7.25, "2026-10-20"))
        self.assertEqual(
            test_economics(request("The shared cap on 2026-10-10 is $400."), ""), (None, 0, None)
        )

    def test_missing_test_deadline_cannot_authorize_slot(self):
        notes = (
            "Start October 14 and allow two days after delivery for reports. "
            "Standard costs $30 total, needs 24 users per arm, has 30 available per arm, "
            "and delivers 12 per arm per day."
        )
        result = feasibility(
            {"request": request("Use the signed slots.")}, [{"limit": {"reason": notes}}], 40
        )
        self.assertIsNone(result["selected_slot"])
        self.assertIsNone(result["fits_deadline"])
        self.assertEqual(result["result_date"], "2026-10-18")

    def test_incomplete_bundle_is_rejected(self):
        r = request(
            "Spend $50 on ad_201 in Central Region for 5 qualifying orders from 10 installs "
            "with 1 uninstall. Reserve ad_201 in Central Region for 6 qualifying orders at USD 55."
        )
        with self.assertRaisesRegex(ValueError, "Bundle quote lacks"):
            terms(r)


if __name__ == "__main__":
    unittest.main()
