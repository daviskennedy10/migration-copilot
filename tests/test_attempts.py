"""One monotonic overall attempt counter per run; human rounds shown separately."""

from langgraph.types import Command

from copilot.state import FailureFeedback
from tests.test_loop import FAILED_23502, FIXED, NAIVE, NO_NULLS, PASSED, FakeProve, _plan
from tests.test_memory_loop import _graph, _start
from tests.test_web import _submit

from copilot.memory.store import InMemoryStore

FEEDBACK = "Backfill with 'unknown' instead."


def _two_rounds(tmp_path):
    responses = [_plan(NO_NULLS), NAIVE, _plan(NO_NULLS), FIXED,   # round 1: fail, pass
                 _plan(NO_NULLS), NAIVE, _plan(NO_NULLS), FIXED]   # round 2: fail, pass
    graph, deps, _ = _graph(tmp_path, responses, FakeProve([FAILED_23502, PASSED, FAILED_23502, PASSED]),
                            InMemoryStore())
    out, config = _start(graph)
    out = graph.invoke(Command(resume={"action": "reject_with_feedback", "approver": "ada",
                                       "feedback": FEEDBACK}), config)
    return graph, deps, out, config


def test_failures_carry_round_attempt_and_monotonic_overall(tmp_path):
    _, _, out, _ = _two_rounds(tmp_path)
    assert [(f.round, f.attempt, f.overall) for f in out["failures"]] == [(1, 1, 1), (2, 1, 3)]
    assert [f.label for f in out["failures"]] == ["round 1, attempt 1 (overall 1)",
                                                  "round 2, attempt 1 (overall 3)"]
    assert out["overall_attempt"] == 4


def test_node_trace_lines_carry_round_attempt_and_overall(tmp_path):
    _, deps, _, _ = _two_rounds(tmp_path)
    plans = [x for x in deps.tracer.lines if x["event"] == "node" and x["node"] == "plan"]
    assert [(x["round"], x["attempt"], x["overall_attempt"]) for x in plans] == \
        [(1, 1, 1), (1, 2, 2), (2, 1, 3), (2, 2, 4)]
    overall = [x["overall_attempt"] for x in deps.tracer.lines if x["event"] == "node" and "overall_attempt" in x]
    assert overall == sorted(overall)  # never goes backwards


def test_report_uses_the_label(tmp_path):
    graph, _, _, config = _two_rounds(tmp_path)
    final = graph.invoke(Command(resume={"action": "reject", "approver": "ada"}), config)
    assert "round 2, attempt 1 (overall 3): sandbox" in final["report"]
    assert "Attempts: 4 overall in 2 rounds" in final["report"]


def test_old_feedback_without_round_defaults_sensibly():
    f = FailureFeedback(attempt=2, source="sandbox", step="up")
    assert (f.round, f.overall, f.label) == (1, 2, "round 1, attempt 2 (overall 2)")


def test_approval_page_history_shows_round_and_overall(make_client):
    client, _, _ = make_client([_plan(NO_NULLS), NAIVE, _plan(NO_NULLS), FIXED],
                               prove=FakeProve([FAILED_23502, PASSED]))
    run_id = _submit(client, "make orders.status NOT NULL")
    html = client.get(f"/runs/{run_id}").text
    assert "round 1, attempt 1 (overall 1)" in html


from tests.test_web import make_client  # noqa: E402,F401  (fixture)
