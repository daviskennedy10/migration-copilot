"""Plan node (FR4, FR8, FR11).

The LLM writes steps and postconditions before any SQL exists. On a retry the
prompt carries the structured failures of earlier attempts (FR8).
"""

from pydantic import ValidationError

from copilot.deps import Deps
from copilot.guards.limits import over_token_budget
from copilot.prompts import PLAN_SCHEMA, PLAN_SYSTEM, plan_prompt
from copilot.state import CopilotState, MigrationPlan


def plan(state: CopilotState, deps: Deps) -> dict:
    """FR4: steps + postconditions. Unparseable output becomes an empty plan, which the
    sandbox node rejects ("plan has no postconditions"), so it costs a retry, not a crash."""
    resp = deps.llm.generate(plan_prompt(state, deps.settings.prompt_sample_rows), system=PLAN_SYSTEM,
                             node="plan", json_schema=PLAN_SCHEMA,
                             temperature=deps.settings.llm_temperature)
    try:
        new_plan = MigrationPlan.model_validate_json(resp.text)
    except ValidationError:
        new_plan = MigrationPlan(steps=[], assumptions=[], postconditions=[])
    out = {"plan": new_plan, "tokens_used": state.get("tokens_used", 0) + resp.input_tokens + resp.output_tokens,
           "overall_attempt": state.get("overall_attempt", 0) + 1}  # each plan starts an attempt
    return {**out, **budget_check(state, out["tokens_used"], deps, "plan")}


def budget_check(state: CopilotState, tokens: int, deps: Deps, node: str) -> dict:
    """Guardrail 6: mark and trace a run that crossed its token budget (the router stops it)."""
    budget = deps.settings.max_tokens_per_run
    if not over_token_budget({"tokens_used": tokens}, budget):
        return {}
    deps.tracer.emit("token_budget_exceeded", run_id=state.get("run_id"), node=node, tokens=tokens, budget=budget)
    return {"run_status": "token_budget_exceeded"}
