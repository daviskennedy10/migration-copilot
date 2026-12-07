"""Introspect "blind spots" (FR3; shown on the FR10 approval form).

The policy engine reads only the migration's syntax tree. Code that already
lives in the target database can still run when the migration does, and the
engine cannot see it: triggers on touched tables, user-defined functions
(including overloads that shadow allowlisted built-ins), operators backed by
functions, and custom types with their own input functions and checks. This
module lists them, read with the read-only role, so a human sees them next to
the evidence. It is kept separate from the schema text that the sandbox loads
and that the drift hash covers.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

import psycopg
from pydantic import BaseModel, Field

from copilot.policy.functions import ALLOWED_FUNCTIONS

TypeKind = Literal["base", "composite", "domain", "enum", "range", "multirange", "pseudo"]


class TriggerInfo(BaseModel):
    table: str  # schema.table
    name: str
    function: str  # schema.function
    definition: str  # pg_get_triggerdef: timing, events, FOR EACH ROW/STATEMENT, WHEN
    enabled: bool


class FunctionInfo(BaseModel):
    schema_name: str
    name: str
    arguments: str  # identity arguments, e.g. "integer, text"
    kind: Literal["function", "procedure", "aggregate", "window"]
    language: str
    security_definer: bool
    from_extension: bool
    # Same name as an allowlisted built-in: an exact-type overload can hijack calls.
    shadows_allowlisted: bool


class OperatorInfo(BaseModel):
    schema_name: str
    name: str
    left_type: str | None
    right_type: str | None
    function: str


class TypeInfo(BaseModel):
    schema_name: str
    name: str
    kind: TypeKind
    from_extension: bool


class BlindSpots(BaseModel):
    triggers: list[TriggerInfo] = Field(default_factory=list)
    functions: list[FunctionInfo] = Field(default_factory=list)
    operators: list[OperatorInfo] = Field(default_factory=list)
    types: list[TypeInfo] = Field(default_factory=list)

    def for_tables(self, tables: Iterable[str]) -> BlindSpots:
        """Triggers only for the touched tables; database-wide items are kept.

        Bare names are taken to be in public, the pinned search_path.
        """
        wanted = {t if "." in t else f"public.{t}" for t in tables}
        return self.model_copy(update={"triggers": [t for t in self.triggers if t.table in wanted]})


# Schemas that belong to Postgres itself, never the user.
_USER_SCHEMA = """n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp\\_%'"""

_TRIGGERS = f"""
    SELECT n.nspname || '.' || c.relname, t.tgname, pn.nspname || '.' || p.proname,
           pg_get_triggerdef(t.oid), t.tgenabled <> 'D'
    FROM pg_trigger t
    JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_proc p ON p.oid = t.tgfoid
    JOIN pg_namespace pn ON pn.oid = p.pronamespace
    WHERE NOT t.tgisinternal AND {_USER_SCHEMA}
    ORDER BY 1, 2"""

_FUNCTIONS = f"""
    SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid), p.prokind,
           l.lanname, p.prosecdef,
           EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                   AND d.objid = p.oid AND d.deptype = 'e')
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    JOIN pg_language l ON l.oid = p.prolang
    WHERE {_USER_SCHEMA}
    ORDER BY 1, 2, 3"""

_OPERATORS = f"""
    SELECT n.nspname, o.oprname,
           CASE WHEN o.oprleft = 0 THEN NULL ELSE format_type(o.oprleft, NULL) END,
           CASE WHEN o.oprright = 0 THEN NULL ELSE format_type(o.oprright, NULL) END,
           pn.nspname || '.' || p.proname
    FROM pg_operator o
    JOIN pg_namespace n ON n.oid = o.oprnamespace
    JOIN pg_proc p ON p.oid = o.oprcode
    JOIN pg_namespace pn ON pn.oid = p.pronamespace
    WHERE {_USER_SCHEMA}
    ORDER BY 1, 2, 3, 4"""

# Skips array types and the implicit row type of every table/view.
_TYPES = f"""
    SELECT n.nspname, t.typname, t.typtype,
           EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_type'::regclass
                   AND d.objid = t.oid AND d.deptype = 'e')
    FROM pg_type t
    JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE {_USER_SCHEMA}
      AND t.typcategory <> 'A'
      AND (t.typrelid = 0 OR (SELECT c.relkind FROM pg_class c WHERE c.oid = t.typrelid) = 'c')
    ORDER BY 1, 2"""

_PROKIND = {"f": "function", "p": "procedure", "a": "aggregate", "w": "window"}
_TYPTYPE = {"b": "base", "c": "composite", "d": "domain", "e": "enum", "r": "range",
            "m": "multirange", "p": "pseudo"}


def fetch_blind_spots(conn: psycopg.Connection) -> BlindSpots:
    """FR3: catalog reads only; call with the read-only role's connection."""
    triggers = [
        TriggerInfo(table=tbl, name=name, function=fn, definition=defn, enabled=enabled)
        for tbl, name, fn, defn, enabled in conn.execute(_TRIGGERS).fetchall()
    ]
    functions = [
        FunctionInfo(schema_name=schema, name=name, arguments=args, kind=_PROKIND[kind], language=lang,
                     security_definer=secdef, from_extension=ext, shadows_allowlisted=name in ALLOWED_FUNCTIONS)
        for schema, name, args, kind, lang, secdef, ext in conn.execute(_FUNCTIONS).fetchall()
    ]
    operators = [
        OperatorInfo(schema_name=schema, name=name, left_type=left, right_type=right, function=fn)
        for schema, name, left, right, fn in conn.execute(_OPERATORS).fetchall()
    ]
    types = [
        TypeInfo(schema_name=schema, name=name, kind=_TYPTYPE[typtype], from_extension=ext)
        for schema, name, typtype, ext in conn.execute(_TYPES).fetchall()
    ]
    return BlindSpots(triggers=triggers, functions=functions, operators=operators, types=types)
