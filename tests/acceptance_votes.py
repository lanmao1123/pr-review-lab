"""Synthetic acceptance exercise. This helper is never used by the review gate."""
from collections.abc import Mapping


def approval_ids(head: str, latest: Mapping[str, tuple[str, str, int]]) -> dict[str, int]:
    """Return approval IDs for the current head only.

    Input is the latest decision per eligible independent reviewer. The caller
    has validated reviewer eligibility, full commit IDs and unique review IDs.
    Each tuple contains the decision, reviewed commit and review ID.
    """
    return {
        reviewer: review_id
        for reviewer, (decision, reviewed_commit, review_id) in latest.items()
        if decision == "APPROVED"
    }
