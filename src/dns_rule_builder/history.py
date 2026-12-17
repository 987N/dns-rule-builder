"""Readable differences for already verified historical manifests."""

from .deployment_policy import compare_releases


def compare_history(left: dict, right: dict) -> dict:
    """Return full rule differences for display. Never use this for authorization."""
    return compare_releases(left, right, full_details=True)
