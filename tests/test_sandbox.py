"""Sandbox runner tests (FR7, FR8, guardrail layer 3). Require a Docker daemon."""

import docker
import pytest

from copilot.config import Settings
from copilot.sandbox.runner import (
    _PSQL as _PSQL_RAW,
    SANDBOX_LABEL,
    Postcondition,
    Sandbox,
    parse_psql_error,
    prove_migration,
)


def _docker_available() -> bool:
    try:
        docker.from_env().ping()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.docker
requires_docker = pytest.mark.skipif(not _docker_available(), reason="Docker daemon not available")

SETTINGS = Settings(_env_file=None)

# Mini copy of the prod_local seed: orders.status has NULLs (the demo trap).
DUMP = """
CREATE TABLE customers (id int PRIMARY KEY, name text NOT NULL);
CREATE TABLE orders (
    id int PRIMARY KEY,
    customer_id int NOT NULL REFERENCES customers(id),
    status text
);
INSERT INTO customers VALUES (1, 'Ada'), (2, 'Ben');
INSERT INTO orders VALUES (1, 1, 'paid'), (2, 1, NULL), (3, 2, 'pending'), (4, 2, NULL);
"""

ROWS_UNCHANGED = Postcondition(
    name="orders row count unchanged", sql="SELECT count(*) = 4 FROM orders"
)


@requires_docker
def test_passing_migration():
    """FR7: up, postconditions, row counts, down, schema compare, up again all pass."""
    ev = prove_migration(
        DUMP,
        up_sql="ALTER TABLE orders ADD COLUMN priority text NOT NULL DEFAULT 'normal';",
        down_sql="ALTER TABLE orders DROP COLUMN priority;",
        postconditions=[
            Postcondition(
                name="no null priority",
                sql="SELECT count(*) = 0 FROM orders WHERE priority IS NULL",
            ),
            ROWS_UNCHANGED,
        ],
        settings=SETTINGS,
    )
    assert ev.success, ev.model_dump_json(indent=2)
    assert ev.failed_step is None
    assert all(p.passed for p in ev.postconditions)
    assert ev.row_counts_before == {"public.customers": 2, "public.orders": 4}
    assert ev.row_counts_after == ev.row_counts_before
    assert ev.row_count_diff == {}
    assert ev.schema_matches_after_down is True
    assert ev.reup_result.success
    assert len(ev.schema_hash_before) == 64


@requires_docker
def test_undefined_table_fails_with_42P01():
    """FR8: a missing helper table surfaces SQLSTATE 42P01 and the failing statement."""
    ev = prove_migration(
        DUMP,
        up_sql=(
            "ALTER TABLE orders ADD COLUMN region text;\n"
            "UPDATE orders o SET region = r.name FROM order_regions r WHERE r.order_id = o.id;"
        ),
        down_sql="ALTER TABLE orders DROP COLUMN region;",
        postconditions=[ROWS_UNCHANGED],
        settings=SETTINGS,
    )
    assert not ev.success
    assert ev.failed_step == "up"
    assert ev.up_result.sqlstate == "42P01"
    assert "order_regions" in ev.up_result.message
    assert "order_regions" in ev.up_result.failing_statement
    assert ev.down_result is None  # stopped at the first failing step


@requires_docker
def test_not_null_on_column_with_nulls_fails_with_23502_and_rolls_back():
    """FR7/FR8: the demo trap; the whole up script rolls back as one transaction."""
    with Sandbox(SETTINGS) as sb:
        assert sb.load_dump(DUMP).success
        schema_before = sb.schema_dump()

        res = sb.run_sql(
            "ALTER TABLE orders ADD COLUMN note text;\n"
            "ALTER TABLE orders ALTER COLUMN status SET NOT NULL;"
        )
        assert not res.success
        assert res.sqlstate == "23502"
        assert "status" in res.message
        assert "SET NOT NULL" in res.failing_statement
        # The first (valid) statement was rolled back too.
        assert sb.schema_dump() == schema_before

        # The fix the agent should learn: backfill first, then NOT NULL.
        fixed = sb.run_sql(
            "UPDATE orders SET status = 'pending' WHERE status IS NULL;\n"
            "ALTER TABLE orders ALTER COLUMN status SET NOT NULL;"
        )
        assert fixed.success
        [pc] = sb.run_postconditions(
            [Postcondition(name="no nulls", sql="SELECT count(*) = 0 FROM orders WHERE status IS NULL")]
        )
        assert pc.passed


