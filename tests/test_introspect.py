"""Introspect node tests (FR3, FR7 input). Need Docker and prod_local on 127.0.0.1:5433."""

import docker
import pytest

from copilot.artifacts import ArtifactStore, sha256_text
from copilot.db.blind_spots import BlindSpots
from copilot.deps import Deps
from copilot.memory.store import InMemoryStore
from copilot.db.introspect import take_snapshot
from copilot.db.roles import readonly
from copilot.nodes import introspect as introspect_module
from copilot.state import SchemaSnapshot
from copilot.sandbox.runner import SANDBOX_LABEL, Postcondition, Sandbox, prove_migration
from tests.test_blind_spots import SETUP, TEARDOWN
from tests.test_roles import _host_settings, requires_prod_local
from tests.test_sandbox import SETTINGS as SANDBOX_SETTINGS
from tests.test_sandbox import requires_docker

pytestmark = [pytest.mark.prod_local, pytest.mark.docker]


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return ArtifactStore(tmp_path_factory.mktemp("artifacts"))


@pytest.fixture(scope="module")
def snapshot(store):
    return take_snapshot(_host_settings(), store=store)


@pytest.fixture(scope="module")
def dump_sql(snapshot, store):
    return snapshot.load_dump(store)


def _live_counts() -> dict[str, int]:
    with readonly(_host_settings()) as conn:
        return {
            "public.customers": conn.execute("SELECT count(*) FROM customers").fetchone()[0],
            "public.orders": conn.execute("SELECT count(*) FROM orders").fetchone()[0],
        }


@requires_docker
@requires_prod_local
def test_snapshot_has_schema_data_hash_and_counts(snapshot, dump_sql):
    assert "CREATE TABLE public.orders" in snapshot.schema_sql
    assert "COPY public.orders" not in snapshot.schema_sql  # schema text has no data
    assert "CREATE TABLE public.orders" in dump_sql
    assert "COPY public.orders" in dump_sql  # the sandbox gets the data too
    assert len(snapshot.schema_hash) == 64
    assert snapshot.row_counts == _live_counts()
    assert isinstance(snapshot.blind_spots, BlindSpots)


@requires_docker
@requires_prod_local
def test_state_holds_only_the_dump_hash(snapshot, dump_sql):
    """The dump lives in the artifact store; the checkpointed state carries its SHA256."""
    assert snapshot.dump_ref == sha256_text(dump_sql)
    assert "COPY public.orders" not in snapshot.model_dump_json()
    assert "dump_sql" not in SchemaSnapshot.model_fields


@requires_docker
@requires_prod_local
def test_snapshot_has_at_most_n_sample_rows_per_table(snapshot):
    assert set(snapshot.sample_rows) == set(snapshot.row_counts)
    assert all(len(rows) <= 5 for rows in snapshot.sample_rows.values())
    assert {"id", "status", "total"} <= set(snapshot.sample_rows["public.orders"][0])


@requires_docker
@requires_prod_local
def test_schema_hash_is_stable(snapshot):
    assert take_snapshot(_host_settings()).schema_hash == snapshot.schema_hash


@requires_docker
@requires_prod_local
def test_dump_loads_into_the_sandbox_with_identical_row_counts(snapshot, dump_sql):
    """FR7: the sandbox gets an exact copy of the target's schema and data."""
    with Sandbox(SANDBOX_SETTINGS) as sb:
        result = sb.load_dump(dump_sql)
        assert result.success, result
        assert sb.row_counts() == snapshot.row_counts


@requires_docker
@requires_prod_local
def test_demo_trap_reproduces_on_the_introspected_copy(dump_sql):
    """The prod_local NULL statuses come along, so NOT NULL fails with 23502 in the sandbox."""
    ev = prove_migration(
        dump_sql,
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
def test_introspect_node_builds_snapshot_with_blind_spots(tmp_path):
    settings = _host_settings().model_copy(update={"artifact_dir": str(tmp_path)})
    deps = Deps(settings=settings, memory=InMemoryStore())
    import psycopg

    with psycopg.connect(settings.prod_write_url.get_secret_value(), autocommit=True) as w:
        for sql in TEARDOWN:
            w.execute(sql)
        try:
            for sql in SETUP:
                w.execute(sql)
            out = introspect_module.introspect({"request": "add a column", "database_id": "prod_local"}, deps)
        finally:
            for sql in TEARDOWN:
                w.execute(sql)

    snap = out["schema_snapshot"]
    assert [t.name for t in snap.blind_spots.for_tables(["orders"]).triggers] == ["copilot_test_trg"]
    # The trigger is also in the dump, so the sandbox really runs it.
    assert "CREATE TRIGGER copilot_test_trg" in snap.load_dump(deps.store)
    assert out["memory_context"] == []


# --------------------------------------------------------------------------
# Network choice for the dump helper (no Docker needed)
# --------------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402

from copilot.db import introspect as introspect_lib  # noqa: E402


def _fake_client(networks: dict[str, dict[str, list[str]]]):
    """networks: name -> {container_name: aliases}."""
    containers = {}
    nets = {}
    for net, members in networks.items():
        nets[net] = SimpleNamespace(attrs={"Containers": {f"{net}-{n}": {} for n in members}})
        for name, aliases in members.items():
            containers[f"{net}-{name}"] = SimpleNamespace(
                name=name, attrs={"NetworkSettings": {"Networks": {net: {"Aliases": aliases}}}})
    return SimpleNamespace(networks=SimpleNamespace(get=nets.__getitem__),
                           containers=SimpleNamespace(get=containers.__getitem__))


def test_helper_joins_only_the_network_that_has_the_target(monkeypatch):
    client = _fake_client({
        "proj_default": {"proj-copilot_meta-1": ["copilot_meta"], "proj-app-1": ["app"]},
        "proj_target": {"proj-prod_local-1": ["prod_local"], "proj-app-1": ["app"]},
    })
    monkeypatch.setattr(introspect_lib, "_own_networks", lambda c: ["proj_default", "proj_target"])
    assert introspect_lib.target_networks(client, "prod_local") == ["proj_target"]
    assert introspect_lib.target_networks(client, "db.supabase.example") == []
