"""Generate node (FR5).

The LLM writes the up and down migration SQL for the current plan. The rules
in the prompt are advice to the model; the policy node enforces them in code.
"""

import json

from copilot.deps import Deps
from copilot.nodes.plan import budget_check
from copilot.prompts import GENERATE_SYSTEM, SQL_SCHEMA, generate_prompt
from copilot.state import CopilotState


def generate(state: CopilotState, deps: Deps) -> dict:
    """FR5: up_sql and down_sql. Unparseable output becomes empty SQL, which the policy
    engine forbids (empty script), so it routes back here as feedback."""
    resp = deps.llm.generate(generate_prompt(state, deps.settings.prompt_sample_rows),
                             system=GENERATE_SYSTEM, node="generate", json_schema=SQL_SCHEMA,
                             temperature=deps.settings.llm_temperature)
    try:
        data = json.loads(resp.text)
        up, down = str(data.get("up_sql", "")), str(data.get("down_sql", ""))
    except (json.JSONDecodeError, AttributeError):
        up, down = "", ""
    tokens = state.get("tokens_used", 0) + resp.input_tokens + resp.output_tokens
    return {"up_sql": up, "down_sql": down, "tokens_used": tokens, **budget_check(state, tokens, deps, "generate")}
