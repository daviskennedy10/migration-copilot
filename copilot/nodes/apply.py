"""Apply node (FR12, FR13, FR14; guardrails 1, 4, 5).

The ONLY module allowed to call writer() (tests/test_roles.py enforces it).
In order, each step refusing on failure, nothing written before step 4:

1. Approval integrity (FR12): the decision is "approve" and its hash equals
   SHA256(up_sql + NUL + down_sql) of the SQL in state now, and the hash
   recorded at approval time. Else "aborted_hash".
2. Elevated runs: the recorded approval carries the exact phrase. Else
   "aborted_phrase".
3. Drift (FR13): re-read production's schema with the READ-ONLY role and
   compare its hash with the snapshot the sandbox tested. Different, or
   unreadable, is "aborted_drift".
4. One transaction with the write role (FR14): SET LOCAL search_path (the
   pinned value), lock_timeout and statement_timeout; run each up statement;
   rerun every postcondition in the same transaction; COMMIT only if all are
   true, else ROLLBACK ("rolled_back" with the reason).

The write URL never leaves this function: it is read from settings inside
writer(), and connection errors are reported without their message, which
could echo connection details.
"""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
from pglast import split

from copilot.approval import APPROVE_PHRASE, sql_hash
from copilot.db.roles import writer
from copilot.db.search_path import PIN_SEARCH_PATH_SQL
from copilot.deps import Deps
from copilot.sandbox.runner import PostconditionResult
from copilot.state import ApplyResult, CopilotState

_STATEMENT_CHARS = 500


def _done(state: CopilotState, deps: Deps, result: ApplyResult) -> dict:
    result = result.model_copy(update={"finished_at": datetime.now(UTC)})
    deps.tracer.emit("apply", run_id=state.get("run_id"), outcome=result.outcome, reason=result.reason[:300],
                     sqlstate=result.sqlstate, statements_run=result.statements_run)
    return {"apply_result": result, "run_status": "applied" if result.outcome == "applied" else "apply_failed"}


def apply(state: CopilotState, deps: Deps) -> dict:
    """FR12-FR14: hash check, phrase check, drift check, then one guarded transaction."""
    s = deps.settings
    timeouts = {"lock_timeout_ms": s.apply_lock_timeout_ms, "statement_timeout_ms": s.apply_statement_timeout_ms}
    up, down = state.get("up_sql", ""), state.get("down_sql", "")
    decision = state.get("approval")

    # 1. FR12: exactly the SQL that was approved.
    current = sql_hash(up, down)
    if decision is None or decision.action != "approve":
        return _done(state, deps, ApplyResult(outcome="aborted_hash", success=False, **timeouts,
                                              reason="no approve decision is recorded"))
    if decision.approved_hash != current or state.get("sql_hash") != current:
        return _done(state, deps, ApplyResult(outcome="aborted_hash", success=False, **timeouts,
                                              reason="the SQL does not match the approved hash"))

    # 2. Elevated (destructive) runs need the typed phrase on record.
    if state.get("elevated") and (decision.typed_phrase or "").strip() != APPROVE_PHRASE:
        return _done(state, deps, ApplyResult(outcome="aborted_phrase", success=False, **timeouts,
                                              reason="destructive run approved without the exact phrase"))

    # 3. FR13: production must still be the schema the sandbox tested.
    expected = state["schema_snapshot"].schema_hash
    try:
        found = deps.schema_hash_now(s)
    except Exception as exc:  # cannot verify -> do not apply
        return _done(state, deps, ApplyResult(outcome="aborted_drift", success=False, **timeouts,
                                              schema_hash_expected=expected,
                                              reason=f"drift: could not re-read the schema ({type(exc).__name__})"))
    if found != expected:
        return _done(state, deps, ApplyResult(outcome="aborted_drift", success=False, **timeouts,
                                              schema_hash_expected=expected, schema_hash_found=found,
                                              reason="drift: the production schema changed since the sandbox run"))

    # 4. FR14: one transaction, write role, timeouts, postconditions inside.
    base = {"success": False, "schema_hash_expected": expected, "schema_hash_found": found, **timeouts}
    statements = split(up)
    postconditions = state["plan"].postconditions
    try:
        with writer(s) as conn:
            return _done(state, deps, _run_transaction(conn, statements, postconditions, base))
    except psycopg.OperationalError as exc:  # could not connect: no message (may echo connection details)
        return _done(state, deps, ApplyResult(outcome="rolled_back", **base, sqlstate=exc.sqlstate,
                                              reason=f"write connection failed ({type(exc).__name__})"))


def _run_transaction(conn: psycopg.Connection, statements, postconditions, base: dict) -> ApplyResult:
    current_stmt: str | None = None
    ran = 0
    results: list[PostconditionResult] = []
    try:
        conn.execute(PIN_SEARCH_PATH_SQL)
        conn.execute(f"SET LOCAL lock_timeout = '{int(base['lock_timeout_ms'])}ms'")
        conn.execute(f"SET LOCAL statement_timeout = '{int(base['statement_timeout_ms'])}ms'")
        for stmt in statements:
            current_stmt = stmt
            conn.execute(stmt)
            ran += 1
        current_stmt = None
        for pc in postconditions:
            body = pc.sql.strip().rstrip(";")
            try:
                passed = conn.execute(f"SELECT COALESCE(({body})::boolean, false)").fetchone()[0] is True
                results.append(PostconditionResult(name=pc.name, sql=pc.sql, passed=passed))
            except psycopg.Error as exc:
                results.append(PostconditionResult(name=pc.name, sql=pc.sql, passed=False, sqlstate=exc.sqlstate,
                                                   error=exc.diag.message_primary or type(exc).__name__))
                break  # the transaction is aborted; nothing else can run in it
    except psycopg.Error as exc:
        conn.rollback()
        return ApplyResult(outcome="rolled_back", **base, statements_run=ran, sqlstate=exc.sqlstate,
                           failing_statement=(current_stmt or "")[:_STATEMENT_CHARS] or None,
                           reason=f"{exc.diag.message_primary or type(exc).__name__}; rolled back",
                           postconditions=results)
    failed = [r for r in results if not r.passed]
    if failed or len(results) != len(postconditions):
        conn.rollback()
        names = ", ".join(r.name for r in failed) or "not all postconditions ran"
        return ApplyResult(outcome="rolled_back", **base, statements_run=ran, postconditions=results,
                           sqlstate=failed[0].sqlstate if failed else None,
                           reason=f"postcondition failed on production: {names}; rolled back")
    conn.commit()
    return ApplyResult(outcome="applied", **{**base, "success": True}, statements_run=ran, postconditions=results,
                       reason="committed; every postcondition true on production")
