"""Regression checks for the wording-robustness verdict."""

import unittest
from unittest.mock import Mock

from campaign_planner.commands.robustness import action_without_citations, score_pair


class RobustnessVerdicts(unittest.TestCase):
    def test_valid_citation_changes_do_not_trigger_adjudication(self):
        judge = Mock()
        first = {"cited_ids": ["delivery_01"]}
        second = {"cited_ids": ["outcome-report_01"]}
        self.assertEqual(score_pair([], [], [first, second], judge)[0], "PASS")
        judge.assert_not_called()
        allowed = {"delivery_01", "outcome-report_01"}
        self.assertEqual(
            action_without_citations("Keep the opening [delivery_01, outcome-report_01]", allowed),
            "Keep the opening",
        )
        self.assertEqual(
            action_without_citations("Keep the opening [production note]", allowed),
            "Keep the opening [production note]",
        )

    def test_equivalent_action_and_explanation_pass(self):
        first = {
            "intent_text": "Keep the rollout within the cap.",
            "creative_actions": ["Keep the opening shot."],
            "test_treatments": ["Move the app screen to the start."],
        }
        second = {
            "intent_text": "Honor the rollout limit.",
            "creative_actions": ["Retain the first shot."],
            "test_treatments": ["Open with the app screen."],
        }
        judge = Mock(
            return_value={"actions": "equivalent", "reasoning": "equivalent", "reason": ""}
        )
        self.assertEqual(score_pair([], [], [first, second], judge)[0], "PASS")
        judge.assert_called_once()

    def test_meaningful_reasoning_difference_requires_review(self):
        first = {"comparison_texts": ["The CTA change is confounded."]}
        second = {"comparison_texts": ["The test isolates the CTA."]}
        judge = Mock(
            return_value={
                "actions": "equivalent",
                "reasoning": "different",
                "reason": "The conclusions about causality disagree.",
            }
        )
        self.assertEqual(score_pair([], [], [first, second], judge)[0], "REVIEW")

    def test_material_changes_and_invalid_decisions_fail(self):
        judge = Mock(
            return_value={
                "actions": "different",
                "reasoning": "equivalent",
                "reason": "The edit replaces the original CTA.",
            }
        )
        first = {"creative_actions": ["Preserve the CTA."]}
        second = {"creative_actions": ["Replace the CTA."]}
        self.assertEqual(score_pair([], [], [first, second], judge)[0], "FAIL")
        judge.reset_mock()
        self.assertEqual(score_pair(["remaining"], [], [first, second], judge)[0], "FAIL")
        self.assertEqual(score_pair([], ["invalid plan"], [], judge)[0], "FAIL")
        self.assertEqual(
            score_pair([], [], [{"test_targets": ["ad_01"]}, {"test_targets": ["ad_02"]}], judge)[
                0
            ],
            "FAIL",
        )
        judge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
