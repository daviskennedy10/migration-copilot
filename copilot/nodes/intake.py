"""Intake node (FR1, FR2).

Validate the request (length cap, rate limit) and return a clarifying question when ambiguous.
"""

from copilot.state import CopilotState


def intake(state: CopilotState) -> dict:
    """FR1, FR2: Validate the request (length cap, rate limit) and return a clarifying question when ambiguous."""
    raise NotImplementedError("FR1, FR2: intake node not implemented yet")
