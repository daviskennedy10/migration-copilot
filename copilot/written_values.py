"""Values a migration writes, read from the parse tree (FR10 approval evidence).

Lists every value in INSERT ... VALUES and every UPDATE ... SET expression
that contains a literal, with the literals of that statement's WHERE clause
(which rows get the value). Computed by code from the exact up SQL, so the
approver sees invented data whether or not the plan's assumptions mention it.

Not covered: INSERT ... SELECT, and literals that arrive through functions or
defaults. Values are re-rendered from the tree by pglast (canonical spelling).
"""

from __future__ import annotations

from collections.abc import Iterator

from pglast import ast, parse_sql
from pglast.parser import ParseError
from pglast.stream import RawStream
from pydantic import BaseModel


class WrittenValue(BaseModel):
    statement_index: int
    command: str  # INSERT | UPDATE
    table: str  # schema.table
    column: str  # column name, or "#n" for a positional INSERT value
    value: str  # SQL text of the value expression
    row: int | None = None  # INSERT: 1-based row of the VALUES list
    where_literals: list[str] = []  # UPDATE: literals in the WHERE clause


def _sql(node: ast.Node) -> str:
    return RawStream()(node)


def _nodes(node: object) -> Iterator[ast.Node]:
    if isinstance(node, ast.Node):
        yield node
        for attr in type(node).__slots__:
            yield from _nodes(getattr(node, attr, None))
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _nodes(item)


def _has_literal(node: ast.Node) -> bool:
    return any(isinstance(n, ast.A_Const) for n in _nodes(node))


def _table(rel: ast.RangeVar) -> str:
    return f"{rel.schemaname or 'public'}.{rel.relname}"


def written_values(sql: str) -> list[WrittenValue]:
    try:
        statements = parse_sql(sql)
    except ParseError:
        return []
    out: list[WrittenValue] = []
    for i, raw in enumerate(statements):
        stmt = raw.stmt
        if isinstance(stmt, ast.InsertStmt) and stmt.selectStmt is not None and stmt.selectStmt.valuesLists:
            cols = [c.name for c in stmt.cols or ()]
            for r, row in enumerate(stmt.selectStmt.valuesLists, start=1):
                for c, val in enumerate(row):
                    out.append(WrittenValue(statement_index=i, command="INSERT", table=_table(stmt.relation),
                                            column=cols[c] if c < len(cols) else f"#{c + 1}",
                                            value=_sql(val), row=r))
        elif isinstance(stmt, ast.UpdateStmt):
            where = [_sql(n) for n in _nodes(stmt.whereClause) if isinstance(n, ast.A_Const)]
            for target in stmt.targetList or ():
                if target.val is not None and _has_literal(target.val):
                    out.append(WrittenValue(statement_index=i, command="UPDATE", table=_table(stmt.relation),
                                            column=target.name, value=_sql(target.val), where_literals=where))
    return out
