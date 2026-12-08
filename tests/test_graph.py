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


# --------------------------------------------------------------------------
# Policy node and routing (FR6): the engine's PolicyVerdict is the state type
# --------------------------------------------------------------------------

from copilot.db.blind_spots import BlindSpots, FunctionInfo  # noqa: E402
from copilot.graph import route_after_policy  # noqa: E402
from copilot.nodes.policy import policy, shadowed_functions  # noqa: E402
from copilot.policy.engine import PolicyVerdict, check  # noqa: E402
from copilot.state import SchemaSnapshot  # noqa: E402


def _fn(name: str, shadows: bool) -> FunctionInfo:
    return FunctionInfo(schema_name="public", name=name, arguments="integer", kind="function",
                        language="sql", security_definer=False, from_extension=False,
                        shadows_allowlisted=shadows)


def _snapshot(*functions: FunctionInfo) -> SchemaSnapshot:
    return SchemaSnapshot(dump_ref="0" * 64, schema_hash="h", blind_spots=BlindSpots(functions=list(functions)))


def test_state_uses_the_engine_policy_verdict():
    import copilot.state as state

    assert state.CopilotState.__annotations__["policy_verdict"] is PolicyVerdict
    assert not hasattr(state, "StatementVerdict")


def test_shadowed_functions_come_from_blind_spots():
    snap = _snapshot(_fn("lower", True), _fn("my_helper", False))
    assert shadowed_functions(snap) == frozenset({"lower"})


def test_policy_node_checks_up_and_down_with_shadowed_set():
    out = policy({
        "schema_snapshot": _snapshot(_fn("lower", True)),
        "up_sql": "UPDATE orders SET note = lower(note) WHERE id = 1",
        "down_sql": "UPDATE orders SET note = note WHERE id = 1",
    })
    assert out["policy_verdict"].risk == "forbidden"
    assert out["down_policy_verdict"].risk == "risky"
    assert out["run_status"] == "blocked_by_policy"


def test_policy_node_passes_destructive_on_to_sandbox():
    """Destructive is decided at approval (human checkbox), not here; only forbidden ends the run."""
    out = policy({
        "schema_snapshot": _snapshot(),
        "up_sql": "ALTER TABLE orders DROP COLUMN legacy",
        "down_sql": "ALTER TABLE orders ADD COLUMN legacy text",
    })
    assert out["policy_verdict"].risk == "destructive"
    assert "run_status" not in out
    assert route_after_policy(out) == "sandbox"


@pytest.mark.parametrize(
    "up, down, expected",
    [
        ("ALTER TABLE t ADD COLUMN c int", "ALTER TABLE t DROP COLUMN c", "sandbox"),
        ("GRANT ALL ON t TO public", "ALTER TABLE t DROP COLUMN c", "record"),
        ("ALTER TABLE t ADD COLUMN c int", "DO $$ BEGIN END $$", "record"),
    ],
)
def test_route_after_policy(up, down, expected):
    state = {"policy_verdict": check(up), "down_policy_verdict": check(down)}
    assert route_after_policy(state) == expected


def test_route_after_policy_fails_closed_without_verdicts():
    assert route_after_policy({}) == "record"
    assert route_after_policy({"policy_verdict": check("ALTER TABLE t ADD COLUMN c int")}) == "record"
