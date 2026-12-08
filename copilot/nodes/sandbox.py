"""Sandbox node (FR7).

Load the target's dump (by hash, from the artifact store) into a disposable
container and run prove_migration with the plan's postconditions. The
evidence includes rows affected per DML statement and flags full-table writes.
"""

from pglast import parse_sql
from pglast.parser import ParseError

from copilot.deps import Deps
from copilot.sandbox.runner import Postcondition, PostconditionResult, SandboxEvidence
from copilot.state import CopilotState


def postcondition_error(pc: Postcondition) -> str | None:
    """A postcondition must be exactly one SELECT with no data-modifying CTE."""
    try:
        stmts = parse_sql(pc.sql)
    except ParseError as exc:
        return f"does not parse: {exc}"
    if len(stmts) != 1 or type(stmts[0].stmt).__name__ != "SelectStmt":
        return "must be exactly one SELECT statement"
    with_clause = stmts[0].stmt.withClause
    for cte in (with_clause.ctes if with_clause else ()) or ():
        if type(cte.ctequery).__name__ != "SelectStmt":
            return "data-modifying WITH is not allowed in a postcondition"
    return None


def sandbox(state: CopilotState, deps: Deps) -> dict:
    """FR7: prove the migration; a plan without valid postconditions fails without a container."""
    plan = state["plan"]
    if not plan.postconditions:
        return {"sandbox_evidence": SandboxEvidence(success=False, failed_step="plan",
                                                    assumptions_count=len(plan.assumptions))}
    invalid = [PostconditionResult(name=pc.name, sql=pc.sql, passed=False, error=err)
               for pc in plan.postconditions if (err := postcondition_error(pc))]
    if invalid:
        return {"sandbox_evidence": SandboxEvidence(success=False, failed_step="postconditions",
                                                    postconditions=invalid,
                                                    assumptions_count=len(plan.assumptions))}
    dump = state["schema_snapshot"].load_dump(deps.store)
    evidence = deps.prove(dump, state["up_sql"], state["down_sql"], plan.postconditions,
                          settings=deps.settings)
    evidence = evidence.model_copy(update={"assumptions_count": len(plan.assumptions)})
    return {"sandbox_evidence": evidence}
