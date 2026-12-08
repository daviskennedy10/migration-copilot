"""LangGraph state machine for Migration Copilot.

Every edge is declared here, in code. Routers are small pure functions of the
state and can only return one of the destinations listed in their path map,
so no node output, LLM text or error message can add an edge that skips
approval (PRD: Guardrails, last paragraph).

    START -> intake
    intake    -> END (clarifying question)            | introspect     FR2
    introspect -> plan
    plan      -> generate | record (token budget spent)                        guardrail 6
    generate  -> policy | record (token budget spent)                          guardrail 6
    policy    -> sandbox (pass) | plan (any finding, budget left) | record (budget spent)   FR6, FR8
    sandbox   -> verify
    verify    -> approval (pass) | plan (retry) | record (budget spent)   FR8
    approval  -> apply (approve, hash matches) | plan (feedback, <= 3 rounds) | record   FR11
    apply     -> record -> END
"""

import inspect
import time
from functools import partial

from langgraph.graph import END, START, StateGraph

from copilot.config import get_settings
from copilot.deps import Deps
from copilot.nodes.apply import apply
from copilot.nodes.approval import approval
from copilot.nodes.generate import generate
from copilot.nodes.intake import intake
from copilot.nodes.introspect import introspect
from copilot.nodes.plan import plan
from copilot.nodes.policy import blocking_findings, policy, postcondition_violations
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


def route_after_llm(state: CopilotState, next_node: str, max_tokens: int | None = None) -> str:
    """Guardrail 6: a run over its token budget stops after the call that crossed it."""
    from copilot.guards.limits import over_token_budget

    budget = get_settings().max_tokens_per_run if max_tokens is None else max_tokens
    return "record" if over_token_budget(state, budget) else next_node


def route_after_policy(state: CopilotState, max_retries: int | None = None) -> str:
    """FR6/FR8: clean -> sandbox; any blocking finding (SQL or postcondition) -> plan
    while the budget lasts; else record.

    Always back to PLAN, never straight to Generate: the plan's steps and
    assumptions must be rewritten when the SQL they described was refused,
    otherwise the approver reads a stale plan (2026-12-08 live run).
    Findings are recomputed from the state here, not read from a flag, so a
    missing verdict fails closed. retry_count already includes this attempt's
    failure (the policy node incremented it), like route_after_verify.
    """
    up, down = state.get("policy_verdict"), state.get("down_policy_verdict")
    if up is None or down is None:
        return "record"
    sql_blocked = bool(blocking_findings(up, down, bool(state.get("allow_destructive", False))))
    pc_blocked = bool(postcondition_violations(state)) if "schema_snapshot" in state else True
    if not sql_blocked and not pc_blocked:
        return "sandbox"
    budget = get_settings().max_retries if max_retries is None else max_retries
    return "plan" if state.get("retry_count", 0) <= budget else "record"


def route_after_verify(state: CopilotState, max_retries: int | None = None) -> str:
    """FR8: pass -> approval; fail -> plan while retry_count <= budget; else record.

    retry_count is the number of failed attempts so far (incremented by Verify),
    so the run gets 1 initial attempt plus at most `max_retries` retries.
    """
    if state.get("verify_passed"):
        return "approval"
    budget = get_settings().max_retries if max_retries is None else max_retries
    return "plan" if state.get("retry_count", 0) <= budget else "record"


def route_after_approval(state: CopilotState, max_rounds: int | None = None) -> str:
    """FR11/FR12: approve -> apply; reject with feedback -> plan (capped); else record.

    Apply is reached only by an approve whose hash equals the hash of the SQL
    in state; anything else, including no decision, fails closed to record.
    """
    from copilot.approval import MAX_HUMAN_ROUNDS

    decision = state.get("approval")
    if decision is None:
        return "record"
    if decision.action == "approve":
        ok = decision.approved_hash is not None and decision.approved_hash == state.get("sql_hash")
        return "apply" if ok else "record"
    if decision.action == "reject_with_feedback":
        cap = MAX_HUMAN_ROUNDS if max_rounds is None else max_rounds
        return "plan" if 0 < state.get("human_rounds", 0) <= cap else "record"
    return "record"


def _outcome(name: str, out: dict) -> str:
    if name == "policy":
        return "pass" if out.get("policy_passed") else "blocked"
    if name == "sandbox":
        return "pass" if out["sandbox_evidence"].success else "fail"
    if name == "verify":
        return "pass" if out.get("verify_passed") else "fail"
    if name == "intake" and out.get("clarifying_question"):
        return "clarify"
    return "ok"


def _traced(name: str, fn, deps: Deps):
    """FR16: one JSON trace line per node transition (node, attempt, outcome, tokens, ms)."""
    takes_deps = len(inspect.signature(fn).parameters) > 1

    def node(state: CopilotState) -> dict:
        started = time.perf_counter()
        tokens_before = state.get("tokens_used", 0)
        # Plan starts a new attempt, so its line shows the number it is starting.
        overall = state.get("overall_attempt", 0) + (1 if name == "plan" else 0)
        fields = {"run_id": state.get("run_id"), "node": name, "round": state.get("human_rounds", 0) + 1,
                  "attempt": state.get("retry_count", 0) + 1, "overall_attempt": max(overall, 1)}
        try:
            out = fn(state, deps) if takes_deps else fn(state)
        except Exception as exc:
            deps.tracer.emit("node", **fields, outcome="error", tokens=0,
                             ms=round((time.perf_counter() - started) * 1000), error=type(exc).__name__)
            raise
        fields["run_id"] = fields["run_id"] or out.get("run_id")
        deps.tracer.emit("node", **fields, outcome=_outcome(name, out),
                         tokens=out.get("tokens_used", tokens_before) - tokens_before,
                         ms=round((time.perf_counter() - started) * 1000))
        return out

    node.__name__ = name
    return node


def build_graph(checkpointer=None, deps: Deps | None = None, interrupt_before: list[str] | None = None):
    """FR9 (checkpointer injected by caller) + the fixed edge set above.

    `deps` carries the LLM, sandbox, artifact store and tracer; tests pass a
    FakeLLM. Services are created lazily, so building needs no API key.
    """
    deps = deps or Deps()
    budget = deps.settings.max_retries
    g = StateGraph(CopilotState)
    for name, fn in NODES.items():
        g.add_node(name, _traced(name, fn, deps))

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", route_after_intake, {"end": END, "introspect": "introspect"})
    g.add_edge("introspect", "plan")
    tokens = deps.settings.max_tokens_per_run
    g.add_conditional_edges("plan", partial(route_after_llm, next_node="generate", max_tokens=tokens),
                            {"generate": "generate", "record": "record"})
    g.add_conditional_edges("generate", partial(route_after_llm, next_node="policy", max_tokens=tokens),
                            {"policy": "policy", "record": "record"})
    g.add_conditional_edges(
        "policy", partial(route_after_policy, max_retries=budget),
        {"record": "record", "sandbox": "sandbox", "plan": "plan"},
    )
    g.add_edge("sandbox", "verify")
    g.add_conditional_edges(
        "verify", partial(route_after_verify, max_retries=budget),
        {"approval": "approval", "plan": "plan", "record": "record"},
    )
    g.add_conditional_edges(
        "approval", route_after_approval, {"apply": "apply", "plan": "plan", "record": "record"}
    )
    g.add_edge("apply", "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer, interrupt_before=interrupt_before)
