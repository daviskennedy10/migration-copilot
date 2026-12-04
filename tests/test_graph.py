"""Graph structure tests: edges are fixed in code (PRD guardrails), FR8 retry cap, FR11 routing."""

import pytest

from copilot.graph import build_graph, route_after_approval, route_after_verify
from copilot.state import ApprovalDecision

EXPECTED_EDGES = {
    ("__start__", "intake"),
    ("intake", "__end__"),
    ("intake", "introspect"),
    ("introspect", "plan"),
    ("plan", "generate"),
    ("generate", "policy"),
    ("policy", "record"),
    ("policy", "sandbox"),
    ("sandbox", "verify"),
    ("verify", "approval"),
    ("verify", "plan"),
    ("verify", "record"),
    ("approval", "apply"),
    ("approval", "plan"),
    ("approval", "record"),
    ("apply", "record"),
    ("record", "__end__"),
}


def test_edge_set_is_exactly_the_prd_graph():
    g = build_graph().get_graph()
    assert {(e.source, e.target) for e in g.edges} == EXPECTED_EDGES
    # Apply is reachable only from approval.
    assert {e.source for e in g.edges if e.target == "apply"} == {"approval"}


@pytest.mark.parametrize("retry_count,expected", [(1, "plan"), (2, "plan"), (3, "plan"), (4, "record")])
def test_verify_retry_budget_of_three(retry_count, expected):
    state = {"verify_passed": False, "retry_count": retry_count}
    assert route_after_verify(state, max_retries=3) == expected


def test_verify_pass_goes_to_approval():
    assert route_after_verify({"verify_passed": True, "retry_count": 2}, max_retries=3) == "approval"


@pytest.mark.parametrize(
    "action,expected",
    [("approve", "apply"), ("reject_with_feedback", "plan"), ("reject", "record")],
)
def test_approval_routing(action, expected):
    decision = ApprovalDecision(action=action, approver="lead")
    assert route_after_approval({"approval": decision}) == expected


def test_missing_decision_never_reaches_apply():
    assert route_after_approval({}) == "record"


def test_stub_nodes_name_their_fr():
    from copilot.nodes.verify import verify

    with pytest.raises(NotImplementedError, match="FR8"):
        verify({})
