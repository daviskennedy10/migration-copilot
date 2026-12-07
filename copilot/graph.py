"""LangGraph state machine for Migration Copilot.

Every edge is declared here, in code. Routers are small pure functions of the
state and can only return one of the destinations listed in their path map,
so no node output, LLM text or error message can add an edge that skips
approval (PRD: Guardrails, last paragraph).

    START -> intake
    intake    -> END (clarifying question)            | introspect     FR2
    introspect -> plan -> generate -> policy
    policy    -> record (forbidden)                   | sandbox        FR6
    sandbox   -> verify
    verify    -> approval (pass) | plan (retry) | record (budget spent)   FR8
    approval  -> apply | plan (reject with feedback) | record (reject)   FR11
    apply     -> record -> END
"""

from langgraph.graph import END, START, StateGraph

from copilot.config import get_settings
from copilot.nodes.apply import apply
from copilot.nodes.approval import approval
from copilot.nodes.generate import generate
from copilot.nodes.intake import intake
from copilot.nodes.introspect import introspect
from copilot.nodes.plan import plan
from copilot.nodes.policy import policy
from copilot.nodes.record import record
from copilot.nodes.sandbox import sandbox
from copilot.nodes.verify import verify
from copilot.state import CopilotState

NODES = {
    "intake": intake,
    "introspect": introspect,
    "plan": plan,
    "generate": generate,
    "policy": policy,
    "sandbox": sandbox,
    "verify": verify,
    "approval": approval,
    "apply": apply,
    "record": record,
}


def route_after_intake(state: CopilotState) -> str:
    """FR2: an ambiguous request ends with a clarifying question."""
    return "end" if state.get("clarifying_question") else "introspect"


def route_after_policy(state: CopilotState) -> str:
    """FR6: forbidden in up or down SQL ends the run; a missing verdict fails closed."""
    verdicts = (state.get("policy_verdict"), state.get("down_policy_verdict"))
    if any(v is None or v.risk == "forbidden" for v in verdicts):
        return "record"
    return "sandbox"


def route_after_verify(state: CopilotState, max_retries: int | None = None) -> str:
    """FR8: pass -> approval; fail -> plan while retry_count <= budget; else record.

    retry_count is the number of failed attempts so far (incremented by Verify),
    so the run gets 1 initial attempt plus at most `max_retries` retries.
    """
    if state.get("verify_passed"):
        return "approval"
    budget = get_settings().max_retries if max_retries is None else max_retries
    return "plan" if state.get("retry_count", 0) <= budget else "record"


def route_after_approval(state: CopilotState) -> str:
    """FR11: approve -> apply; reject with feedback -> plan; plain reject -> record."""
    decision = state.get("approval")
    if decision is None:
        return "record"  # fail closed: no decision never reaches apply
    return {"approve": "apply", "reject_with_feedback": "plan"}.get(decision.action, "record")


def build_graph(checkpointer=None):
    """FR9 (checkpointer injected by caller) + the fixed edge set above."""
    g = StateGraph(CopilotState)
    for name, fn in NODES.items():
        g.add_node(name, fn)

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", route_after_intake, {"end": END, "introspect": "introspect"})
    g.add_edge("introspect", "plan")
    g.add_edge("plan", "generate")
    g.add_edge("generate", "policy")
    g.add_conditional_edges("policy", route_after_policy, {"record": "record", "sandbox": "sandbox"})
    g.add_edge("sandbox", "verify")
    g.add_conditional_edges(
        "verify", route_after_verify, {"approval": "approval", "plan": "plan", "record": "record"}
    )
    g.add_conditional_edges(
        "approval", route_after_approval, {"apply": "apply", "plan": "plan", "record": "record"}
    )
    g.add_edge("apply", "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer)
