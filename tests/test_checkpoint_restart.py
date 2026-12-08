"""FR9: a run paused at approval survives losing the process's graph and connection.

Uses a throwaway postgres:16 (published on a random 127.0.0.1 port), never copilot_meta.
"""

import json
import time
import uuid

import docker
import psycopg
import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from copilot.checkpoint import CONN_KWARGS, serializer
from copilot.graph import build_graph
from tests.test_loop import FIXED, NO_NULLS, PASSED, FakeProve, _plan, _run_deps
from tests.test_sandbox import requires_docker

pytestmark = pytest.mark.docker


@pytest.fixture(scope="module")
def meta_url():
    client = docker.from_env()
    container = client.containers.run(
        "postgres:16", name=f"copilot-meta-test-{uuid.uuid4().hex[:8]}", detach=True,
        environment={"POSTGRES_PASSWORD": "meta-test-pw", "POSTGRES_DB": "copilot_meta"},
        ports={"5432/tcp": ("127.0.0.1", None)},
    )
    try:
        deadline = time.monotonic() + 60
        while container.exec_run(["pg_isready", "-h", "127.0.0.1", "-q"]).exit_code != 0:
            assert time.monotonic() < deadline, "meta test container not ready"
            time.sleep(0.5)
        container.reload()
        port = container.ports["5432/tcp"][0]["HostPort"]
        yield f"postgresql://postgres:meta-test-pw@127.0.0.1:{port}/copilot_meta"
    finally:
        container.remove(force=True, v=True)


@requires_docker
def test_paused_run_resumes_on_a_new_connection_and_graph(meta_url, tmp_path, caplog):
    run_id = uuid.uuid4().hex
    config = {"configurable": {"thread_id": run_id}}

    # Process 1: run to the approval interrupt, then throw everything away.
    deps1, _ = _run_deps(tmp_path, [_plan(NO_NULLS), FIXED], prove=FakeProve([PASSED]))
    conn1 = psycopg.connect(meta_url, **CONN_KWARGS)
    saver1 = PostgresSaver(conn1, serde=serializer())
    saver1.setup()
    graph1 = build_graph(checkpointer=saver1, deps=deps1)
    out = graph1.invoke({"request": "make orders.status NOT NULL", "run_id": run_id,
                         "database_id": "prod_local"}, config)
    [intr] = out["__interrupt__"]
    shown_hash = intr.value["sql_hash"]
    assert graph1.get_state(config).next == ("approval",)
    del graph1, saver1
    conn1.close()

    # Process 2: new connection, new saver, new graph, new services; the LLM is
    # never needed again, so it gets an empty script (any call would fail).
    deps2, llm2 = _run_deps(tmp_path / "p2", [], prove=FakeProve([]))
    with psycopg.connect(meta_url, **CONN_KWARGS) as conn2:
        graph2 = build_graph(checkpointer=PostgresSaver(conn2, serde=serializer()), deps=deps2)
        paused = graph2.get_state(config)
        assert paused.next == ("approval",)
        assert paused.values["up_sql"] == json.loads(FIXED)["up_sql"]
        assert paused.values["sandbox_evidence"].success is True  # pydantic models round-trip
        assert paused.tasks[0].interrupts[0].value["sql_hash"] == shown_hash

        final = graph2.invoke(Command(resume={"action": "approve", "approver": "Ada",
                                              "approved_hash": shown_hash}), config)

    nodes = [line["node"] for line in deps2.tracer.lines if line["event"] == "node"]
    assert nodes == ["approval", "apply", "record"]  # continued to the next node, not from the start
    assert llm2.calls == []
    assert final["approval"].approved_hash == shown_hash
    assert final["apply_result"].outcome == "aborted_drift"  # the fake target "drifted": nothing written
    assert final["run_status"] == "apply_failed"
    assert "unregistered type" not in caplog.text  # every state type is on the serializer allowlist