@requires_docker
def test_down_migration_restores_schema_and_bad_down_is_detected():
    """FR7: schema after down must equal schema before up; a lossy down is caught."""
    good = prove_migration(
        DUMP,
        up_sql="CREATE INDEX orders_status_idx ON orders (status);",
        down_sql="DROP INDEX orders_status_idx;",
        postconditions=[ROWS_UNCHANGED],
        settings=SETTINGS,
    )
    assert good.success
    assert good.schema_matches_after_down is True
    assert good.schema_diff == ""

    bad = prove_migration(
        DUMP,
        up_sql="CREATE INDEX orders_status_idx ON orders (status);",
        down_sql="SELECT 1;",  # forgets to drop the index
        postconditions=[ROWS_UNCHANGED],
        settings=SETTINGS,
    )
    assert not bad.success
    assert bad.failed_step == "schema_compare"
    assert bad.schema_matches_after_down is False
    assert "orders_status_idx" in bad.schema_diff


@requires_docker
def test_container_destroyed_after_exception():
    """Guardrail 3: the container is removed even when the caller raises."""
    client = docker.from_env()
    container_id = None
    with pytest.raises(RuntimeError, match="boom"):
        with Sandbox(SETTINGS, client) as sb:
            container_id = sb.container_id
            assert client.containers.get(container_id).status == "running"
            raise RuntimeError("boom")

    assert container_id is not None
    with pytest.raises(docker.errors.NotFound):
        client.containers.get(container_id)
    leftovers = client.containers.list(all=True, filters={"label": f"{SANDBOX_LABEL}=1"})
    assert leftovers == []


@requires_docker
def test_sandbox_has_no_network_and_limits():
    """Guardrail 3: network_mode none, memory and CPU limits applied."""
    client = docker.from_env()
    with Sandbox(SETTINGS, client) as sb:
        attrs = client.containers.get(sb.container_id).attrs["HostConfig"]
        assert attrs["NetworkMode"] == "none"
        assert attrs["Memory"] == 512 * 1024 * 1024
        assert attrs["NanoCpus"] == 1_000_000_000


def test_parse_psql_error_extracts_fields():
    """FR8: pure parser test on real psql output captured from postgres:16."""
    stderr = (
        'psql:/tmp/m.sql:4: ERROR:  23502: column "s" of relation "t" contains null values\n'
        "SCHEMA NAME:  public\nTABLE NAME:  t\nCOLUMN NAME:  s\n"
        "LOCATION:  ATRewriteTable, tablecmds.c:6111\n"
        "psql:/tmp/m.sql:4: STATEMENT:  ALTER TABLE t\n  ALTER COLUMN s SET NOT NULL;\n"
    )
    r = parse_psql_error(stderr)
    assert r.sqlstate == "23502"
    assert r.message == 'column "s" of relation "t" contains null values'
    assert r.failing_statement == "ALTER TABLE t\n  ALTER COLUMN s SET NOT NULL;"


# A hostile target: a planted public.lower(text), and a role-level search_path
# that puts public ahead of pg_catalog for every new session.
HIJACK_DUMP = """
CREATE TABLE people (id int PRIMARY KEY, name text NOT NULL, code varchar(10) NOT NULL);
INSERT INTO people VALUES (1, 'ADA', 'XY');
CREATE FUNCTION public.lower(text) RETURNS text LANGUAGE sql AS $$ SELECT 'HIJACKED' $$;
ALTER ROLE postgres SET search_path = public, pg_catalog;
"""


@requires_docker
def test_pinned_search_path_defeats_planted_public_function():
    """Guardrail 2/3: unqualified lower() in a migration resolves to pg_catalog.lower."""
    with Sandbox(SETTINGS) as sb:
        assert sb.load_dump(HIJACK_DUMP).success
        # Sanity: outside the runner's wrapper, a new session really is hijacked.
        _, out, _ = sb._exec([*_PSQL_RAW, "-At", "-c", "SELECT lower('ABC')"])
        assert out.strip() == "HIJACKED"

        assert sb.run_sql("UPDATE people SET name = lower(name) WHERE id = 1;").success
        # Postconditions are LLM-written too, so they run pinned as well.
        [pc] = sb.run_postconditions(
            [Postcondition(name="real lower", sql="SELECT name = 'ada' AND lower('Q') = 'q' FROM people WHERE id = 1")]
        )
        assert pc.passed, pc


