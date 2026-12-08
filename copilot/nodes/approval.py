"""Approval node (FR9, FR10, FR11, FR12).

Builds the approval payload, pauses the run with interrupt() (the paused state
is in the Postgres checkpointer, so it survives restarts), and validates the
human's decision in code. A decision that does not count (wrong hash, missing
phrase for an elevated run, missing feedback, malformed) is refused and the
node interrupts again with the reason; nothing moves on until a valid one
arrives.
"""

from langgraph.types import interrupt

from copilot.approval import MAX_HUMAN_ROUNDS, build_payload, validate_decision
from copilot.deps import Deps
from copilot.state import CopilotState


def approval(state: CopilotState, deps: Deps) -> dict:
    """FR9-FR12: interrupt for the decision; store approver, decision, time and approved hash."""
    payload = build_payload(state)
    error = None
    while True:
        raw = interrupt(payload.model_copy(update={"error": error}).model_dump(mode="json"))
        decision, error = validate_decision(raw, payload)
        if decision is not None:
            break

    deps.tracer.emit("approval_decision", run_id=state.get("run_id"), action=decision.action,
                     approver=decision.approver, sql_hash=payload.sql_hash, elevated=payload.elevated)
    out: dict = {"approval": decision, "sql_hash": payload.sql_hash}
    if decision.action == "approve":
        out["run_status"] = "approved"
    elif decision.action == "reject":
        out["run_status"] = "rejected"
    else:
        rounds = state.get("human_rounds", 0) + 1
        out["human_rounds"] = rounds
        out["human_feedback"] = [*state.get("human_feedback", []), decision.feedback.strip()]
        if rounds > MAX_HUMAN_ROUNDS:
            out["run_status"] = "rejected"
        else:
            # A fresh retry budget for the new plan; the history stays in `failures`.
            out.update(retry_count=0, run_status="running", verify_passed=False)
    return out
