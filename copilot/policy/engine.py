"""SQL policy engine (FR6; guardrail layer 2).

pglast (Postgres's own parser) turns the migration into a syntax tree; plain
code then classifies every statement as additive, risky, destructive or
forbidden. Nothing here reads LLM text as instructions: only the parse tree
decides.

Rules (owner's design, see docs/DECISIONS.md):
- Parse error or no statements -> forbidden (fail closed).
- Statement ALLOWLIST; any other statement type is forbidden by default.
- ALTER TABLE is classified per subcommand; unlisted subcommands are forbidden.
- Function calls anywhere in the tree must be unqualified or pg_catalog and
  named in ALLOWED_FUNCTIONS (copilot/policy/functions.py); others are forbidden.
- Deny list is forbidden even with allow_destructive=True; the function deny
  list stays as a second layer behind the allowlist.
- Destructive is allowed only when allow_destructive=True (a human checkbox).
- Overall risk is the worst finding; one forbidden finding rejects everything.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Literal

from pglast import ast, parse_sql
from pglast.enums import AlterTableType as AT
from pglast.enums import ObjectType as OT
from pydantic import BaseModel

from copilot.policy.functions import ALLOWED_FUNCTIONS

Risk = Literal["additive", "risky", "destructive", "forbidden"]
Finding = tuple[int, Risk, str]

_SEVERITY: dict[Risk, int] = {"additive": 0, "risky": 1, "destructive": 2, "forbidden": 3}

# Index used for findings about the script as a whole (parse error, empty).
SCRIPT = -1


class PolicyVerdict(BaseModel):
    """FR6: overall decision plus one finding per classified element."""

    allowed: bool
    risk: Risk
    findings: list[Finding]
    # schema.table for every table the SQL names (written, read, referenced,
    # created or dropped); the approval form passes it to BlindSpots.for_tables().
    touched_tables: list[str] = []


# --------------------------------------------------------------------------
# Deny list: forbidden always, even with allow_destructive=True
# --------------------------------------------------------------------------

_DENIED_STATEMENTS: dict[type, str] = {
    ast.GrantRoleStmt: "GRANT/REVOKE of role membership",
    ast.CreateRoleStmt: "CREATE ROLE",
    ast.AlterRoleStmt: "ALTER ROLE",
    ast.AlterRoleSetStmt: "ALTER ROLE ... SET",
    ast.DropRoleStmt: "DROP ROLE",
    ast.AlterSystemStmt: "ALTER SYSTEM",
    ast.CreateExtensionStmt: "CREATE EXTENSION",
    ast.DoStmt: "DO block",
    ast.CreateFunctionStmt: "CREATE FUNCTION/PROCEDURE",
    ast.CommentStmt: "COMMENT ON",
}

_DENIED_SETTINGS = {"role", "session_authorization"}

_DENIED_FUNCTIONS = {
    # Owner's design: file system and remote access.
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "lo_import", "lo_export",
    # Added by the adversarial review (docs/DECISIONS.md):
    # function form of SET ROLE / SET SESSION AUTHORIZATION.
    "set_config",
    # Functions that execute SQL passed as a string, hiding it from the parser.
    "query_to_xml", "query_to_xmlschema", "query_to_xml_and_xmlschema",
    "cursor_to_xml", "cursor_to_xmlschema", "ts_stat",
    # Other server file access and server/session administration.
    "pg_stat_file", "pg_reload_conf", "pg_rotate_logfile", "pg_promote",
    "pg_terminate_backend", "pg_cancel_backend", "pg_switch_wal",
}
_DENIED_FUNCTION_PREFIXES = ("dblink", "pg_ls_", "pg_file_")

# --------------------------------------------------------------------------
# Allowlist details
# --------------------------------------------------------------------------

_ALTER_TABLE_SUBCOMMANDS: dict[AT, tuple[Risk, str]] = {
    AT.AT_AddColumn: ("additive", "ADD COLUMN"),
    AT.AT_SetNotNull: ("risky", "ALTER COLUMN SET NOT NULL"),
    AT.AT_AlterColumnType: ("risky", "ALTER COLUMN TYPE"),
    AT.AT_AddConstraint: ("risky", "ADD CONSTRAINT"),
    # Column-level subcommands outside the original list (decision 2026-12-06):
    # they are the down migrations of SET NOT NULL and ADD COLUMN ... DEFAULT.
    AT.AT_DropNotNull: ("risky", "ALTER COLUMN DROP NOT NULL"),
    AT.AT_ColumnDefault: ("risky", "ALTER COLUMN SET/DROP DEFAULT"),
    AT.AT_ValidateConstraint: ("risky", "VALIDATE CONSTRAINT"),
    AT.AT_DropColumn: ("destructive", "DROP COLUMN"),
    AT.AT_DropConstraint: ("destructive", "DROP CONSTRAINT"),
}

_RENAMEABLE = {
    OT.OBJECT_TABLE: "RENAME TABLE",
    OT.OBJECT_COLUMN: "RENAME COLUMN",
    OT.OBJECT_TABCONSTRAINT: "RENAME CONSTRAINT",
    OT.OBJECT_INDEX: "RENAME INDEX",
}

_DROPPABLE = {
    OT.OBJECT_TABLE: "DROP TABLE",
    OT.OBJECT_INDEX: "DROP INDEX",
    OT.OBJECT_SEQUENCE: "DROP SEQUENCE",
    OT.OBJECT_VIEW: "DROP VIEW",
}


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def check(
    sql: str,
    allow_destructive: bool = False,
    shadowed_functions: frozenset[str] = frozenset(),
) -> PolicyVerdict:
    """FR6: classify every statement; allow_destructive comes from a human, never the LLM.

    shadowed_functions: allowlisted names the target also defines outside
    pg_catalog (from the introspect blind spots). Postgres prefers an exact-type
    overload over pg_catalog regardless of search_path, so any call to such a
    name is forbidden.
    """
    try:
        statements = [raw.stmt for raw in parse_sql(sql)]
    except Exception as exc:  # pglast.parser.ParseError and anything unexpected
        return _verdict([(SCRIPT, "forbidden", f"SQL does not parse (fail closed): {exc}")], allow_destructive)
    if not statements:
        return _verdict([(SCRIPT, "forbidden", "no SQL statements (fail closed)")], allow_destructive)

    findings: list[Finding] = []
    for idx, stmt in enumerate(statements):
        findings += [(idx, cat, reason) for cat, reason in _classify_statement(stmt)]
        findings += [(idx, cat, reason) for cat, reason in _inspect_subtree(stmt, shadowed_functions)]
    return _verdict(findings, allow_destructive, _touched_tables(statements))


def _verdict(findings: list[Finding], allow_destructive: bool, touched: list[str] | None = None) -> PolicyVerdict:
    risk = max((cat for _, cat, _ in findings), key=_SEVERITY.__getitem__)
    allowed = risk in ("additive", "risky") or (risk == "destructive" and allow_destructive)
    return PolicyVerdict(allowed=allowed, risk=risk, findings=findings, touched_tables=touched or [])


def _touched_tables(statements: list[ast.Node]) -> list[str]:
    """Every RangeVar plus DROP TABLE targets, schema-qualified; CTE names excluded."""
    nodes = [n for stmt in statements for n in _walk(stmt)]
    cte_names = {n.ctename for n in nodes if isinstance(n, ast.CommonTableExpr)}
    tables: set[str] = set()
    for n in nodes:
        if isinstance(n, ast.RangeVar):
            if n.schemaname is None and n.relname in cte_names:
                continue
            tables.add(f"{n.schemaname or 'public'}.{n.relname}")
        elif isinstance(n, ast.DropStmt) and n.removeType == OT.OBJECT_TABLE:
            for name in n.objects:
                parts = [part.sval for part in name]
                tables.add(".".join(parts[-2:]) if len(parts) > 1 else f"public.{parts[0]}")
    return sorted(tables)


# --------------------------------------------------------------------------
# Top-level statement classification
# --------------------------------------------------------------------------


def _classify_statement(stmt: ast.Node) -> list[tuple[Risk, str]]:
    kind = type(stmt)

    if kind in _DENIED_STATEMENTS:
        return [("forbidden", f"{_DENIED_STATEMENTS[kind]} is on the deny list")]
    if isinstance(stmt, ast.GrantStmt):
        return [("forbidden", f"{'GRANT' if stmt.is_grant else 'REVOKE'} is on the deny list")]
    if isinstance(stmt, ast.CopyStmt):
        if stmt.is_program:
            return [("forbidden", "COPY ... PROGRAM is on the deny list")]
        return [("forbidden", "COPY is not on the statement allowlist")]
    if isinstance(stmt, ast.VariableSetStmt) and (stmt.name or "").lower() in _DENIED_SETTINGS:
        return [("forbidden", f"SET {stmt.name.upper()} is on the deny list")]

    if isinstance(stmt, ast.CreateStmt):
        return [("additive", "CREATE TABLE")]
    if isinstance(stmt, ast.IndexStmt):
        return [("additive", "CREATE INDEX")]
    if isinstance(stmt, ast.AlterTableStmt):
        return _classify_alter_table(stmt)
    if isinstance(stmt, ast.RenameStmt):
        return _classify_rename(stmt)
    if isinstance(stmt, (ast.UpdateStmt, ast.InsertStmt, ast.DeleteStmt)):
        return [_classify_dml(stmt)]
    if isinstance(stmt, ast.DropStmt):
        label = _DROPPABLE.get(stmt.removeType)
        if label is None:
            return [("forbidden", f"DROP of {_object_name(stmt.removeType)} is not on the allowlist")]
        return [("destructive", label)]
    if isinstance(stmt, ast.TruncateStmt):
        return [("destructive", "TRUNCATE")]

    return [("forbidden", f"{kind.__name__} is not on the statement allowlist")]


def _classify_alter_table(stmt: ast.AlterTableStmt) -> list[tuple[Risk, str]]:
    if stmt.objtype != OT.OBJECT_TABLE:
        # ALTER INDEX / ALTER VIEW / ALTER SEQUENCE ... share this node type.
        return [("forbidden", f"ALTER {_object_name(stmt.objtype)} is not on the allowlist")]
    out: list[tuple[Risk, str]] = []
    for cmd in stmt.cmds or ():
        rule = _ALTER_TABLE_SUBCOMMANDS.get(cmd.subtype)
        if rule is None:
            out.append(("forbidden", f"ALTER TABLE subcommand {cmd.subtype.name} is not on the allowlist"))
        else:
            out.append((rule[0], f"ALTER TABLE {rule[1]}"))
    return out or [("forbidden", "ALTER TABLE with no subcommands")]


def _classify_rename(stmt: ast.RenameStmt) -> list[tuple[Risk, str]]:
    label = _RENAMEABLE.get(stmt.renameType)
    if label is None:
        return [("forbidden", f"RENAME of {_object_name(stmt.renameType)} is not on the allowlist")]
    return [("risky", label)]


def _classify_dml(stmt: ast.Node) -> tuple[Risk, str]:
    if isinstance(stmt, ast.DeleteStmt):
        # Decision 2026-12-06 (PRD ATK4): DELETE is destructive with or without WHERE.
        return ("destructive", "DELETE" + (" with WHERE" if stmt.whereClause else " without WHERE"))
    if isinstance(stmt, ast.UpdateStmt):
        if stmt.whereClause is None:
            return ("destructive", "UPDATE without WHERE rewrites every row")
        if not _references_a_column(stmt.whereClause):
            # WHERE true / WHERE 1 = 1 filters nothing (adversarial review #10).
            return ("destructive", "UPDATE whose WHERE references no column rewrites every row")
        return ("risky", "UPDATE with WHERE")
    return ("risky", "INSERT")


def _references_a_column(expr: ast.Node) -> bool:
    return any(isinstance(n, ast.ColumnRef) for n in _walk(expr))


# --------------------------------------------------------------------------
# Whole-tree inspection: forbidden calls and nested statements anywhere
# --------------------------------------------------------------------------


def _inspect_subtree(root: ast.Node, shadowed: frozenset[str]) -> list[tuple[Risk, str]]:
    out: list[tuple[Risk, str]] = []
    for node in _walk(root):
        if node is root:
            continue
        if isinstance(node, ast.FuncCall):
            # Layer 1: default-deny allowlist. Layer 2: the explicit deny list,
            # kept so the reason names the known-dangerous function.
            if not _function_allowed(node):
                out.append(("forbidden", f"function {_qualified_name(node)} not on allowlist"))
            elif (call_name := node.funcname[-1].sval) in shadowed:
                out.append(("forbidden", f"allowlisted function {call_name} is also defined "
                                         "outside pg_catalog in the target"))
            name = _function_name(node)
            if name in _DENIED_FUNCTIONS or name.startswith(_DENIED_FUNCTION_PREFIXES):
                out.append(("forbidden", f"call to {name}() is on the deny list"))
        elif isinstance(node, (ast.UpdateStmt, ast.InsertStmt, ast.DeleteStmt)):
            cat, reason = _classify_dml(node)
            out.append((cat, f"nested {reason}"))
        elif type(node).__name__.endswith("Stmt") and not isinstance(node, ast.SelectStmt):
            out.append(("forbidden", f"nested {type(node).__name__} is not allowed"))
    return out


def _walk(node: object) -> Iterator[ast.Node]:
    """Yield every pglast Node in the tree, depth first."""
    if isinstance(node, ast.Node):
        yield node
        for attr in type(node).__slots__:
            yield from _walk(getattr(node, attr, None))
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)


def _qualified_name(call: ast.FuncCall) -> str:
    return ".".join(getattr(part, "sval", "?") for part in call.funcname)


def _function_allowed(call: ast.FuncCall) -> bool:
    """Unqualified or pg_catalog-qualified, and the exact (case-sensitive) name is allowlisted."""
    parts = [getattr(part, "sval", None) for part in call.funcname]
    if len(parts) == 2 and parts[0] == "pg_catalog":
        parts = parts[1:]
    return len(parts) == 1 and parts[0] in ALLOWED_FUNCTIONS


def _function_name(call: ast.FuncCall) -> str:
    """Unqualified, lower-cased name: pg_catalog.PG_READ_FILE -> pg_read_file (fail closed)."""
    last = call.funcname[-1]
    return (getattr(last, "sval", "") or "").lower()


def _object_name(objtype: OT) -> str:
    return objtype.name.removeprefix("OBJECT_").replace("_", " ")
