"""Introspect "blind spots" tests (FR3; FR10 approval form input).

Runs against the Compose prod_local service on 127.0.0.1:5433. Objects are
created as copilot_writer and always dropped; the snapshot is read with the
read-only role, as FR3 requires.
"""

import psycopg
import pytest

from copilot.config import get_settings
from copilot.db.blind_spots import BlindSpots, fetch_blind_spots
from copilot.state import SchemaSnapshot

pytestmark = pytest.mark.prod_local


def _host_url(url: str) -> str:
    """The .env URLs use the Compose hostname; tests run on the host."""
    return url.replace("@prod_local:5432/", "@127.0.0.1:5433/")


def _connect(secret) -> psycopg.Connection:
    return psycopg.connect(_host_url(secret.get_secret_value()), connect_timeout=3, autocommit=True)


def _prod_local_available() -> bool:
    try:
        with _connect(get_settings().prod_readonly_url):
            return True
    except Exception:
        return False


requires_prod_local = pytest.mark.skipif(not _prod_local_available(), reason="prod_local not reachable on :5433")

SETUP = [
    "CREATE FUNCTION public.copilot_test_audit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$",
    "CREATE TRIGGER copilot_test_trg BEFORE UPDATE ON public.orders "
    "FOR EACH ROW EXECUTE FUNCTION public.copilot_test_audit()",
    "CREATE TYPE public.copilot_test_mood AS ENUM ('ok', 'sad')",
    "CREATE FUNCTION public.copilot_test_eq(text, text) RETURNS boolean LANGUAGE sql AS $$ SELECT $1 = $2 $$",
    "CREATE OPERATOR public.#~# (LEFTARG = text, RIGHTARG = text, FUNCTION = public.copilot_test_eq)",
    # Same name as an allowlisted built-in: must be flagged.
    "CREATE FUNCTION public.lower(integer) RETURNS text LANGUAGE sql AS $$ SELECT 'x' $$",
]
TEARDOWN = [
    "DROP TRIGGER IF EXISTS copilot_test_trg ON public.orders",
    "DROP FUNCTION IF EXISTS public.copilot_test_audit()",
    "DROP OPERATOR IF EXISTS public.#~# (text, text)",
    "DROP FUNCTION IF EXISTS public.copilot_test_eq(text, text)",
    "DROP TYPE IF EXISTS public.copilot_test_mood",
    "DROP FUNCTION IF EXISTS public.lower(integer)",
]


@pytest.fixture
def blind_spots() -> BlindSpots:
    settings = get_settings()
    with _connect(settings.prod_write_url) as writer:
        for sql in TEARDOWN:  # leftovers from an interrupted run
            writer.execute(sql)
        try:
            for sql in SETUP:
                writer.execute(sql)
            with _connect(settings.prod_readonly_url) as ro:
                assert ro.execute("SELECT current_user").fetchone()[0] == "copilot_readonly"
                yield fetch_blind_spots(ro)
        finally:
            for sql in TEARDOWN:
                writer.execute(sql)


@requires_prod_local
def test_trigger_reported_with_its_table(blind_spots):
    [trg] = [t for t in blind_spots.triggers if t.name == "copilot_test_trg"]
    assert trg.table == "public.orders"
    assert trg.function == "public.copilot_test_audit"
    assert "BEFORE UPDATE" in trg.definition
    assert trg.enabled is True


@requires_prod_local
@pytest.mark.parametrize("touched", [["orders"], ["public.orders"], ["customers", "orders"]])
def test_for_tables_keeps_triggers_on_touched_tables(blind_spots, touched):
    view = blind_spots.for_tables(touched)
    assert any(t.name == "copilot_test_trg" for t in view.triggers)
    # Database-wide blind spots are always shown.
    assert view.functions == blind_spots.functions
    assert view.operators == blind_spots.operators
    assert view.types == blind_spots.types


@requires_prod_local
def test_for_tables_drops_triggers_on_untouched_tables(blind_spots):
    assert not any(t.name == "copilot_test_trg" for t in blind_spots.for_tables(["customers"]).triggers)


@requires_prod_local
def test_functions_operators_and_types_reported(blind_spots):
    funcs = {(f.schema_name, f.name, f.arguments): f for f in blind_spots.functions}
    assert ("public", "copilot_test_audit", "") in funcs
    assert funcs[("public", "copilot_test_audit", "")].shadows_allowlisted is False
    assert funcs[("public", "lower", "integer")].shadows_allowlisted is True

    [op] = [o for o in blind_spots.operators if o.name == "#~#"]
    assert (op.schema_name, op.left_type, op.right_type) == ("public", "text", "text")
    assert op.function == "public.copilot_test_eq"

    types = {(t.schema_name, t.name): t.kind for t in blind_spots.types}
    assert types[("public", "copilot_test_mood")] == "enum"
    # Table row types and array types are noise, not blind spots.
    assert ("public", "orders") not in types
    assert not any(name.startswith("_") for _, name in types)


@requires_prod_local
def test_no_system_objects_or_internal_fk_triggers(blind_spots):
    assert all(f.schema_name not in ("pg_catalog", "information_schema") for f in blind_spots.functions)
    # orders.customer_id has a FK, which Postgres implements with internal triggers.
    assert [t.name for t in blind_spots.triggers] == ["copilot_test_trg"]


def test_blind_spots_are_separate_from_schema_text():
    snap = SchemaSnapshot(dump_ref="0" * 64, schema_sql="CREATE TABLE t (id int);", schema_hash="x")
    assert snap.blind_spots == BlindSpots()
    assert "blind_spots" in snap.model_dump()
    assert "TRIGGER" not in snap.schema_sql
