"""Verify node (FR8).

Turn sandbox evidence into structured FailureFeedback and count the attempt.
The graph routes a failure back to Plan while the shared budget lasts.
"""

from copilot.deps import Deps
from copilot.sandbox.runner import SandboxEvidence
from copilot.state import CopilotState, FailureFeedback

_SCRIPT = {"up": "up", "reup": "up", "postconditions": "up", "down": "down", "schema_compare": "down"}
_DIFF_CHARS = 2000


def feedback_from_evidence(ev: SandboxEvidence, attempt: int) -> FailureFeedback:
    """FR8: failing statement, SQLSTATE, message, failed postconditions, attempt number."""
    step = ev.failed_step or "unknown"
    fb = FailureFeedback(attempt=attempt, source="sandbox", step=step, script=_SCRIPT.get(step))
    result = {"load": ev.load_result, "up": ev.up_result, "down": ev.down_result,
              "reup": ev.reup_result}.get(step)
    if result is not None:
        fb.sqlstate, fb.message, fb.detail = result.sqlstate, result.message, result.detail
        fb.failing_statement = result.failing_statement
    if step == "plan":
        fb.message = "plan has no postconditions; write at least one per changed object"
    elif step == "postconditions":
        fb.failed_postconditions = [
            f"{p.name}: {p.sql}" + (f" (error {p.sqlstate or ''}: {p.error})" if p.error else " (returned false)")
            for p in ev.postconditions if not p.passed]
        fb.message = f"{len(fb.failed_postconditions)} postcondition(s) failed after the up migration"
        if ev.row_count_diff:
            fb.detail = f"row count changes: {ev.row_count_diff}"
    elif step == "schema_compare":
        fb.message = "down migration did not restore the original schema"
        fb.detail = ev.schema_diff[:_DIFF_CHARS]
    elif step == "load":
        fb.message = f"the target dump did not load into the sandbox: {fb.message}"
    return fb


def verify(state: CopilotState, deps: Deps) -> dict:
    """FR8: pass -> verify_passed; fail -> feedback, retry_count + 1, status when the budget is spent."""
    ev: SandboxEvidence = state["sandbox_evidence"]
    if ev.success:
        return {"verify_passed": True, "run_status": "awaiting_approval"}
    attempt = state.get("retry_count", 0) + 1
    out: dict = {
        "verify_passed": False,
        "failures": [*state.get("failures", []), feedback_from_evidence(ev, attempt).model_copy(update={
            "round": state.get("human_rounds", 0) + 1, "overall": state.get("overall_attempt") or attempt})],
        "retry_count": attempt,
    }
    if attempt > deps.settings.max_retries:
        out["run_status"] = "retries_exhausted"
    return out
