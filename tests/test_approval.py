"""Approval (FR9-FR12): interrupt payload, decisions, elevated phrase, human rounds, apply gating."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from copilot.approval import APPROVE_PHRASE, MAX_HUMAN_ROUNDS, ApprovalPayload, sql_hash
from copilot.graph import build_graph, route_after_approval
from copilot.state import ApprovalDecision
from tests.test_loop import (
    DROP_NOTE, FIXED, NO_NULLS, PASSED, SAME_ROWS, FakeProve, _plan, _run_deps,
)


def _start(tmp_path, responses, *, prove=None, allow_destructive=False, request="make orders.status NOT NULL"):
    deps, llm = _run_deps(tmp_path, responses, prove=prove or FakeProve([PASSED] * 5))
    graph = build_graph(checkpointer=InMemorySaver(), deps=deps)
    config = {"configurable": {"thread_id": "run-1"}}
    out = graph.invoke({"request": request, "run_id": "run-1", "database_id": "prod_local",
                        "allow_destructive": allow_destructive}, config)
    return graph, config, out, deps, llm


def _payload(out) -> dict:
    [intr] = out["__interrupt__"]
    return intr.value


def _decide(graph, config, **decision):
    return graph.invoke(Command(resume=decision), config)


def test_sql_hash_covers_up_and_down_with_a_separator():
    assert sql_hash("a", "b") != sql_hash("ab", "")
    assert sql_hash("a", "b") != sql_hash("a", "b ")
    assert len(sql_hash("a", "b")) == 64


def test_payload_has_everything_the_approver_needs(tmp_path):
    graph, config, out, deps, _ = _start(tmp_path, [_plan(NO_NULLS, SAME_ROWS), FIXED])
    payload = _payload(out)
    ApprovalPayload.model_validate(payload)  # complete and well-typed
    up, down = json.loads(FIXED)["up_sql"], json.loads(FIXED)["down_sql"]
    assert payload["request"] == "make orders.status NOT NULL"
    assert payload["plan_steps"] and payload["postconditions"]
    assert payload["assumptions"] == ["NULL statuses become 'pending'"]
    assert (payload["up_sql"], payload["down_sql"]) == (up, down)
    assert payload["sql_hash"] == sql_hash(up, down)
    assert payload["risk"] == "risky" and payload["elevated"] is False
    for key in ("schema_change", "postcondition_results", "dml_effects", "touches_all_rows",
                "inserts_literal_data", "assumptions_count", "reversible", "blind_spots",
                "touched_tables", "retry_history", "human_rounds", "written_values"):
        assert key in payload, key
    assert payload["touched_tables"] == ["public.orders"]
    assert [(w["column"], w["value"]) for w in payload["written_values"]] == [("status", "'pending'")]
    assert graph.get_state(config).next == ("approval",)


def test_apply_is_unreachable_without_an_approve_decision():
    assert route_after_approval({}) == "record"
    for action in ("reject", "reject_with_feedback"):
        d = ApprovalDecision(action=action, approver="lead", feedback="x", approved_hash="h")
        assert route_after_approval({"approval": d, "sql_hash": "h", "human_rounds": 1}) != "apply"
    approve = ApprovalDecision(action="approve", approver="lead", approved_hash="h")
    assert route_after_approval({"approval": approve, "sql_hash": "h"}) == "apply"
    # An approve for different SQL than the state holds never reaches apply.
    assert route_after_approval({"approval": approve, "sql_hash": "other"}) == "record"
    edges = {(e.source, e.target) for e in build_graph().get_graph().edges}
    assert {s for s, t in edges if t == "apply"} == {"approval"}


def test_approve_continues_to_apply(tmp_path):
    graph, config, out, deps, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED])
    p = _payload(out)
    final = _decide(graph, config, action="approve", approver="Ada", approved_hash=p["sql_hash"])
    assert final["approval"].approver == "Ada"
    assert final["approval"].approved_hash == p["sql_hash"]
    assert final["approval"].decided_at is not None
    assert final["sql_hash"] == p["sql_hash"]
    nodes = [line["node"] for line in deps.tracer.lines if line["event"] == "node"]
    assert nodes[-3:] == ["approval", "apply", "record"]


def test_approve_with_a_stale_hash_is_refused_and_asks_again(tmp_path):
    graph, config, out, _, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED])
    again = _decide(graph, config, action="approve", approver="Ada", approved_hash="0" * 64)
    assert "hash" in _payload(again)["error"]
    assert graph.get_state(config).next == ("approval",)


def test_reject_ends_the_run(tmp_path):
    graph, config, out, deps, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED])
    final = _decide(graph, config, action="reject", approver="Ada")
    assert final["run_status"] == "rejected"
    assert "apply" not in [line["node"] for line in deps.tracer.lines if line["event"] == "node"]
    assert graph.get_state(config).next == ()


def test_reject_with_feedback_loops_to_plan_with_a_trusted_block_and_fresh_budget(tmp_path):
    graph, config, out, deps, llm = _start(
        tmp_path, [_plan(NO_NULLS), FIXED, _plan(NO_NULLS), FIXED],
        prove=FakeProve([PASSED, PASSED]))
    graph.update_state(config, {"retry_count": 2})  # earlier failures used part of the budget
    after = _decide(graph, config, action="reject_with_feedback", approver="Ada",
                    feedback="Use 'unknown' instead of 'pending' for missing statuses.")
    assert after["human_rounds"] == 1
    assert after["retry_count"] == 0
    replan = llm.calls[2]
    assert replan["node"] == "plan"
    prompt = replan["prompt"]
    trusted = prompt.split("<approver-instructions>")[1].split("</approver-instructions>")[0]
    assert "Use 'unknown' instead of 'pending'" in trusted
    # The instruction is not inside any untrusted-data block.
    for block in prompt.split("<untrusted-data")[1:]:
        assert "instead of 'pending'" not in block.split("</untrusted-data")[0]
    assert graph.get_state(config).next == ("approval",)  # back for a new decision


def test_reject_with_feedback_needs_feedback_text(tmp_path):
    graph, config, out, _, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED])
    again = _decide(graph, config, action="reject_with_feedback", approver="Ada", feedback="  ")
    assert "feedback" in _payload(again)["error"]


def test_human_rounds_are_capped(tmp_path):
    rounds = MAX_HUMAN_ROUNDS + 1
    graph, config, out, deps, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED] * rounds,
                                         prove=FakeProve([PASSED] * rounds))
    for _ in range(MAX_HUMAN_ROUNDS):
        _decide(graph, config, action="reject_with_feedback", approver="Ada", feedback="try again")
        assert graph.get_state(config).next == ("approval",)
    final = _decide(graph, config, action="reject_with_feedback", approver="Ada", feedback="once more")
    assert final["run_status"] == "rejected"
    assert graph.get_state(config).next == ()


# --------------------------------------------------------------------------
# Elevated runs need the exact typed phrase
# --------------------------------------------------------------------------


def test_elevated_approval_requires_the_exact_phrase(tmp_path):
    graph, config, out, deps, _ = _start(tmp_path, [_plan(NO_NULLS), DROP_NOTE], allow_destructive=True,
                                         request="drop the total column from orders")
    p = _payload(out)
    assert p["elevated"] is True and p["required_phrase"] == APPROVE_PHRASE
    for wrong in (None, "", "i approve destructive changes", "I approve destructive changes!", "yes"):
        again = _decide(graph, config, action="approve", approver="Ada", approved_hash=p["sql_hash"],
                        typed_phrase=wrong)
        assert "phrase" in _payload(again)["error"]
        assert graph.get_state(config).next == ("approval",)
    final = _decide(graph, config, action="approve", approver="Ada", approved_hash=p["sql_hash"],
                    typed_phrase=APPROVE_PHRASE)
    assert final["approval"].action == "approve"
    assert [line["node"] for line in deps.tracer.lines if line["event"] == "node"][-2:] == ["apply", "record"]


def test_non_elevated_run_does_not_need_the_phrase(tmp_path):
    graph, config, out, _, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED])
    p = _payload(out)
    assert p["required_phrase"] is None
    final = _decide(graph, config, action="approve", approver="Ada", approved_hash=p["sql_hash"])
    assert final["approval"].action == "approve"


@pytest.mark.parametrize("bad", [{"action": "approve"}, {"action": "launch", "approver": "x"}, "approve"])
def test_malformed_decisions_are_refused(tmp_path, bad):
    graph, config, out, _, _ = _start(tmp_path, [_plan(NO_NULLS), FIXED])
    again = graph.invoke(Command(resume=bad), config)
    assert _payload(again)["error"]
    assert graph.get_state(config).next == ("approval",)
