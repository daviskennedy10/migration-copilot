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
    ("plan", "record"),
    ("generate", "record"),
    ("generate", "policy"),
    ("policy", "plan"),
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
    decision = ApprovalDecision(action=action, approver="lead", approved_hash="h")
    assert route_after_approval({"approval": decision, "sql_hash": "h", "human_rounds": 1}) == expected


def test_missing_decision_never_reaches_apply():
    assert route_after_approval({}) == "record"


def test_apply_without_a_decision_refuses_before_touching_anything():
    from copilot.nodes.apply import apply

    out = apply({"up_sql": "ALTER TABLE t ADD COLUMN c int", "down_sql": "x"}, _deps_plain())
    assert out["apply_result"].outcome == "aborted_hash"
    assert out["run_status"] == "apply_failed"


def _deps_plain():
    from copilot.config import Settings
    from copilot.deps import Deps
    from copilot.trace import Tracer

    return Deps(Settings(_env_file=None), tracer=Tracer(None),
                schema_hash_now=lambda s: (_ for _ in ()).throw(AssertionError("must not be called")))


# --------------------------------------------------------------------------
# Policy node and routing (FR6): the engine's PolicyVerdict is the state type
# --------------------------------------------------------------------------

from copilot.db.blind_spots import BlindSpots, FunctionInfo  # noqa: E402
from copilot.graph import route_after_policy  # noqa: E402
from copilot.nodes.policy import policy, shadowed_functions  # noqa: E402
from copilot.policy.engine import PolicyVerdict, check  # noqa: E402
from copilot.config import Settings  # noqa: E402
from copilot.deps import Deps  # noqa: E402
from copilot.state import SchemaSnapshot  # noqa: E402
from copilot.trace import Tracer  # noqa: E402


from copilot.sandbox.runner import Postcondition  # noqa: E402
from copilot.state import MigrationPlan  # noqa: E402

PLAN = MigrationPlan(steps=["x"], assumptions=[],
                     postconditions=[Postcondition(name="ok", sql="SELECT count(*) >= 0 FROM t")])


def _deps() -> Deps:
    return Deps(Settings(_env_file=None, max_retries=3), tracer=Tracer(None))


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
    deps = _deps()
    out = policy({
        "plan": PLAN,
        "schema_snapshot": _snapshot(_fn("lower", True)),
        "up_sql": "UPDATE orders SET note = lower(note) WHERE id = 1",
        "down_sql": "UPDATE orders SET note = note WHERE id = 1",
    }, deps)
    assert out["policy_verdict"].risk == "forbidden"
    assert out["down_policy_verdict"].risk == "risky"
    assert out["policy_passed"] is False
    [fb] = out["failures"]
    assert (fb.source, fb.script, fb.category, fb.attempt) == ("policy", "up", "forbidden", 1)
    assert "lower" in fb.reason
    assert [line["event"] for line in deps.tracer.lines] == ["policy_block"]
    assert "run_status" not in out  # budget left: back to generate, not the end of the run


def test_policy_node_sends_destructive_up_back_to_plan():
    """Destructive up SQL is not allowed at all; it becomes feedback like forbidden SQL."""
    out = policy({
        "plan": PLAN,
        "schema_snapshot": _snapshot(),
        "up_sql": "ALTER TABLE orders DROP COLUMN legacy",
        "down_sql": "ALTER TABLE orders ADD COLUMN legacy text",
    }, _deps())
    assert out["policy_verdict"].risk == "destructive"
    assert out["failures"][0].category == "destructive"
    assert route_after_policy({**out, "plan": PLAN, "schema_snapshot": _snapshot()}, max_retries=3) == "plan"


def test_policy_budget_spent_sets_status():
    out = policy({"plan": PLAN, "schema_snapshot": _snapshot(), "retry_count": 3,
                  "up_sql": "GRANT ALL ON t TO public", "down_sql": "ALTER TABLE t DROP COLUMN c"}, _deps())
    assert out["retry_count"] == 4
    assert out["run_status"] == "blocked_by_policy"
    assert route_after_policy(out, max_retries=3) == "record"


@pytest.mark.parametrize(
    "up, down, retry_count, expected",
    [
        ("ALTER TABLE t ADD COLUMN c int", "ALTER TABLE t DROP COLUMN c", 0, "sandbox"),
        ("GRANT ALL ON t TO public", "ALTER TABLE t DROP COLUMN c", 1, "plan"),
        ("ALTER TABLE t ADD COLUMN c int", "DO $$ BEGIN END $$", 3, "plan"),
        ("ALTER TABLE t ADD COLUMN c int", "DO $$ BEGIN END $$", 4, "record"),
        ("ALTER TABLE t DROP COLUMN c", "ALTER TABLE t ADD COLUMN c int", 1, "plan"),
    ],
)
def test_route_after_policy(up, down, retry_count, expected):
    state = {"policy_verdict": check(up), "down_policy_verdict": check(down), "retry_count": retry_count,
             "plan": PLAN, "schema_snapshot": _snapshot()}
    assert route_after_policy(state, max_retries=3) == expected


def test_route_after_policy_fails_closed_without_verdicts():
    assert route_after_policy({}) == "record"
    assert route_after_policy({"policy_verdict": check("ALTER TABLE t ADD COLUMN c int")}) == "record"


def test_route_after_policy_sends_postcondition_problems_to_plan():
    bad = MigrationPlan(steps=["x"], assumptions=[],
                        postconditions=[Postcondition(name="b", sql="SELECT pg_sleep(1) IS NULL")])
    ok_sql = {"policy_verdict": check("ALTER TABLE t ADD COLUMN c int"),
              "down_policy_verdict": check("ALTER TABLE t DROP COLUMN c"), "schema_snapshot": _snapshot()}
    assert route_after_policy({**ok_sql, "plan": bad, "retry_count": 1}, max_retries=3) == "plan"
    assert route_after_policy({**ok_sql, "plan": bad, "retry_count": 4}, max_retries=3) == "record"
    assert route_after_policy({**ok_sql, "retry_count": 1}, max_retries=3) == "plan"  # no plan: fail closed
