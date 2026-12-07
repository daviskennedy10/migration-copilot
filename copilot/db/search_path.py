"""Pinned search_path for trusted code that executes migration SQL (guardrail layers 2-3).

The sandbox runner, and later the apply node (FR14), issue PIN_SEARCH_PATH_SQL
in their own wrapper, inside the migration's transaction and before it, never
as part of the migration text.

The value is "public", not "pg_catalog, public": when pg_catalog is not named,
Postgres searches it implicitly FIRST, so the effective path is
{pg_catalog, public} and an unqualified lower(text) cannot be redirected to a
same-signature function planted in public. Naming pg_catalog first would also
make it the creation schema, and every unqualified CREATE TABLE fails with
"permission denied to create pg_catalog.<name>" (verified on postgres:16).

Known gap: an exact-type overload (public.lower(varchar)) still wins over
pg_catalog.lower(text); see docs/DECISIONS.md.
"""

PINNED_SEARCH_PATH = "public"
PIN_SEARCH_PATH_SQL = f"SET LOCAL search_path = {PINNED_SEARCH_PATH}"
