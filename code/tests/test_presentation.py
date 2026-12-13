"""Rendering checks for decision evidence and peer offer boundaries."""

import unittest

from campaign_planner.output.presentation import compact_creative, compact_designs, has_peer_terms


class PresentationChecks(unittest.TestCase):
    def test_analyzed_design_keeps_change_without_arm_narration(self):
        treatment = (
            "This is the campaign treatment in East. The caption opens with “Shop now”. "
            "The attachment changed from video to text only."
        )
        controls = (
            "Both arms shared copy, audience, and total arm spend. "
            "The treatment ran on Facebook feed in East."
        )
        packet = {"ab_tests": [{"comparison_id": "ab-test_01", "changed_element": treatment}]}
        comparison = {
            "status": "analyzed",
            "comparison_id": "ab-test_01",
            "varied": [treatment],
            "held_fixed": [controls, controls],
        }
        result = compact_designs(packet, [comparison])[0]
        self.assertEqual(result["varied"], ["The attachment changed from video to text only"])
        self.assertEqual(result["held_fixed"], ["copy", "audience", "total arm spend"])

    def test_segment_rate_moves_to_support_instead_of_treatment(self):
        packet = {"ab_tests": [], "ads": []}
        comparison = {
            "status": "proposed",
            "comparison_id": None,
            "varied": ["Open with the 3–4s shot (5.2 CTA clicks per 100 starts)"],
            "held_fixed": ["offer", "offer", "CTA"],
        }
        result = compact_designs(packet, [comparison])[0]
        self.assertEqual(result["varied"], ["Open with the 3–4s shot"])
        self.assertEqual(result["held_fixed"], ["offer", "CTA"])
        self.assertIn("5.2 CTA clicks per 100 starts", result["evidence_note"])

    def test_peer_terms_and_quotes_are_not_transferred(self):
        peer = {
            "ad_id": "ad_09",
            "ad_source": "peer",
            "ad_copy": "Try our free delivery and cash on delivery.",
            "cta": "",
        }
        client = {"ad_copy": "Ask about your free gift.", "cta": "Shop"}
        packet = {"ads": [peer]}
        self.assertTrue(has_peer_terms("Lead with complimentary shipping.", packet, client))
        self.assertFalse(
            has_peer_terms("Show the checkout screen for the free gift.", packet, client)
        )
        self.assertFalse(
            has_peer_terms(
                "Lead with free delivery.",
                packet,
                dict(client, ad_copy="Free delivery on this order."),
            )
        )
        creative = {
            "ad_variant_id": None,
            "element": "CTA",
            "reference": peer["ad_copy"],
            "proposed_change": "Use a direct prompt inspired by ad_09 (“" + peer["ad_copy"] + "”).",
        }
        result = compact_creative(packet, [creative, creative])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["reference"], "Peer creative ad_09")
        self.assertNotIn("free delivery", str(result))


if __name__ == "__main__":
    unittest.main()
