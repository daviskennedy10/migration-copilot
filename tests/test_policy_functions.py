"""Function allowlist tests (FR6; guardrail layer 2): default deny for function calls."""

import pytest

from copilot.policy.engine import check
from copilot.policy.functions import ALLOWED_FUNCTIONS

# One representative, valid call per allowed function.
CALLS = {
    "now": "now()",
    "gen_random_uuid": "gen_random_uuid()::text",
    "lower": "lower(note)",
    "upper": "upper(note)",
    "trim": "trim(note)",
    "btrim": "btrim(note)",
    "ltrim": "trim(leading ' ' from note)",
    "rtrim": "trim(trailing ' ' from note)",
    "length": "length(note)::text",
    "substring": "substring(note from 1 for 3)",
    "concat": "concat(note, '!')",
    "nullif": "nullif(note, '')",
    "abs": "abs(total)::text",
    "round": "round(total, 2)::text",
    "ceil": "ceil(total)::text",
    "floor": "floor(total)::text",
    "to_char": "to_char(created_at, 'YYYY')",
    "date_trunc": "date_trunc('day', created_at)::text",
    "age": "age(created_at)::text",
    "md5": "md5(note)",
    "extract": "extract(year from created_at)::text",
    "date_part": "date_part('year', created_at)::text",
    "timezone": "(created_at AT TIME ZONE 'UTC')::text",
    "position": "position('a' in note)::text",
    "replace": "replace(note, 'a', 'b')",
    "split_part": "split_part(note, ',', 1)",
    "left": "left(note, 3)",
    "right": "right(note, 3)",
    "similar_to_escape": "CASE WHEN note SIMILAR TO 'a%' THEN 'y' END",
    "count": "(SELECT count(*) FROM orders)::text",
    "min": "(SELECT min(note) FROM orders)",
    "max": "(SELECT max(note) FROM orders)",
    "sum": "(SELECT sum(total) FROM orders)::text",
    "row_number": "(SELECT row_number() OVER () FROM orders LIMIT 1)::text",
}


def test_every_allowed_function_has_a_test_case():
    assert set(CALLS) == set(ALLOWED_FUNCTIONS)


def test_allowed_functions_is_exported_as_frozenset():
    assert isinstance(ALLOWED_FUNCTIONS, frozenset)
    assert "set_config" not in ALLOWED_FUNCTIONS


@pytest.mark.parametrize("name", sorted(CALLS))
def test_every_allowed_function_passes(name):
    v = check(f"UPDATE orders SET note = {CALLS[name]} WHERE id = 1")
    assert v.risk == "risky", v
    assert v.allowed


def test_pg_catalog_qualified_allowed_function_passes():
    v = check("UPDATE orders SET note = pg_catalog.lower(note) WHERE id = 1")
    assert v.allowed, v


@pytest.mark.parametrize(
    "sql, name",
    [
        ("UPDATE orders SET note = my_cleanup(note) WHERE id = 1", "my_cleanup"),
        ("UPDATE orders SET note = set_config('role', 'postgres', false) WHERE id = 1", "set_config"),
        ("UPDATE orders SET note = public.lower(note) WHERE id = 1", "public.lower"),
        ("UPDATE orders SET note = evil.now() WHERE id = 1", "evil.now"),
        ("UPDATE orders SET note = db.pg_catalog.lower(note) WHERE id = 1", "db.pg_catalog.lower"),
        # Quoted identifiers are case-sensitive in Postgres: "LOWER" is not lower.
        ('UPDATE orders SET note = "LOWER"(note) WHERE id = 1', "LOWER"),
        ("UPDATE orders SET note = pg_sleep(1)::text WHERE id = 1", "pg_sleep"),
    ],
)
def test_function_not_on_allowlist_is_forbidden(sql, name):
    v = check(sql, allow_destructive=True)
    assert v.risk == "forbidden", v
    assert v.allowed is False
    assert any(reason == f"function {name} not on allowlist" for _, _, reason in v.findings), v.findings


