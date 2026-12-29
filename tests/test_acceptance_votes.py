"""Offline regression for the synthetic approval exercise. No platform writes."""
import unittest

from tests.acceptance_votes import approval_ids

EARLIER = "a" * 40
CURRENT = "b" * 40


class ApprovalExerciseTests(unittest.TestCase):
    def test_current_approval_counts(self):
        decisions = {"peer": ("APPROVED", CURRENT, 12)}
        self.assertEqual(approval_ids(CURRENT, decisions), {"peer": 12})

    def test_non_approvals_do_not_count(self):
        decisions = {"peer": ("DISMISSED", CURRENT, 13), "other": ("CHANGES_REQUESTED", CURRENT, 14)}
        self.assertEqual(approval_ids(CURRENT, decisions), {})

    def test_new_commit_requires_another_review(self):
        decisions = {"peer": ("APPROVED", EARLIER, 11)}
        self.assertEqual(approval_ids(EARLIER, decisions), {"peer": 11})
        self.assertEqual(approval_ids(CURRENT, decisions), {})
