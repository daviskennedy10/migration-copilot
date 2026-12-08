"""Run service for the web app (FR1, FR9-FR11): start, list, show and decide runs.

Status is derived from the checkpoint (the source of truth), not stored, so a
restart cannot leave a stale status behind:
- an interrupt waiting          -> "awaiting approval"
- executing in this process     -> "running"
- finished: applied / rejected / failed (policy, retries, or apply refused / rolled back)
- unfinished, not executing     -> "failed" (stopped mid-run, e.g. a restart
  during the loop; only the approval pause is designed to survive restarts)

A small copilot_runs table in copilot_meta lists runs (request, checkbox,
submitted time); the graph state itself lives in the checkpointer.
"""

from __future__ import annotations

import threading
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from langgraph.types import Command

RUNNING, AWAITING, APPLIED, REJECTED, FAILED = ("running", "awaiting approval", "applied", "rejected", "failed")

# Anything else that finished (blocked_by_policy, retries_exhausted, apply_failed, ...) is "failed".
_FINAL = {"applied": APPLIED, "rejected": REJECTED}


@dataclass
class RunRow:
    run_id: str
    request: str
    allow_destructive: bool
    created_at: datetime
    submitted_by: str | None = None


class RunIndex(Protocol):
    def add(self, row: RunRow) -> None: ...
    def list(self) -> list[RunRow]: ...
    def get(self, run_id: str) -> RunRow | None: ...


class MemoryRunIndex:
    def __init__(self) -> None:
        self.rows: dict[str, RunRow] = {}

    def add(self, row: RunRow) -> None:
        self.rows[row.run_id] = row

    def list(self) -> list[RunRow]:
        return sorted(self.rows.values(), key=lambda r: r.created_at, reverse=True)

    def get(self, run_id: str) -> RunRow | None:
        return self.rows.get(run_id)


class PostgresRunIndex:
    """copilot_runs in copilot_meta (same pool as the checkpointer)."""

    def __init__(self, pool: Any):
        self.pool = pool
        with pool.connection() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS copilot_runs (
                run_id text PRIMARY KEY, request text NOT NULL,
                allow_destructive boolean NOT NULL, created_at timestamptz NOT NULL)""")
            conn.execute("ALTER TABLE copilot_runs ADD COLUMN IF NOT EXISTS submitted_by text")

    def add(self, row: RunRow) -> None:
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO copilot_runs (run_id, request, allow_destructive, created_at, submitted_by) "
                         "VALUES (%s, %s, %s, %s, %s)",
                         (row.run_id, row.request, row.allow_destructive, row.created_at, row.submitted_by))

    def list(self) -> list[RunRow]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT * FROM copilot_runs ORDER BY created_at DESC LIMIT 200").fetchall()
        return [RunRow(**r) for r in rows]

    def get(self, run_id: str) -> RunRow | None:
        with self.pool.connection() as conn:
            r = conn.execute("SELECT * FROM copilot_runs WHERE run_id = %s", (run_id,)).fetchone()
        return RunRow(**r) if r else None


@dataclass
class RunView:
    row: RunRow
    status: str
    values: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] | None = None  # the approval interrupt value, when awaiting
    next_nodes: tuple[str, ...] = ()
    error: str | None = None


class RunService:
    def __init__(self, graph: Any, index: RunIndex, limiter: Any = None, tracer: Any = None):
        from copilot.guards.limits import InMemoryRateLimiter
        from copilot.trace import Tracer

        self.graph = graph
        self.index = index
        # Guardrail 6. The in-memory default is for tests; the app passes the Postgres limiter.
        self.limiter = limiter or InMemoryRateLimiter(max_per_hour=10)
        self.tracer = tracer or Tracer(None)
        self._active: set[str] = set()
        self._errors: dict[str, str] = {}
        self._lock = threading.Lock()

    @staticmethod
    def config(run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}}

    # -- commands ---------------------------------------------------------

    def submit(self, request: str, allow_destructive: bool, user: str | None = None) -> str:
        """Create a run; raises RateLimited (and creates nothing) past the per-user hourly limit."""
        from copilot.guards.limits import RateLimited

        try:
            self.limiter.admit(user or "anonymous")
        except RateLimited:
            self.tracer.emit("rate_limit", user=user, allowed=False, max_per_hour=self.limiter.max_per_hour)
            raise
        run_id = uuid.uuid4().hex[:12]
        self.tracer.emit("rate_limit", user=user, allowed=True, run_id=run_id,
                         max_per_hour=self.limiter.max_per_hour)
        self.index.add(RunRow(run_id, request, allow_destructive, datetime.now(UTC), user))
        with self._lock:
            self._active.add(run_id)
        return run_id

    def execute(self, run_id: str) -> None:
        """Background task: run from the start until the approval pause or the end."""
        row = self.index.get(run_id)
        self._invoke(run_id, {"request": row.request, "run_id": run_id, "database_id": "prod_local",
                              "allow_destructive": row.allow_destructive})

    def claim_decision(self, run_id: str) -> str | None:
        """Mark the run active if it is waiting for a decision; else say why not."""
        with self._lock:
            if run_id in self._active:
                return "this run is already being processed"
            if self.view(run_id).status != AWAITING:
                return "this run is not waiting for approval"
            self._active.add(run_id)
        return None

    def resume(self, run_id: str, decision: dict[str, Any]) -> None:
        """Background task: deliver the decision with Command(resume=...)."""
        self._invoke(run_id, Command(resume=decision))

    def _invoke(self, run_id: str, graph_input: Any) -> None:
        try:
            self.graph.invoke(graph_input, self.config(run_id))
            self._errors.pop(run_id, None)
        except Exception as exc:  # shown on the page; the checkpoint keeps the last good state
            self._errors[run_id] = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        finally:
            with self._lock:
                self._active.discard(run_id)

    # -- queries ----------------------------------------------------------

    def view(self, run_id: str) -> RunView | None:
        row = self.index.get(run_id)
        if row is None:
            return None
        snap = self.graph.get_state(self.config(run_id))
        values = dict(snap.values or {})
        interrupts = [i for t in snap.tasks for i in (t.interrupts or ())]
        error = self._errors.get(run_id)
        if run_id in self._active:
            status = RUNNING
        elif interrupts:
            status = AWAITING
        elif snap.next or error or not values:
            status = FAILED
            error = error or "the run stopped before finishing (for example the server restarted mid-loop)"
        else:
            status = _FINAL.get(values.get("run_status", ""), FAILED)
        return RunView(row=row, status=status, values=values,
                       payload=interrupts[0].value if interrupts and status == AWAITING else None,
                       next_nodes=tuple(snap.next or ()), error=error)

    def list(self) -> list[RunView]:
        return [v for r in self.index.list() if (v := self.view(r.run_id)) is not None]
