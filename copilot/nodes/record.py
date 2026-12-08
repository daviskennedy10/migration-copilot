"""Record node (FR15, FR16).

Built: the end-of-run report and its run_end trace line. Not built yet (FR15):
ledger, lessons and conventions in the metadata database.
"""

from copilot.deps import Deps
from copilot.state import CopilotState, FailureFeedback

_STATUS_TEXT = {
    "blocked_by_policy": "Blocked by policy: every attempt contained SQL the policy engine does not allow.",
    "retries_exhausted": "Failed: the retry budget ran out before the sandbox accepted a migration.",
    "applied": "Applied to production: committed, and every postcondition was true on production.",
    "apply_failed": "Approved, but not applied: the apply step refused or rolled back.",
    "rejected": "Rejected by the approver.",
}


def _line(f: FailureFeedback) -> str:
    if f.source == "policy":
        return f"attempt {f.attempt}: policy {f.category} in {f.script}: {f.reason} | {f.failing_statement or ''}"
    code = f" [{f.sqlstate}]" if f.sqlstate else ""
    extra = "; ".join(f.failed_postconditions)
    return f"attempt {f.attempt}: sandbox {f.step}{code}: {f.message}" + (f" | {extra}" if extra else "")


def build_report(state: CopilotState) -> str:
    status = state.get("run_status", "running")
    lines = [_STATUS_TEXT.get(status, f"Run ended with status {status}.")]
    if status != "applied":
        lines.append("Nothing was applied.")
    result = state.get("apply_result")
    if result is not None:
        lines.append(f"Apply: {result.outcome}: {result.reason}"
                     + (f" [SQLSTATE {result.sqlstate}]" if result.sqlstate else ""))
    lines += [f"Attempts: {state.get('retry_count', 0)}", "Failures:"]
    lines += [f"  {_line(f)}" for f in state.get("failures", [])] or ["  none"]
    return "\n".join(lines)


def record(state: CopilotState, deps: Deps) -> dict:
    """FR16 run_end line + report. FR15 memory writes are not built yet."""
    report = build_report(state)
    deps.tracer.emit("run_end", run_id=state.get("run_id"), run_status=state.get("run_status"),
                     attempts=state.get("retry_count", 0), tokens=state.get("tokens_used", 0),
                     failures=len(state.get("failures", [])))
    return {"report": report}
