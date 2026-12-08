"""Policy node (FR6).

Classify the up and down SQL with the pglast policy engine. A blocking finding
becomes FailureFeedback (reason, offending statement, which script) and the run
goes back to PLAN, which rewrites steps and assumptions, sharing the retry
budget with sandbox failures (FR8). When the budget is spent the run ends
with a report and nothing is applied.

Blocking findings:
- forbidden in up or down (allow_destructive never changes this);
- destructive in up, unless the human ticked allow_destructive at submission:
  then the run continues marked elevated, and approval needs a typed phrase;
Postconditions are checked here too, because apply (FR14) reruns them on
production inside the write transaction: each must be exactly one SELECT, no
SELECT INTO, no row locks, no data-modifying WITH, only ALLOWED_FUNCTIONS and
no shadowed name. A violation also goes back to PLAN.

Destructive statements in DOWN are allowed: the rollback of an additive change
is a DROP (ADD COLUMN -> DROP COLUMN). The sandbox's schema comparison checks
that down restores exactly the pre-migration schema, so a down that drops
something else fails there.
"""

from pglast import ast, parse_sql, split
from pglast.parser import ParseError

from copilot.deps import Deps
from copilot.policy.engine import PolicyVerdict, check
# Reuses the engine's tree walk (function allowlist, shadow check, nested
# statements) without changing the engine; policy work is closed.
from copilot.policy.engine import _inspect_subtree
from copilot.state import CopilotState, FailureFeedback, SchemaSnapshot

_STATEMENT_CHARS = 500


def shadowed_functions(snapshot: SchemaSnapshot) -> frozenset[str]:
    """Allowlisted names the target also defines outside pg_catalog (overload hijack)."""
    return frozenset(f.name for f in snapshot.blind_spots.functions if f.shadows_allowlisted)


def blocking_findings(up: PolicyVerdict | None, down: PolicyVerdict | None,
                      allow_destructive: bool = False) -> list[tuple[str, int, str, str]]:
    """(script, statement_index, category, reason) for every finding that blocks the SQL."""
    up_blocking = {"forbidden"} if allow_destructive else {"forbidden", "destructive"}
    out = []
    for script, verdict, blocking in (("up", up, up_blocking), ("down", down, {"forbidden"})):
        if verdict is None:
            out.append((script, -1, "forbidden", "no policy verdict (fail closed)"))
            continue
        out += [(script, i, risk, reason) for i, risk, reason in verdict.findings if risk in blocking]
    return out


def postcondition_findings(sql: str, shadowed: frozenset[str]) -> list[str]:
    """Reasons a postcondition may not run on production; [] if it is a plain read."""
    try:
        stmts = parse_sql(sql)
    except ParseError as exc:
        return [f"postcondition does not parse: {exc}"]
    if len(stmts) != 1:
        return ["a postcondition must be exactly one statement"]
    stmt = stmts[0].stmt
    if not isinstance(stmt, ast.SelectStmt):
        return [f"a postcondition must be a SELECT, not {type(stmt).__name__}"]
    if stmt.intoClause is not None:
        return ["SELECT INTO creates a table; a postcondition must only read"]
    if stmt.lockingClause:
        return ["FOR UPDATE/SHARE would lock rows on production; a postcondition must only read"]
    return [reason for _, reason in _inspect_subtree(stmt, shadowed)]


def postcondition_violations(state: CopilotState) -> list[tuple[str, str]]:
    """(postcondition sql, reason) for every violation; a missing or empty plan counts as one."""
    plan = state.get("plan")
    if plan is None or not plan.postconditions:
        return [("", "the plan has no postconditions; write at least one per changed object")]
    shadowed = shadowed_functions(state["schema_snapshot"])
    return [(pc.sql, f"postcondition {pc.name!r}: {reason}")
            for pc in plan.postconditions for reason in postcondition_findings(pc.sql, shadowed)]


def _statement(sql: str, index: int) -> str:
    try:
        statements = split(sql) if index >= 0 else []
    except ParseError:
        statements = []
    text = statements[index] if 0 <= index < len(statements) else sql
    return text.strip()[:_STATEMENT_CHARS]


def policy(state: CopilotState, deps: Deps) -> dict:
    """FR6: check up and down SQL against the target's shadowed functions."""
    shadowed = shadowed_functions(state["schema_snapshot"])
    up_sql, down_sql = state.get("up_sql", ""), state.get("down_sql", "")
    allow_destructive = bool(state.get("allow_destructive", False))
    up = check(up_sql, allow_destructive=allow_destructive, shadowed_functions=shadowed)
    down = check(down_sql, shadowed_functions=shadowed)
    blocks = blocking_findings(up, down, allow_destructive)
    pc_blocks = postcondition_violations(state)
    passed = not blocks and not pc_blocks
    out: dict = {"policy_verdict": up, "down_policy_verdict": down, "policy_passed": passed,
                 "elevated": passed and up.risk == "destructive"}
    if passed:
        return out

    attempt = state.get("retry_count", 0) + 1
    feedback = []
    for script, index, category, reason in blocks:
        statement = _statement(up_sql if script == "up" else down_sql, index)
        feedback.append(FailureFeedback(attempt=attempt, round=state.get("human_rounds", 0) + 1,
                                      overall=state.get("overall_attempt") or attempt, source="policy", step="policy", script=script,
                                        category=category, reason=reason, failing_statement=statement,
                                        message=f"policy: {category}: {reason}"))
        deps.tracer.emit("policy_block", run_id=state.get("run_id"), attempt=attempt, script=script,
                         statement_index=index, category=category, reason=reason)
    for pc_sql, reason in pc_blocks:
        feedback.append(FailureFeedback(attempt=attempt, round=state.get("human_rounds", 0) + 1,
                                      overall=state.get("overall_attempt") or attempt, source="policy", step="postconditions",
                                        category="forbidden", reason=reason,
                                        failing_statement=pc_sql[:_STATEMENT_CHARS] or None,
                                        message=f"policy: postcondition: {reason}"))
        deps.tracer.emit("policy_block", run_id=state.get("run_id"), attempt=attempt, script="postconditions",
                         statement_index=-1, category="forbidden", reason=reason)
    out["failures"] = [*state.get("failures", []), *feedback]
    out["retry_count"] = attempt
    if attempt > deps.settings.max_retries:
        out["run_status"] = "blocked_by_policy"
    return out
