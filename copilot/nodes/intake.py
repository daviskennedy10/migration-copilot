"""Intake node (FR1, FR2).

Validate the request and start the run's counters. Built so far: FR1 empty
and length checks. Not built yet: FR2 ambiguity detection and the per-hour
rate limit (guardrail 6).
"""

import uuid

from copilot.deps import Deps
from copilot.state import CopilotState


def intake(state: CopilotState, deps: Deps) -> dict:
    """FR1: non-empty, at most max_request_chars. A bad request ends with a question."""
    request = (state.get("request") or "").strip()
    out: dict = {"run_id": state.get("run_id") or uuid.uuid4().hex, "retry_count": 0, "overall_attempt": 0, "tokens_used": 0,
                 "failures": [], "run_status": "running", "human_rounds": 0, "elevated": False,
                 # A human input from the submission form or CLI; the LLM never sets it.
                 "allow_destructive": state.get("allow_destructive") is True}
    if not request:
        return {**out, "clarifying_question": "What change should be made to the database?",
                "run_status": "needs_clarification"}
    if len(request) > deps.settings.max_request_chars:
        return {**out, "run_status": "needs_clarification",
                "clarifying_question": f"Please shorten the request to {deps.settings.max_request_chars} "
                                       "characters or fewer."}
    return {**out, "request": request}
