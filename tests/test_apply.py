"""Apply node (FR12, FR13, FR14) against a throwaway prod_local. Test-first.

Covers: hash mismatch refused; elevated without phrase refused; drift aborts;
a false postcondition rolls back and leaves the schema unchanged; lock and
statement timeouts are applied; success commits.
"""

import json
import threading
from datetime import UTC, datetime

import psycopg
import pytest

from copilot.approval import APPROVE_PHRASE, sql_hash
from copilot.db.introspect import current_schema_hash
from copilot.deps import Deps
from copilot.nodes.apply import apply
from copilot.sandbox.runner import Postcondition
from copilot.state import ApprovalDecision, MigrationPlan, SchemaSnapshot
from copilot.trace import Tracer
from tests import pg_throwaway
from tests.test_sandbox import requires_docker

pytestmark = [pytest.mark.docker, requires_docker]

UP = ("UPDATE orders SET status = 'pending' WHERE status IS NULL;\n"
      "ALTER TABLE orders ALTER COLUMN status SET NOT NULL;")
DOWN = "ALTER TABLE orders ALTER COLUMN status DROP NOT NULL;"
GOOD_PCS = [Postcondition(name="no nulls", sql="SELECT count(*) = 0 FROM orders WHERE status IS NULL"),
            Postcondition(name="rows kept", sql="SELECT count(*) = 10 FROM orders")]


@pytest.fixture(scope="module")
def prod():
    p = pg_throwaway.start()
    try:
        yield p
    finally:
        p.container.remove(force=True, v=True)


@pytest.fixture
def fresh(prod):
    prod.reset()
    return prod


def _superuser(prod, sql):
    with psycopg.connect(prod.superuser_url, autocommit=True) as c:
        c.execute(sql)


def _status_nullable(prod) -> bool:
    with psycopg.connect(prod.superuser_url) as c:
        return c.execute("SELECT is_nullable = 'YES' FROM information_schema.columns "
                         "WHERE table_name = 'orders' AND column_name = 'status'").fetchone()[0]


def _null_count(prod) -> int:
    with psycopg.connect(prod.superuser_url) as c:
        return c.execute("SELECT count(*) FROM orders WHERE status IS NULL").fetchone()[0]


def _state(prod, *, up=UP, down=DOWN, pcs=GOOD_PCS, approved_hash=None, elevated=False, phrase=None,
           schema_hash=None):
    h = sql_hash(up, down)
    return {
        "run_id": "apply-test", "up_sql": up, "down_sql": down, "elevated": elevated,
        "plan": MigrationPlan(steps=["s"], assumptions=[], postconditions=pcs),
        "schema_snapshot": SchemaSnapshot(dump_ref="0" * 64, schema_sql="",
                                          schema_hash=schema_hash or current_schema_hash(prod.settings)),
        "sql_hash": h,
        "approval": ApprovalDecision(action="approve", approver="ada", approved_hash=approved_hash or h,
                                     typed_phrase=phrase, decided_at=datetime.now(UTC)),
    }


def _apply(prod, state, schema_hash_now=None, **settings_overrides):
    deps = Deps(prod.settings.model_copy(update=settings_overrides), tracer=Tracer(None),
                schema_hash_now=schema_hash_now)
    return apply(state, deps)


def test_success_commits_and_reruns_postconditions(fresh):
    out = _apply(fresh, _state(fresh))
    r = out["apply_result"]
    assert (r.outcome, r.success) == ("applied", True), r
    assert [p.passed for p in r.postconditions] == [True, True]
    assert r.statements_run == 2
    assert out["run_status"] == "applied"
    assert _status_nullable(fresh) is False and _null_count(fresh) == 0


def test_hash_mismatch_is_refused_and_nothing_runs(fresh):
    state = _state(fresh, approved_hash="0" * 64)
    out = _apply(fresh, state)
    assert out["apply_result"].outcome == "aborted_hash"
    assert out["run_status"] == "apply_failed"
    assert _null_count(fresh) == 3


def test_sql_changed_after_approval_is_refused(fresh):
    state = _state(fresh)
    state["up_sql"] = UP + "\nUPDATE orders SET total = 0 WHERE id > 0;"  # tampered after approval
    out = _apply(fresh, state)
    assert out["apply_result"].outcome == "aborted_hash"
    assert _null_count(fresh) == 3


@pytest.mark.parametrize("action", ["reject", "reject_with_feedback"])
def test_non_approve_decision_is_refused(fresh, action):
    state = _state(fresh)
    state["approval"] = state["approval"].model_copy(update={"action": action})
    assert _apply(fresh, state)["apply_result"].outcome == "aborted_hash"


def test_elevated_run_without_the_phrase_is_refused(fresh):
    for phrase in (None, "i approve destructive changes"):
        out = _apply(fresh, _state(fresh, elevated=True, phrase=phrase))
        assert out["apply_result"].outcome == "aborted_phrase"
        assert _null_count(fresh) == 3
    assert _apply(fresh, _state(fresh, elevated=True, phrase=APPROVE_PHRASE))["apply_result"].outcome == "applied"


def test_drift_aborts_and_applies_nothing(fresh):
    state = _state(fresh)  # schema hash taken now, like the sandbox's snapshot
    _superuser(fresh, "ALTER TABLE orders ADD COLUMN sneaky text")
    out = _apply(fresh, state)
    r = out["apply_result"]
    assert r.outcome == "aborted_drift" and "drift" in r.reason
    assert r.schema_hash_expected != r.schema_hash_found
    assert _null_count(fresh) == 3


