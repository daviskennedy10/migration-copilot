"""Disposable Postgres sandbox (FR7; guardrail layer 3: sandbox isolation).

Each Sandbox is a fresh postgres container with NO network, memory/CPU/pid
limits, a server-side statement_timeout and its data dir on tmpfs. Because it
has no network, the host never connects over TCP: every command runs through
`docker exec` (psql / pg_dump against 127.0.0.1 inside the container), which
works identically from the host and from the app container via the mounted
Docker socket. The container is always force-removed, even on exceptions.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import re
import tarfile
import time
import uuid
from typing import Any

import docker
from docker.models.containers import Container
from pydantic import BaseModel, Field

from copilot.config import Settings, get_settings
from copilot.db.search_path import PIN_SEARCH_PATH_SQL

SANDBOX_LABEL = "migration_copilot.sandbox"
_PSQL = ["psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "postgres", "-X", "-q"]
_ERROR_RE = re.compile(r"ERROR:\s+([0-9A-Z]{5}):\s+(.*)")
_DETAIL_RE = re.compile(r"^DETAIL:\s+(.*)$", re.MULTILINE)
_STATEMENT_RE = re.compile(r"STATEMENT:\s+(.*)\Z", re.DOTALL)


# --------------------------------------------------------------------------
# Result models (shared with copilot/state.py)
# --------------------------------------------------------------------------


class SandboxError(RuntimeError):
    """Infrastructure failure (container would not start, timeout, ...)."""


class Postcondition(BaseModel):
    """FR4: a query that must evaluate to true after the migration."""

    name: str
    sql: str


class SqlResult(BaseModel):
    """FR7/FR8: structured outcome of running a SQL script."""

    success: bool
    sqlstate: str | None = None
    message: str = ""
    detail: str | None = None
    failing_statement: str | None = None
    # psql command tags ("UPDATE 3"), only when run with command_tags=True.
    command_tags: list[str] = Field(default_factory=list)


class DmlEffect(BaseModel):
    """FR7: rows one DML statement of the up migration touched, vs. its table's size."""

    statement_index: int
    command: str  # INSERT | UPDATE | DELETE
    table: str  # schema.table
    rows_affected: int
    table_rows: int  # rows in the table just before this statement ran
    affects_all_rows: bool  # UPDATE/DELETE that hit 100% of a non-empty table


class PostconditionResult(BaseModel):
    """FR7: one postcondition evaluated to a boolean (error => not passed)."""

    name: str
    sql: str
    passed: bool
    sqlstate: str | None = None
    error: str | None = None


class SandboxEvidence(BaseModel):
    """FR7: everything the approver and Verify node need to see."""

    success: bool
    failed_step: str | None = None  # load|up|postconditions|down|schema_compare|reup
    load_result: SqlResult | None = None
    up_result: SqlResult | None = None
    postconditions: list[PostconditionResult] = Field(default_factory=list)
    row_counts_before: dict[str, int] = Field(default_factory=dict)
    row_counts_after: dict[str, int] = Field(default_factory=dict)
    row_count_diff: dict[str, int] = Field(default_factory=dict)
    down_result: SqlResult | None = None
    schema_matches_after_down: bool | None = None
    schema_diff: str = ""
    reup_result: SqlResult | None = None
    schema_hash_before: str = ""
    duration_s: float = 0.0
    # Rows affected per DML statement of the first up run (from psql command tags).
    dml_effects: list[DmlEffect] = Field(default_factory=list)
    # Approver flags: an UPDATE/DELETE hit every row; the migration INSERTs literal
    # VALUES (data the LLM wrote); how many assumptions the plan declared.
    touches_all_rows: bool = False
    # What the up migration changes in the schema: unified diff before -> after up.
    schema_change: str = ""
    inserts_literal_data: bool = False
    assumptions_count: int = 0

    @property
    def full_table_writes(self) -> list[str]:
        """UPDATE/DELETE statements that touched every row of their table: flagged for the approver."""
        return [f"{e.command} {e.table} ({e.rows_affected} of {e.table_rows} rows)"
                for e in self.dml_effects if e.affects_all_rows]


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------


def parse_psql_error(stderr: str) -> SqlResult:
    """FR8: turn psql VERBOSITY=verbose + --echo-errors stderr into fields."""
    err = _ERROR_RE.search(stderr)
    if not err:
        return SqlResult(success=False, message=stderr.strip() or "psql failed")
    detail = _DETAIL_RE.search(stderr)
    stmt = _STATEMENT_RE.search(stderr)
    return SqlResult(
        success=False,
        sqlstate=err.group(1),
        message=err.group(2).strip(),
        detail=detail.group(1).strip() if detail else None,
        failing_statement=stmt.group(1).strip() if stmt else None,
    )