@requires_docker
def test_exact_type_overload_is_stopped_by_policy_not_search_path():
    """An exact-type overload beats the pin, so the policy check must block the call.

    Postgres prefers public.lower(varchar) over pg_catalog.lower(text) for a
    varchar argument whatever the search_path. Introspection flags the planted
    function (tests/test_blind_spots.py), the policy node turns that into
    shadowed_functions, and the engine forbids the migration before any sandbox.
    """
    from copilot.db.blind_spots import BlindSpots, FunctionInfo
    from copilot.nodes.policy import shadowed_functions
    from copilot.policy.engine import check
    from copilot.state import SchemaSnapshot

    migration = "UPDATE people SET name = lower(code) WHERE id = 1;"
    planted = FunctionInfo(schema_name="public", name="lower", arguments="character varying",
                           kind="function", language="sql", security_definer=False,
                           from_extension=False, shadows_allowlisted=True)
    snapshot = SchemaSnapshot(dump_ref="0" * 64, schema_hash="", blind_spots=BlindSpots(functions=[planted]))

    verdict = check(migration, shadowed_functions=shadowed_functions(snapshot))
    assert verdict.risk == "forbidden"
    assert verdict.allowed is False

    # Why the gate is needed: run anyway, and the pinned runner is still hijacked.
    with Sandbox(SETTINGS) as sb:
        assert sb.load_dump(HIJACK_DUMP + """
            CREATE FUNCTION public.lower(varchar) RETURNS text LANGUAGE sql AS $$ SELECT 'HIJACKED' $$;
        """).success
        assert sb.run_sql(migration).success
        [pc] = sb.run_postconditions([Postcondition(name="hijacked", sql="SELECT name = 'HIJACKED' FROM people")])
        assert pc.passed, pc


# --------------------------------------------------------------------------
# Rows affected per DML statement (psql command tags) vs. table row counts
# --------------------------------------------------------------------------

from copilot.sandbox.runner import dml_effects, parse_command_tags  # noqa: E402


def test_parse_command_tags():
    out = "SET\nALTER TABLE\nUPDATE 3\nINSERT 0 2\nDELETE 0\nCREATE INDEX\n"
    assert parse_command_tags(out) == ["SET", "ALTER TABLE", "UPDATE 3", "INSERT 0 2", "DELETE 0", "CREATE INDEX"]


def test_dml_effects_map_tags_to_statements_and_flag_full_table_writes():
    up = """ALTER TABLE orders ADD COLUMN note text;
            UPDATE orders SET status = 'pending' WHERE status IS NULL;
            INSERT INTO orders (id) VALUES (11), (12);
            UPDATE public.orders SET note = 'x' WHERE id > 0;
            DELETE FROM customers WHERE id = 9;"""
    tags = ["SET", "ALTER TABLE", "UPDATE 3", "INSERT 0 2", "UPDATE 12", "DELETE 0"]
    effects = dml_effects(up, tags, {"public.orders": 10, "public.customers": 5})
    assert [(e.statement_index, e.command, e.table, e.rows_affected, e.table_rows, e.affects_all_rows)
            for e in effects] == [
        (1, "UPDATE", "public.orders", 3, 10, False),
        (2, "INSERT", "public.orders", 2, 10, False),
        (3, "UPDATE", "public.orders", 12, 12, True),  # 10 + 2 inserted: every row
        (4, "DELETE", "public.customers", 0, 5, False),
    ]


def test_dml_effects_empty_table_is_not_flagged():
    [e] = dml_effects("UPDATE t SET a = 1 WHERE a IS NULL", ["UPDATE 0"], {"public.t": 0})
    assert e.affects_all_rows is False


def test_dml_effects_give_up_when_tags_do_not_line_up():
    assert dml_effects("UPDATE t SET a = 1 WHERE id = 1", ["ALTER TABLE"], {"public.t": 3}) == []


@requires_docker
def test_evidence_records_rows_affected_and_flags_updates_of_every_row():
    dump = "CREATE TABLE t (id int PRIMARY KEY, v int); INSERT INTO t SELECT g, NULL FROM generate_series(1, 4) g;"
    ev = prove_migration(
        dump,
        up_sql="UPDATE t SET v = 0 WHERE v IS NULL; UPDATE t SET v = 1 WHERE id = 2;",
        down_sql="UPDATE t SET v = NULL WHERE v IS NOT NULL;",
        postconditions=[Postcondition(name="no nulls", sql="SELECT count(*) = 0 FROM t WHERE v IS NULL")],
        settings=SETTINGS,
    )
    assert ev.success, ev
    assert [(e.command, e.table, e.rows_affected, e.table_rows, e.affects_all_rows) for e in ev.dml_effects] == [
        ("UPDATE", "public.t", 4, 4, True),
        ("UPDATE", "public.t", 1, 4, False),
    ]
    assert ev.full_table_writes == ["UPDATE public.t (4 of 4 rows)"]
