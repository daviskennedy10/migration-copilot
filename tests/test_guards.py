"""Guardrail 6 (copilot/guards/limits.py): per-user rate limit and per-run token budget."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from copilot.graph import build_graph
from copilot.guards.limits import InMemoryRateLimiter, PostgresRateLimiter, RateLimited
from copilot.runs import MemoryRunIndex, RunService
from copilot.trace import Tracer
from tests.test_loop import FIXED, NO_NULLS, PASSED, FakeProve, _plan, _run_deps
from tests.test_sandbox import requires_docker
from web.app import create_app


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


def test_in_memory_limiter_allows_ten_per_hour_per_user():
    clock = Clock()
    limiter = InMemoryRateLimiter(max_per_hour=10, clock=clock)
    for _ in range(10):
        limiter.admit("ada")
    with pytest.raises(RateLimited, match="10 runs per hour"):
        limiter.admit("ada")
    limiter.admit("ben")  # per user
    clock.now += timedelta(minutes=61)
    limiter.admit("ada")  # the window slid


@pytest.mark.docker
@requires_docker
def test_postgres_limiter_counts_survive_a_new_instance(meta_url):
    limiter = PostgresRateLimiter(meta_url, max_per_hour=3)
    for _ in range(3):
        limiter.admit("carol")
    restarted = PostgresRateLimiter(meta_url, max_per_hour=3)  # as after an app restart
    with pytest.raises(RateLimited):
        restarted.admit("carol")
    assert restarted.count("carol") == 3  # the refused attempt was not recorded
    restarted.admit("dave")


def _client(tmp_path, limiter, responses=None):
    deps, llm = _run_deps(tmp_path, responses or [_plan(NO_NULLS), FIXED] * 3, prove=FakeProve([PASSED] * 3))
    service = RunService(build_graph(checkpointer=InMemorySaver(), deps=deps), MemoryRunIndex(),
                         limiter=limiter, tracer=deps.tracer)
    client = TestClient(create_app(service, users={"ada": "pw", "ben": "pw"}))
    client.__enter__()
    return client, service, deps


def test_web_refuses_the_eleventh_run_with_a_clear_error_and_creates_no_run(tmp_path):
    limiter = InMemoryRateLimiter(max_per_hour=2, clock=Clock())
    client, service, deps = _client(tmp_path, limiter)
    for _ in range(2):
        assert client.post("/runs", data={"text": "make orders.status NOT NULL"}, auth=("ada", "pw"),
                           follow_redirects=False).status_code == 303
    r = client.post("/runs", data={"text": "make orders.status NOT NULL"}, auth=("ada", "pw"),
                    follow_redirects=False)
    assert r.status_code == 429
    assert "2 runs per hour" in r.text
    assert len(service.index.list()) == 2
    lines = [x for x in deps.tracer.lines if x["event"] == "rate_limit"]
    assert [x["allowed"] for x in lines] == [True, True, False]
    assert all(x["user"] == "ada" for x in lines)
    assert client.post("/runs", data={"text": "x orders"}, auth=("ben", "pw"),
                       follow_redirects=False).status_code == 303


def test_run_records_who_submitted_it(tmp_path):
    client, service, _ = _client(tmp_path, InMemoryRateLimiter(max_per_hour=10, clock=Clock()))
    client.post("/runs", data={"text": "make orders.status NOT NULL"}, auth=("ben", "pw"))
    assert [r.submitted_by for r in service.index.list()] == ["ben"]


# --------------------------------------------------------------------------
# Token budget per run
# --------------------------------------------------------------------------


def test_token_budget_aborts_the_loop_with_a_report(tmp_path):
    from tests.test_loop import FAILED_23502, NAIVE

    deps, llm = _run_deps(tmp_path, [_plan(NO_NULLS), NAIVE, _plan(NO_NULLS), NAIVE, _plan(NO_NULLS), NAIVE],
                          prove=FakeProve([FAILED_23502] * 3), max_tokens=1)
    graph = build_graph(checkpointer=InMemorySaver(), deps=deps)
    final = graph.invoke({"request": "make orders.status NOT NULL", "run_id": "t"},
                         {"configurable": {"thread_id": "t"}})
    assert final["run_status"] == "token_budget_exceeded"
    assert [c["node"] for c in llm.calls] == ["plan"]  # stopped right after the first call
    assert "token" in final["report"].lower() and "Nothing was applied" in final["report"]
    [line] = [x for x in deps.tracer.lines if x["event"] == "token_budget_exceeded"]
    assert line["tokens"] > line["budget"] == 1 and line["node"] == "plan"
    assert [x["node"] for x in deps.tracer.lines if x["event"] == "node"][-1] == "record"


def test_budget_is_checked_after_generate_too(tmp_path):
    deps, llm = _run_deps(tmp_path, [_plan(NO_NULLS), FIXED], prove=FakeProve([PASSED]), max_tokens=10_000)
    graph = build_graph(checkpointer=InMemorySaver(), deps=deps)
    config = {"configurable": {"thread_id": "g"}}
    # Spend almost the whole budget before the run's generate call.
    out = graph.invoke({"request": "make orders.status NOT NULL", "run_id": "g"}, config,
                       interrupt_before=["generate"])
    graph.update_state(config, {"tokens_used": 9_999})
    final = graph.invoke(None, config)
    assert final["run_status"] == "token_budget_exceeded"
    assert [c["node"] for c in llm.calls] == ["plan", "generate"]


def test_runs_under_budget_are_untouched(tmp_path):
    deps, _ = _run_deps(tmp_path, [_plan(NO_NULLS), FIXED], prove=FakeProve([PASSED]))
    graph = build_graph(checkpointer=InMemorySaver(), deps=deps)
    out = graph.invoke({"request": "make orders.status NOT NULL", "run_id": "u"}, {"configurable": {"thread_id": "u"}})
    assert out["__interrupt__"] and out["run_status"] == "awaiting_approval"
    assert not any(x["event"] == "token_budget_exceeded" for x in deps.tracer.lines)