def normalize_schema(dump: str) -> str:
    """FR7/FR13: drop comments, SET lines and pg_dump's random \\restrict keys."""
    keep = []
    for line in dump.splitlines():
        s = line.strip()
        if not s or s.startswith("--") or s.startswith("SET "):
            continue
        if s.startswith(("\\restrict", "\\unrestrict", "SELECT pg_catalog.set_config")):
            continue
        keep.append(line.rstrip())
    return "\n".join(keep) + "\n"


def schema_hash(normalized_schema: str) -> str:
    """FR13: SHA256 of the normalized schema, reused by the drift check."""
    return hashlib.sha256(normalized_schema.encode()).hexdigest()


def diff_counts(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    """FR7: per-table row count change (after - before); only non-zero entries."""
    tables = set(before) | set(after)
    return {t: after.get(t, 0) - before.get(t, 0) for t in sorted(tables) if after.get(t, 0) != before.get(t, 0)}


_TAG_RE = re.compile(r"^(INSERT \d+ (\d+)|UPDATE (\d+)|DELETE (\d+))$")
_DML_NODES = {"InsertStmt": "INSERT", "UpdateStmt": "UPDATE", "DeleteStmt": "DELETE"}


def parse_command_tags(stdout: str) -> list[str]:
    """psql prints one command tag per statement on stdout when not run with -q."""
    return [line.strip() for line in stdout.splitlines() if line.strip()]


def dml_effects(up_sql: str, tags: list[str], counts_before: dict[str, int]) -> list[DmlEffect]:
    """FR7: pair DML statements with their "UPDATE n" tags and compare n with the table size.

    Pairing is by order among DML statements only; if the counts or commands do
    not line up, return [] rather than guess. Table sizes are tracked through
    the script, so an UPDATE after an INSERT is compared with the grown table.
    """
    from pglast import parse_sql
    from pglast.parser import ParseError

    try:
        parsed = parse_sql(up_sql)
    except ParseError:
        return []
    statements = []
    for i, raw in enumerate(parsed):
        command = _DML_NODES.get(type(raw.stmt).__name__)
        if command:
            rel = raw.stmt.relation
            statements.append((i, command, f"{rel.schemaname or 'public'}.{rel.relname}"))
    dml_tags = []
    for tag in tags:
        m = _TAG_RE.match(tag)
        if m:
            dml_tags.append((tag.split()[0], int(m.group(2) or m.group(3) or m.group(4))))
    if len(statements) != len(dml_tags) or any(s[1] != t[0] for s, t in zip(statements, dml_tags, strict=False)):
        return []
    counts = dict(counts_before)
    effects = []
    for (index, command, table), (_, n) in zip(statements, dml_tags, strict=True):
        size = counts.get(table, 0)
        effects.append(DmlEffect(statement_index=index, command=command, table=table, rows_affected=n,
                                 table_rows=size,
                                 affects_all_rows=command != "INSERT" and size > 0 and n >= size))
        counts[table] = size + n if command == "INSERT" else size - n if command == "DELETE" else size
    return effects


def inserts_literal_data(sql: str) -> bool:
    """True if any INSERT in the script takes its rows from a VALUES list."""
    from pglast import parse_sql
    from pglast.parser import ParseError

    try:
        parsed = parse_sql(sql)
    except ParseError:
        return False
    for raw in parsed:
        stmt = raw.stmt
        if type(stmt).__name__ == "InsertStmt" and stmt.selectStmt is not None \
                and getattr(stmt.selectStmt, "valuesLists", None):
            return True
    return False


def _tar_one(name: str, content: str) -> bytes:
    data = content.encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name=name)
        info.size = len(data)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# --------------------------------------------------------------------------
# Container lifecycle
# --------------------------------------------------------------------------


