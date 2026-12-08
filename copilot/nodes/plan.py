"""Plan node (FR4, FR8, FR11).

The LLM writes steps and postconditions before any SQL exists. On a retry the
prompt carries the structured failures of earlier attempts (FR8).
"""

from pydantic import ValidationError

from copilot.deps import Deps
from copilot.prompts import PLAN_SCHEMA, PLAN_SYSTEM, plan_prompt
from copilot.state import CopilotState, MigrationPlan


def plan(state: CopilotState, deps: Deps) -> dict:
    """FR4: steps + postconditions. Unparseable output becomes an empty plan, which the
    sandbox node rejects ("plan has no postconditions"), so it costs a retry, not a crash."""
    resp = deps.llm.generate(plan_prompt(state, deps.settings.prompt_sample_rows), system=PLAN_SYSTEM,
                             node="plan", json_schema=PLAN_SCHEMA)
    try:
        new_plan = MigrationPlan.model_validate_json(resp.text)
    except ValidationError:
        new_plan = MigrationPlan(steps=[], assumptions=[], postconditions=[])
    return {"plan": new_plan,
            "tokens_used": state.get("tokens_used", 0) + resp.input_tokens + resp.output_tokens}