def test_false_postcondition_rolls_back_and_leaves_schema_unchanged(fresh):
    before = current_schema_hash(fresh.settings)
    pcs = GOOD_PCS + [Postcondition(name="impossible", sql="SELECT count(*) = 999 FROM orders")]
    out = _apply(fresh, _state(fresh, pcs=pcs))
    r = out["apply_result"]
    assert r.outcome == "rolled_back" and "impossible" in r.reason
    assert [p.passed for p in r.postconditions] == [True, True, False]
    assert current_schema_hash(fresh.settings) == before
    assert _status_nullable(fresh) is True and _null_count(fresh) == 3  # the backfill rolled back too


def test_failing_statement_rolls_back_with_sqlstate(fresh):
    up = "UPDATE orders SET status = 'x' WHERE id = 1;\nALTER TABLE orders ADD CONSTRAINT bad CHECK (total < 0);"
    out = _apply(fresh, _state(fresh, up=up, down="ALTER TABLE orders DROP CONSTRAINT bad;"))
    r = out["apply_result"]
    assert (r.outcome, r.sqlstate) == ("rolled_back", "23514")
    assert "CHECK" in r.failing_statement
    with psycopg.connect(fresh.superuser_url) as c:
        assert c.execute("SELECT status FROM orders WHERE id = 1").fetchone()[0] == "paid"


def test_statement_timeout_is_applied(fresh):
    up = "UPDATE orders SET status = 'x' WHERE id = 1 AND pg_sleep(3) IS NOT NULL;"
    out = _apply(fresh, _state(fresh, up=up, down=DOWN), apply_statement_timeout_ms=300)
    r = out["apply_result"]
    assert (r.outcome, r.sqlstate) == ("rolled_back", "57014")  # query_canceled
    assert (r.lock_timeout_ms, r.statement_timeout_ms) == (fresh.settings.apply_lock_timeout_ms, 300)


def test_lock_timeout_is_applied(fresh):
    locked, release = threading.Event(), threading.Event()

    def hold_lock():
        with psycopg.connect(fresh.superuser_url) as c:
            c.execute("LOCK TABLE orders IN ACCESS EXCLUSIVE MODE")
            locked.set()
            release.wait(10)

    state = _state(fresh)
    t = threading.Thread(target=hold_lock)
    t.start()
    try:
        assert locked.wait(10)
        # pg_dump would wait on the lock, so this test injects the (unchanged) schema hash.
        out = _apply(fresh, state, schema_hash_now=lambda s: state["schema_snapshot"].schema_hash,
                     apply_lock_timeout_ms=200)
    finally:
        release.set()
        t.join()
    r = out["apply_result"]
    assert (r.outcome, r.sqlstate) == ("rolled_back", "55P03")  # lock_not_available


def test_result_is_traced(fresh):
    tracer = Tracer(None)
    apply(_state(fresh), Deps(fresh.settings, tracer=tracer))
    [line] = [x for x in tracer.lines if x["event"] == "apply"]
    assert line["outcome"] == "applied"
    assert fresh.writer_password not in json.dumps(tracer.lines)


# --------------------------------------------------------------------------
# Full fake run through the graph into apply, then scan for the write URL
# --------------------------------------------------------------------------

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.types import Command  # noqa: E402

from copilot.artifacts import ArtifactStore  # noqa: E402
from copilot.checkpoint import serializer  # noqa: E402
from copilot.graph import build_graph  # noqa: E402
from copilot.llm import FakeLLM  # noqa: E402
from copilot.memory.store import InMemoryStore  # noqa: E402
from tests.test_loop import FakeProve, PASSED, _plan, _sql  # noqa: E402


def test_full_run_applies_and_never_puts_the_write_url_in_state_or_prompts(fresh, tmp_path):
    store = ArtifactStore(tmp_path)
    snapshot = SchemaSnapshot(dump_ref=store.put("-- dump"), schema_sql="CREATE TABLE public.orders (...);",
                              schema_hash=current_schema_hash(fresh.settings),
                              row_counts={"public.orders": 10})
    llm = FakeLLM([_plan(("no nulls", "SELECT count(*) = 0 FROM orders WHERE status IS NULL")), _sql(UP, DOWN)])
    tracer = Tracer(tmp_path / "trace.jsonl")
    deps = Deps(fresh.settings, llm=llm, prove=FakeProve([PASSED]), store=store, tracer=tracer,
                take_snapshot=lambda s, store=None: snapshot, memory=InMemoryStore())
    saver = InMemorySaver(serde=serializer())
    graph = build_graph(checkpointer=saver, deps=deps)
    config = {"configurable": {"thread_id": "scan"}}
    out = graph.invoke({"request": "make orders.status NOT NULL", "run_id": "scan"}, config)
    h = out["__interrupt__"][0].value["sql_hash"]
    final = graph.invoke(Command(resume={"action": "approve", "approver": "ada", "approved_hash": h}), config)
    assert final["apply_result"].outcome == "applied"
    assert final["run_status"] == "applied"
    assert _null_count(fresh) == 0

    secrets = [fresh.settings.prod_write_url.get_secret_value(), fresh.writer_password]
    blobs = [repr(final)]
    for cp in saver.list(None):
        blobs.append(repr(cp.checkpoint))
        blobs.append(serializer().dumps_typed(cp.checkpoint)[1].decode("latin-1"))
        blobs.append(repr(cp.pending_writes))
    blobs += [c["prompt"] + c["system"] for c in llm.calls]
    blobs.append((tmp_path / "trace.jsonl").read_text())
    assert len(llm.calls) == 2 and len(blobs) > 10
    # Control: the scan does see state content (the request, the approved hash, the SQL).
    for present in ("make orders.status NOT NULL", h, "SET NOT NULL"):
        assert any(present in b for b in blobs), present
    for secret in secrets:
        assert all(secret not in b for b in blobs), "write credentials leaked into state, prompts or trace"