class Sandbox:
    """FR7: context manager owning one disposable postgres container."""

    def __init__(self, settings: Settings | None = None, client: docker.DockerClient | None = None):
        self.settings = settings or get_settings()
        self.client = client or docker.from_env()
        self.container: Container | None = None

    @property
    def container_id(self) -> str | None:
        return self.container.id if self.container else None

    def __enter__(self) -> Sandbox:
        try:
            self._start()
            self._wait_ready()
        except BaseException:
            self.destroy()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.destroy()

    def _start(self) -> None:
        """Guardrail 3: no network, memory/CPU/pid limits, statement_timeout."""
        s = self.settings
        self.container = self.client.containers.run(
            s.sandbox_image,
            command=[
                "postgres",
                "-c", f"statement_timeout={s.sandbox_statement_timeout_ms}",
                "-c", "fsync=off",
                "-c", "synchronous_commit=off",
                "-c", "full_page_writes=off",
            ],
            name=f"copilot-sandbox-{uuid.uuid4().hex[:10]}",
            detach=True,
            network_mode="none",
            mem_limit=s.sandbox_mem_limit,
            nano_cpus=int(s.sandbox_cpus * 1e9),
            pids_limit=256,
            security_opt=["no-new-privileges"],
            tmpfs={"/var/lib/postgresql/data": "rw"},
            # Trust auth is safe here: the container has no network interface
            # other than loopback and is destroyed after one run.
            environment={"POSTGRES_HOST_AUTH_METHOD": "trust"},
            labels={SANDBOX_LABEL: "1"},
        )

    def _wait_ready(self) -> None:
        """FR7: TCP readiness on 127.0.0.1 only happens after initdb finishes."""
        deadline = time.monotonic() + self.settings.sandbox_ready_timeout_s
        while time.monotonic() < deadline:
            code, _, _ = self._exec(["pg_isready", "-h", "127.0.0.1", "-q"])
            if code == 0:
                return
            self.container.reload()
            if self.container.status == "exited":
                raise SandboxError(f"sandbox exited during startup: {self.container.logs()[-2000:]!r}")
            time.sleep(0.5)
        raise SandboxError("sandbox did not become ready in time")

    def destroy(self) -> None:
        """Guardrail 3: always remove the container; safe to call twice."""
        if self.container is None:
            return
        try:
            self.container.remove(force=True, v=True)
        except docker.errors.NotFound:
            pass
        finally:
            self.container = None

    # ----------------------------------------------------------------------
    # Low-level exec
    # ----------------------------------------------------------------------

    def _exec(self, cmd: list[str]) -> tuple[int, str, str]:
        if self.container is None:
            raise SandboxError("sandbox is not running")
        res = self.container.exec_run(
            cmd, user="postgres", demux=True, environment={"PGOPTIONS": "-c client_min_messages=warning"}
        )
        out, err = res.output if res.output else (b"", b"")
        return res.exit_code, (out or b"").decode(errors="replace"), (err or b"").decode(errors="replace")

    def _put_file(self, name: str, content: str) -> str:
        self.container.put_archive("/tmp", _tar_one(name, content))
        return f"/tmp/{name}"

    def _query(self, sql: str) -> tuple[int, str, str]:
        """One transaction: pin search_path (trusted wrapper), then the query."""
        return self._exec([*_PSQL, "-At", "--single-transaction", "-v", "ON_ERROR_STOP=1",
                           "-v", "VERBOSITY=verbose", "-c", PIN_SEARCH_PATH_SQL, "-c", sql])

    # ----------------------------------------------------------------------
    # Public operations
    # ----------------------------------------------------------------------

    def run_sql(self, sql: str, *, command_tags: bool = False) -> SqlResult:
        """FR7/FR8: run a script in ONE transaction; stop and roll back on first error.

        The runner, not the migration, pins search_path first: psql wraps the -c
        and the -f in the same BEGIN/COMMIT, so SET LOCAL covers the whole script.
        With command_tags, psql runs without -q so each statement prints its tag.
        """
        path = self._put_file(f"script_{uuid.uuid4().hex[:8]}.sql", sql)
        psql = [a for a in _PSQL if a != "-q"] if command_tags else _PSQL
        code, out, err = self._exec(
            [*psql, "--single-transaction", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
             "--echo-errors", "-c", PIN_SEARCH_PATH_SQL, "-f", path]
        )
        if code != 0:
            return parse_psql_error(err)
        return SqlResult(success=True, command_tags=parse_command_tags(out) if command_tags else [])

    def load_dump(self, dump_sql: str) -> SqlResult:
        """FR7: load the schema dump plus data copied from the target."""
        return self.run_sql(dump_sql)

    def run_postconditions(self, postconditions: list[Postcondition]) -> list[PostconditionResult]:
        """FR7: evaluate each postcondition as a boolean; errors count as failed."""
        results = []
        for pc in postconditions:
            body = pc.sql.strip().rstrip(";")
            code, out, err = self._query(f"SELECT COALESCE(({body})::boolean, false)")
            if code != 0:
                parsed = parse_psql_error(err)
                results.append(PostconditionResult(name=pc.name, sql=pc.sql, passed=False,
                                                   sqlstate=parsed.sqlstate, error=parsed.message))
            else:
                results.append(PostconditionResult(name=pc.name, sql=pc.sql, passed=out.strip() == "t"))
        return results

    def row_counts(self) -> dict[str, int]:
        """FR7: exact count(*) for every user table, keyed schema.table."""
        sql = """
            SELECT n.nspname || '.' || c.relname,
                   (xpath('/row/c/text()', query_to_xml(
                       format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname),
                       false, true, '')))[1]::text::bigint
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p')
              AND n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND n.nspname NOT LIKE 'pg_toast%'
            ORDER BY 1"""
        code, out, err = self._query(sql)
        if code != 0:
            raise SandboxError(f"row count query failed: {err.strip()}")
        counts = {}
        for line in out.strip().splitlines():
            table, _, n = line.partition("|")
            counts[table] = int(n)
        return counts

    def schema_dump(self) -> str:
        """FR7/FR13: normalized schema-only dump (no owners, no privileges)."""
        code, out, err = self._exec(
            ["pg_dump", "-h", "127.0.0.1", "-U", "postgres", "-d", "postgres",
             "--schema-only", "--no-owner", "--no-privileges"]
        )
        if code != 0:
            raise SandboxError(f"pg_dump failed: {err.strip()}")
        return normalize_schema(out)


