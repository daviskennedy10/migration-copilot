"""Record node (FR15, FR16).

Writes the end-of-run report, one ledger row (every run that reaches Record),
and lessons:
- "retry" lessons when the run needed retries and was then applied, built by
  code from structured failure fields (SQLSTATE, statement kind, tables);
- "approver" lessons, one per reject-with-feedback, in the approver's words.
See copilot/memory/store.py for why the two are trusted differently.
"""

from pglast import split
from pglast.parser import ParseError

from copilot.deps import Deps
from copilot.memory.store import LedgerEntry, Lesson, retry_lesson_text, statement_kind
from copilot.prompts import focus_tables
from copilot.state import CopilotState, FailureFeedback

_STATUS_TEXT = {
    "blocked_by_policy": "Blocked by policy: every attempt contained SQL the policy engine does not allow.",
    "retries_exhausted": "Failed: the retry budget ran out before the sandbox accepted a migration.",
    "applied": "Applied to production: committed, and every postcondition was true on production.",
    "apply_failed": "Approved, but not applied: the apply step refused or rolled back.",
    "rejected": "Rejected by the approver.",
    "token_budget_exceeded": "Stopped: the run used more LLM tokens than its budget allows.",
}


def _line(f: FailureFeedback) -> str:
    if f.source == "policy":
        return f"{f.label}: policy {f.category} in {f.script}: {f.reason} | {f.failing_statement or ''}"
    code = f" [{f.sqlstate}]" if f.sqlstate else ""
    extra = "; ".join(f.failed_postconditions)
    return f"{f.label}: sandbox {f.step}{code}: {f.message}" + (f" | {extra}" if extra else "")


def build_report(state: CopilotState) -> str:
    status = state.get("run_status", "running")
    lines = [_STATUS_TEXT.get(status, f"Run ended with status {status}.")]
    if status != "applied":
        lines.append("Nothing was applied.")
    result = state.get("apply_result")
    if result is not None:
        lines.append(f"Apply: {result.outcome}: {result.reason}"
                     + (f" [SQLSTATE {result.sqlstate}]" if result.sqlstate else ""))
    rounds = state.get("human_rounds", 0) + 1
    lines += [f"Attempts: {state.get('overall_attempt', 0)} overall in {rounds} round{'s' if rounds > 1 else ''}",
              "Failures:"]
    lines += [f"  {_line(f)}" for f in state.get("failures", [])] or ["  none"]
    return "\n".join(lines)


def lesson_tables(state: CopilotState) -> list[str]:
    """Tables the final SQL touched (parse tree), plus tables the request names."""
    tables: set[str] = set()
    for key in ("policy_verdict", "down_policy_verdict"):
        if (verdict := state.get(key)) is not None:
            tables |= set(verdict.touched_tables)
    if "schema_snapshot" in state:
        tables |= set(focus_tables(state))
    return sorted(tables)


def _kinds(sql: str) -> list[str]:
    try:
        return [statement_kind(stmt) for stmt in split(sql)]
    except ParseError:
        return []


def _evidence(state: CopilotState) -> dict:
    ev, result, verdict = state.get("sandbox_evidence"), state.get("apply_result"), state.get("policy_verdict")
    return {
        "attempts": state.get("overall_attempt", 0),
        "failures": len(state.get("failures", [])),
        "human_rounds": state.get("human_rounds", 0),
        "risk": verdict.risk if verdict else None,
        "elevated": bool(state.get("elevated")),
        "sandbox_success": ev.success if ev else None,
        "postconditions_passed": sum(p.passed for p in ev.postconditions) if ev else 0,
        "postconditions_total": len(ev.postconditions) if ev else 0,
        "full_table_writes": ev.full_table_writes if ev else [],
        "reversible": bool(ev and ev.schema_matches_after_down),
        "apply_outcome": result.outcome if result else None,
        "apply_reason": result.reason if result else None,
        "tokens": state.get("tokens_used", 0),
    }


def _lessons(state: CopilotState) -> list[Lesson]:
    run_id, tables = state.get("run_id", ""), lesson_tables(state)
    out: list[Lesson] = []
    if state.get("run_status") == "applied":
        fixed = _kinds(state.get("up_sql", ""))
        seen = set()
        for f in state.get("failures", []):
            if f.source == "sandbox":
                key = (f.sqlstate, statement_kind(f.failing_statement) if f.failing_statement else f.step)
                text = retry_lesson_text(sqlstate=f.sqlstate, failing_statement=f.failing_statement,
                                         tables=tables, fixed_kinds=fixed)
            else:
                kind = statement_kind(f.failing_statement) if f.failing_statement and f.script else "a postcondition"
                key = ("policy", kind, f.category)
                text = (f"On {', '.join(tables)}: the policy rejected {kind} ({f.category}). The run succeeded "
                        f"after a retry; the approved fix ran {', then '.join(fixed) or 'a revised plan'}.")
            if key not in seen:
                seen.add(key)
                out.append(Lesson(run_id=run_id, tables=tables, sqlstate=f.sqlstate, source="retry", text=text))
    out += [Lesson(run_id=run_id, tables=tables, source="approver", text=words)
            for words in state.get("human_feedback", [])]
    return out


def record(state: CopilotState, deps: Deps) -> dict:
    """FR15 ledger row and lessons; FR16 run_end line; the plain-text report."""
    report = build_report(state)
    approval, result = state.get("approval"), state.get("apply_result")
    entry = LedgerEntry(run_id=state.get("run_id", ""), request=state.get("request", ""),
                        sql_hash=state.get("sql_hash"), approver=approval.approver if approval else None,
                        outcome=result.outcome if result else state.get("run_status", "unknown"),
                        evidence=_evidence(state))
    deps.memory.record_ledger(entry)
    lessons = _lessons(state)
    for lesson in lessons:
        deps.memory.add_lesson(lesson)
    deps.tracer.emit("memory_write", run_id=state.get("run_id"), ledger_outcome=entry.outcome,
                     lessons=[(x.source, x.sqlstate) for x in lessons])
    deps.tracer.emit("run_end", run_id=state.get("run_id"), run_status=state.get("run_status"),
                     attempts=state.get("overall_attempt", 0), rounds=state.get("human_rounds", 0) + 1,
                     tokens=state.get("tokens_used", 0),
                     failures=len(state.get("failures", [])))
    return {"report": report}
