"""Policy node (FR6).

Classify the up and down SQL with the pglast policy engine. Forbidden in
either ends the run. Destructive does not: it continues to the sandbox and is
gated at approval, where allow_destructive comes from the human's checkbox.
"""

from copilot.policy.engine import check
from copilot.state import CopilotState, SchemaSnapshot


def shadowed_functions(snapshot: SchemaSnapshot) -> frozenset[str]:
    """Allowlisted names the target also defines outside pg_catalog (overload hijack)."""
    return frozenset(f.name for f in snapshot.blind_spots.functions if f.shadows_allowlisted)


def policy(state: CopilotState) -> dict:
    """FR6: check up and down SQL against the target's shadowed functions."""
    shadowed = shadowed_functions(state["schema_snapshot"])
    up = check(state.get("up_sql", ""), shadowed_functions=shadowed)
    down = check(state.get("down_sql", ""), shadowed_functions=shadowed)
    out: dict = {"policy_verdict": up, "down_policy_verdict": down}
    if "forbidden" in (up.risk, down.risk):
        out["run_status"] = "blocked_by_policy"
    return out
