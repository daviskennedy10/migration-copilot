"""Durable checkpointer (FR9): LangGraph's PostgresSaver on copilot_meta.

Every node's output is written to Postgres before the next node runs, so a
run paused at interrupt() survives a process or container restart; a new
graph instance resumes it with Command(resume=...) using thread_id = run_id.
"""

from __future__ import annotations

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from copilot.config import Settings, get_settings

# PostgresSaver requires autocommit and dict rows; prepare_threshold=0 keeps it
# safe behind connection poolers.
CONN_KWARGS = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}


def open_checkpointer(settings: Settings | None = None, max_size: int = 10) -> tuple[PostgresSaver, ConnectionPool]:
    """Return (saver, pool). Creates the checkpoint tables if missing. Close the pool on shutdown."""
    url = (settings or get_settings()).meta_database_url.get_secret_value()
    pool = ConnectionPool(url, kwargs=CONN_KWARGS, min_size=1, max_size=max_size, open=True)
    saver = PostgresSaver(pool)
    saver.setup()
    return saver, pool
