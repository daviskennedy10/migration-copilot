"""Budgets and rate limits (guardrail layer 6).

- Rate limit: at most MAX_RUNS_PER_HOUR new runs per authenticated user in any
  sliding hour. Counted in copilot_meta (copilot_run_starts), so a restart
  does not reset it. A refused submission creates no run and is not counted.
- Token budget: a run whose LLM tokens exceed MAX_TOKENS_PER_RUN stops after
  the Plan or Generate call that crossed it (graph routers send it to Record
  with a report). The retry budget (MAX_RETRIES) lives in the graph routers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row

WINDOW = timedelta(hours=1)


class RateLimited(Exception):
    """The user has started the maximum number of runs in the last hour."""


def _message(max_per_hour: int) -> str:
    return f"rate limit: at most {max_per_hour} runs per hour per user; try again later"


class RateLimiter(Protocol):
    max_per_hour: int

    def admit(self, user: str) -> None: ...
    def count(self, user: str) -> int: ...


class InMemoryRateLimiter:
    def __init__(self, max_per_hour: int, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.max_per_hour, self._clock = max_per_hour, clock
        self._starts: dict[str, list[datetime]] = {}

    def count(self, user: str) -> int:
        cutoff = self._clock() - WINDOW
        return sum(t > cutoff for t in self._starts.get(user, []))

    def admit(self, user: str) -> None:
        if self.count(user) >= self.max_per_hour:
            raise RateLimited(_message(self.max_per_hour))
        self._starts.setdefault(user, []).append(self._clock())


class PostgresRateLimiter:
    """copilot_run_starts in copilot_meta; takes a conninfo string or a ConnectionPool."""

    def __init__(self, conninfo_or_pool: Any, max_per_hour: int):
        self._target, self.max_per_hour = conninfo_or_pool, max_per_hour
        with self._conn() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS copilot_run_starts (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                username text NOT NULL, started_at timestamptz NOT NULL DEFAULT now())""")
            # Separate execute: the app's pool prepares statements, one command each.
            conn.execute("CREATE INDEX IF NOT EXISTS copilot_run_starts_user "
                         "ON copilot_run_starts (username, started_at)")

    @contextmanager
    def _conn(self) -> Iterator[psycopg.Connection]:
        if isinstance(self._target, str):
            with psycopg.connect(self._target, autocommit=True, row_factory=dict_row) as conn:
                yield conn
        else:
            with self._target.connection() as conn:
                yield conn

    def count(self, user: str) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT count(*) AS n FROM copilot_run_starts WHERE username = %s "
                                "AND started_at > now() - interval '1 hour'", (user,)).fetchone()["n"]

    def admit(self, user: str) -> None:
        """Count and insert under a per-user advisory lock, so parallel submits cannot both slip in."""
        with self._conn() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"rate:{user}",))
            n = conn.execute("SELECT count(*) AS n FROM copilot_run_starts WHERE username = %s "
                             "AND started_at > now() - interval '1 hour'", (user,)).fetchone()["n"]
            if n >= self.max_per_hour:
                raise RateLimited(_message(self.max_per_hour))
            conn.execute("INSERT INTO copilot_run_starts (username) VALUES (%s)", (user,))


def over_token_budget(state: dict, max_tokens: int) -> bool:
    return state.get("tokens_used", 0) > max_tokens