@pytest.mark.parametrize(
    "place, sql",
    [
        ("DEFAULT", "CREATE TABLE t (id int, note text DEFAULT my_fn())"),
        ("ADD COLUMN DEFAULT", "ALTER TABLE orders ADD COLUMN note2 text DEFAULT my_fn()"),
        ("SET DEFAULT", "ALTER TABLE orders ALTER COLUMN note SET DEFAULT my_fn()"),
        ("CHECK", "ALTER TABLE orders ADD CONSTRAINT c CHECK (my_fn(note))"),
        ("CREATE TABLE CHECK", "CREATE TABLE t (id int CHECK (my_fn(id)))"),
        ("generated column", "CREATE TABLE t (id int, g int GENERATED ALWAYS AS (my_fn(id)) STORED)"),
        ("index expression", "CREATE INDEX i ON orders ((my_fn(note)))"),
        ("partial index WHERE", "CREATE INDEX i ON orders (note) WHERE my_fn(note)"),
        ("UPDATE SET", "UPDATE orders SET note = my_fn(note) WHERE id = 1"),
        ("UPDATE WHERE", "UPDATE orders SET note = 'x' WHERE my_fn(id)"),
        ("DELETE WHERE", "DELETE FROM orders WHERE my_fn(id)"),
        ("INSERT VALUES", "INSERT INTO orders (note) VALUES (my_fn())"),
        ("ALTER TYPE USING", "ALTER TABLE orders ALTER COLUMN note TYPE int USING my_fn(note)"),
    ],
)
def test_allowlist_applies_everywhere_in_the_tree(place, sql):
    v = check(sql, allow_destructive=True)
    assert v.risk == "forbidden", (place, v)
    assert any(reason == "function my_fn not on allowlist" for _, _, reason in v.findings), (place, v.findings)


def test_allowed_function_in_those_places_still_passes():
    sql = """
        CREATE TABLE t (id int, note text DEFAULT lower('X') CHECK (length(note) < 100),
                        n int GENERATED ALWAYS AS (abs(id)) STORED);
        CREATE INDEX t_note_idx ON t (lower(note)) WHERE length(note) > 0;
        UPDATE t SET note = upper(note) WHERE length(note) > 3;
    """
    v = check(sql)
    assert v.allowed, v
    assert v.risk == "risky"


def test_blocklist_still_fires_as_second_layer():
    v = check("SELECT 1 FROM orders WHERE pg_read_file('/etc/passwd') IS NOT NULL")
    reasons = [r for _, _, r in v.findings]
    assert "function pg_read_file not on allowlist" in reasons
    assert any("pg_read_file() is on the deny list" in r for r in reasons)


# --------------------------------------------------------------------------
# Shadowed allowlisted functions (overload hijack, docs/DECISIONS.md)
# --------------------------------------------------------------------------

SHADOW_REASON = "allowlisted function lower is also defined outside pg_catalog in the target"


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE orders SET note = lower(note) WHERE id = 1",
        "UPDATE orders SET note = pg_catalog.lower(note) WHERE id = 1",
        "CREATE INDEX i ON orders (lower(note))",
        "UPDATE orders SET note = 'x' WHERE lower(note) = 'a'",
    ],
)
def test_call_to_shadowed_allowlisted_function_is_forbidden(sql):
    v = check(sql, allow_destructive=True, shadowed_functions=frozenset({"lower"}))
    assert v.risk == "forbidden", v
    assert v.allowed is False
    assert SHADOW_REASON in [r for _, _, r in v.findings]


def test_shadowing_only_affects_the_shadowed_name():
    sql = "UPDATE orders SET note = upper(note) WHERE id = 1"
    assert check(sql, shadowed_functions=frozenset({"lower"})).allowed
    assert check("UPDATE orders SET note = lower(note) WHERE id = 1").allowed  # default: nothing shadowed
