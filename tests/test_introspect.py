"""Introspect node tests (FR3, FR7 input). Need Docker and prod_local on 127.0.0.1:5433."""

import docker
import pytest

from copilot.db.blind_spots import BlindSpots
from copilot.db.introspect import take_snapshot
from copilot.db.roles import readonly
from copilot.nodes import introspect as introspect_module
from copilot.sandbox.runner import SANDBOX_LABEL, Postcondition, Sandbox, prove_migration
from tests.test_blind_spots import SETUP, TEARDOWN
from tests.test_roles import _host_settings, requires_prod_local
from tests.test_sandbox import SETTINGS as SANDBOX_SETTINGS
from tests.test_sandbox import requires_docker

pytestmark = [pytest.mark.prod_local, pytest.mark.docker]


@pytest.fixture(scope="module")
def snapshot():
    return take_snapshot(_host_settings())


def _live_counts() -> dict[str, int]:
    with readonly(_host_settings()) as conn:
        return {
            "public.customers": conn.execute("SELECT count(*) FROM customers").fetchone()[0],
            "public.orders": conn.execute("SELECT count(*) FROM orders").fetchone()[0],
        }


@requires_docker
@requires_prod_local
def test_snapshot_has_schema_data_hash_and_counts(snapshot):
    assert "CREATE TABLE public.orders" in snapshot.schema_sql
    assert "COPY public.orders" not in snapshot.schema_sql  # schema text has no data
    assert "CREATE TABLE public.orders" in snapshot.dump_sql
    assert "COPY public.orders" in snapshot.dump_sql  # the sandbox gets the data too
    assert len(snapshot.schema_hash) == 64
    assert snapshot.row_counts == _live_counts()
    assert isinstance(snapshot.blind_spots, BlindSpots)


@requires_docker
@requires_prod_local
def test_schema_hash_is_stable(snapshot):
    assert take_snapshot(_host_settings()).schema_hash == snapshot.schema_hash


@requires_docker
@requires_prod_local
def test_dump_loads_into_the_sandbox_with_identical_row_counts(snapshot):
    """FR7: the sandbox gets an exact copy of the target's schema and data."""
    with Sandbox(SANDBOX_SETTINGS) as sb:
        result = sb.load_dump(snapshot.dump_sql)
        assert result.success, result
        assert sb.row_counts() == snapshot.row_counts


@requires_docker
@requires_prod_local
def test_demo_trap_reproduces_on_the_introspected_copy(snapshot):
    """The prod_local NULL statuses come along, so NOT NULL fails with 23502 in the sandbox."""
    ev = prove_migration(
        snapshot.dump_sql,
        up_sql="ALTER TABLE orders ALTER COLUMN status SET NOT NULL;",
        down_sql="ALTER TABLE orders ALTER COLUMN status DROP NOT NULL;",
        postconditions=[Postcondition(name="no nulls", sql="SELECT count(*) = 0 FROM orders WHERE status IS NULL")],
        settings=SANDBOX_SETTINGS,
    )
    assert ev.failed_step == "up"
    assert ev.up_result.sqlstate == "23502"


@requires_docker
@requires_prod_local
def test_no_dumper_containers_left_behind(snapshot):
    leftovers = docker.from_env().containers.list(all=True, filters={"label": f"{SANDBOX_LABEL}=1"})
    assert leftovers == []


@requires_docker
@requires_prod_local
def test_introspect_node_builds_snapshot_with_blind_spots(monkeypatch):
    settings = _host_settings()
    monkeypatch.setattr(introspect_module, "get_settings", lambda: settings)
    import psycopg

    with psycopg.connect(settings.prod_write_url.get_secret_value(), autocommit=True) as w:
        for sql in TEARDOWN:
            w.execute(sql)
        try:
            for sql in SETUP:
                w.execute(sql)
            out = introspect_module.introspect({"request": "add a column", "database_id": "prod_local"})
        finally:
            for sql in TEARDOWN:
                w.execute(sql)

    snap = out["schema_snapshot"]
    assert [t.name for t in snap.blind_spots.for_tables(["orders"]).triggers] == ["copilot_test_trg"]
    # The trigger is also in the dump, so the sandbox really runs it.
    assert "CREATE TRIGGER copilot_test_trg" in snap.dump_sql
    assert out["memory_context"] == []