# --------------------------------------------------------------------------
# The full FR7 proof sequence
# --------------------------------------------------------------------------


def prove_migration(
    dump_sql: str,
    up_sql: str,
    down_sql: str,
    postconditions: list[Postcondition],
    settings: Settings | None = None,
    client: docker.DockerClient | None = None,
) -> SandboxEvidence:
    """FR7: load, up, postconditions, row count diff, down, schema compare, up again.

    Stops at the first failing step and records which one; the container is
    destroyed on every path (context manager).
    """
    started = time.monotonic()
    ev = SandboxEvidence(success=False, inserts_literal_data=inserts_literal_data(up_sql))
    with Sandbox(settings, client) as sb:
        _run_steps(sb, ev, dump_sql, up_sql, down_sql, postconditions)
    ev.duration_s = round(time.monotonic() - started, 2)
    return ev


def _run_steps(sb: Sandbox, ev: SandboxEvidence, dump_sql: str, up_sql: str,
               down_sql: str, postconditions: list[Postcondition]) -> None:
    """FR7: each step either passes or sets failed_step and returns."""
    ev.load_result = sb.load_dump(dump_sql)
    if not ev.load_result.success:
        ev.failed_step = "load"
        return
    schema_before = sb.schema_dump()
    ev.schema_hash_before = schema_hash(schema_before)
    ev.row_counts_before = sb.row_counts()

    ev.up_result = sb.run_sql(up_sql, command_tags=True)
    if not ev.up_result.success:
        ev.failed_step = "up"
        return
    ev.dml_effects = dml_effects(up_sql, ev.up_result.command_tags, ev.row_counts_before)
    ev.touches_all_rows = any(e.affects_all_rows for e in ev.dml_effects)
    ev.schema_change = "".join(difflib.unified_diff(
        schema_before.splitlines(keepends=True), sb.schema_dump().splitlines(keepends=True),
        fromfile="schema_before", tofile="schema_after_up"))
    ev.postconditions = sb.run_postconditions(postconditions)
    ev.row_counts_after = sb.row_counts()
    ev.row_count_diff = diff_counts(ev.row_counts_before, ev.row_counts_after)
    if not all(p.passed for p in ev.postconditions):
        ev.failed_step = "postconditions"
        return

    ev.down_result = sb.run_sql(down_sql)
    if not ev.down_result.success:
        ev.failed_step = "down"
        return
    schema_after_down = sb.schema_dump()
    ev.schema_matches_after_down = schema_after_down == schema_before
    if not ev.schema_matches_after_down:
        ev.schema_diff = "".join(difflib.unified_diff(
            schema_before.splitlines(keepends=True), schema_after_down.splitlines(keepends=True),
            fromfile="before_up", tofile="after_down"))
        ev.failed_step = "schema_compare"
        return

    ev.reup_result = sb.run_sql(up_sql)
    if not ev.reup_result.success:
        ev.failed_step = "reup"
        return
    ev.success = True
