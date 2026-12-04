"""Plan node (FR4, FR8, FR11).

LLM writes steps and postconditions before any SQL; consumes failure and rejection feedback.
"""

from copilot.state import CopilotState


def plan(state: CopilotState) -> dict:
    """FR4, FR8, FR11: LLM writes steps and postconditions before any SQL; consumes failure and rejection feedback."""
    raise NotImplementedError("FR4, FR8, FR11: plan node not implemented yet")
