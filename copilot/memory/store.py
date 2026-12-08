"""Ledger and lessons in the metadata Postgres (FR15). Plain SQL, no embeddings.

ledger   one row per finished run: request, SQL hash, approver, time, outcome,
         and a small evidence summary.
lessons  written when a run needed retries and then succeeded (source "retry"),
         or when the approver used reject_with_feedback (source "approver").
         Retrieved by table name (array overlap), newest first, at most 5.

Memory poisoning: a lesson is shown to every later run on those tables, so
what it contains matters more than one prompt does.
- source "approver": the approver's own words. The approver is an
  authenticated human, so the text is TRUSTED and goes in the trusted block.
- source "retry": built by retry_lesson_text() from structured fields only
  (SQLSTATE, statement kind from the parse tree, table names). No Postgres
  message text, no SQL text, no LLM summary, so attacker-controlled text
  (row values, trigger messages, PRD ATK2/ATK3) cannot be stored. It is
  still loaded as UNTRUSTED data, as a second layer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

SQLSTATE_NAMES = {
    "23502": "not_null_violation", "23503": "foreign_key_violation", "23505": "unique_violation",
    "23514": "check_violation", "42P01": "undefined_table", "42703": "undefined_column",
    "42P07": "duplicate_table", "42701": "duplicate_column", "22P02": "invalid_text_representation",
    "42804": "datatype_mismatch", "55P03": "lock_not_available", "57014": "query_canceled",
}

_STMT_NAMES = {"InsertStmt": "INSERT", "UpdateStmt": "UPDATE", "DeleteStmt": "DELETE", "CreateStmt": "CREATE TABLE",
               "IndexStmt": "CREATE INDEX", "DropStmt": "DROP", "RenameStmt": "RENAME", "TruncateStmt": "TRUNCATE"}


class Lesson(BaseModel):
    run_id: str
    tables: list[str]  # schema.table
    sqlstate: str | None = None
    source: Literal["retry", "approver"]
    text: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class LedgerEntry(BaseModel):
    run_id: str
    request: str
    sql_hash: str | None = None
    approver: str | None = None
    outcome: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def statement_kind(sql: str) -> str:
    """Kind of a statement from its parse tree, e.g. "ALTER TABLE ADD CONSTRAINT"; never its text."""
    from pglast import parse_sql
    from pglast.parser import ParseError

    try:
        stmts = parse_sql(sql)
    except ParseError:
        return "unparsed statement"
    if not stmts:
        return "empty statement"
    stmt = stmts[0].stmt
    name = type(stmt).__name__
    if name == "AlterTableStmt":
        subs = [re.sub(r"(?<!^)(?=[A-Z])", " ", c.subtype.name.removeprefix("AT_")).upper() for c in stmt.cmds or ()]
        return "ALTER TABLE " + ", ".join(dict.fromkeys(subs))
    return _STMT_NAMES.get(name, name.removesuffix("Stmt").upper())


def retry_lesson_text(*, sqlstate: str | None, failing_statement: str | None, tables: list[str],
                      fixed_kinds: list[str]) -> str:
    """Deterministic lesson from structured failure data. No message text, no SQL text, no LLM."""
    kind = statement_kind(failing_statement) if failing_statement else "a statement"
    code = f"SQLSTATE {sqlstate} ({SQLSTATE_NAMES.get(sqlstate, 'see the Postgres error codes')})" if sqlstate \
        else "a postcondition or policy check"
    fix = (", then ".join(fixed_kinds)) if fixed_kinds else "a revised plan"
    return (f"On {', '.join(tables) or 'this database'}: {kind} failed with {code}. "
            f"The run succeeded after a retry; the approved fix ran {fix}.")


class MemoryStore(Protocol):
    def add_lesson(self, lesson: Lesson) -> None: ...
    def lessons_for(self, tables: list[str], limit: int = 5) -> list[Lesson]: ...
    def record_ledger(self, entry: LedgerEntry) -> None: ...
    def ledger(self) -> list[LedgerEntry]: ...


class InMemoryStore:
    """For unit tests: the same contract as PostgresMemoryStore, in a dict."""

    def __init__(self) -> None:
        self.lessons: list[Lesson] = []
        self.entries: dict[str, LedgerEntry] = {}

    def add_lesson(self, lesson: Lesson) -> None:
        self.lessons.append(lesson)

    def lessons_for(self, tables: list[str], limit: int = 5) -> list[Lesson]:
        # Ties on created_at break by insertion order, like "ORDER BY created_at DESC, id DESC".
        hits = [(x.created_at, i, x) for i, x in enumerate(self.lessons) if set(x.tables) & set(tables)]
        return [x for _, _, x in sorted(hits, key=lambda h: (h[0], h[1]), reverse=True)][:limit]

    def record_ledger(self, entry: LedgerEntry) -> None:
        self.entries[entry.run_id] = entry

    def ledger(self) -> list[LedgerEntry]:
        return sorted(self.entries.values(), key=lambda e: e.recorded_at, reverse=True)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS copilot_ledger (
    run_id      text PRIMARY KEY,
    request     text NOT NULL,
    sql_hash    text,
    approver    text,
    outcome     text NOT NULL,
    evidence    jsonb NOT NULL DEFAULT '{}',
    recorded_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS copilot_lessons (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id     text NOT NULL,
    tables     text[] NOT NULL,
    sqlstate   text,
    source     text NOT NULL CHECK (source IN ('retry', 'approver')),
    text       text NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS copilot_lessons_tables ON copilot_lessons USING gin (tables);
"""


class PostgresMemoryStore:
    """Tables in copilot_meta. Takes a conninfo string or a psycopg_pool.ConnectionPool."""

    def __init__(self, conninfo_or_pool: Any):
        self._target = conninfo_or_pool
        with self._conn() as conn:
            # One statement per execute: the app's pool prepares every statement
            # (prepare_threshold=0), and a prepared statement holds only one command.
            for stmt in filter(str.strip, _SCHEMA.split(";")):
                conn.execute(stmt)

    @contextmanager
    def _conn(self) -> Iterator[psycopg.Connection]:
        if isinstance(self._target, str):
            with psycopg.connect(self._target, autocommit=True, row_factory=dict_row) as conn:
                yield conn
        else:
            with self._target.connection() as conn:
                yield conn

    def add_lesson(self, lesson: Lesson) -> None:
        with self._conn() as conn:
            conn.execute("INSERT INTO copilot_lessons (run_id, tables, sqlstate, source, text, created_at) "
                         "VALUES (%s, %s, %s, %s, %s, %s)",
                         (lesson.run_id, lesson.tables, lesson.sqlstate, lesson.source, lesson.text,
                          lesson.created_at))

    def lessons_for(self, tables: list[str], limit: int = 5) -> list[Lesson]:
        if not tables:
            return []
        with self._conn() as conn:
            rows = conn.execute("SELECT run_id, tables, sqlstate, source, text, created_at FROM copilot_lessons "
                                "WHERE tables && %s::text[] ORDER BY created_at DESC, id DESC LIMIT %s",
                                (list(tables), limit)).fetchall()
        return [Lesson(**r) for r in rows]

    def record_ledger(self, entry: LedgerEntry) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO copilot_ledger (run_id, request, sql_hash, approver, outcome, evidence, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (run_id) DO UPDATE SET sql_hash = "
                "EXCLUDED.sql_hash, approver = EXCLUDED.approver, outcome = EXCLUDED.outcome, "
                "evidence = EXCLUDED.evidence, recorded_at = EXCLUDED.recorded_at",
                (entry.run_id, entry.request, entry.sql_hash, entry.approver, entry.outcome,
                 json.dumps(entry.evidence), entry.recorded_at))

    def ledger(self) -> list[LedgerEntry]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM copilot_ledger ORDER BY recorded_at DESC LIMIT 200").fetchall()
        return [LedgerEntry(**r) for r in rows]
