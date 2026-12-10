"""Durable checkpointer (FR9): LangGraph's PostgresSaver on copilot_meta.

Every node's output is written to Postgres before the next node runs, so a
run paused at interrupt() survives a process or container restart; a new
graph instance resumes it with Command(resume=...) using thread_id = run_id.
"""

from __future__ import annotations

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from copilot.config import Settings, get_settings

# PostgresSaver requires autocommit and dict rows; prepare_threshold=0 keeps it
# safe behind connection poolers.
CONN_KWARGS = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}


def _state_types() -> list[tuple[str, str]]:
    """Every pydantic type that can appear in CopilotState, nested ones included."""
    from copilot import state
    from copilot.db import blind_spots
    from copilot.memory import store
    from copilot.policy import engine
    from copilot.sandbox import runner

    types = [
        state.SchemaSnapshot, state.MigrationPlan, state.FailureFeedback, state.ApprovalDecision,
        state.ApplyResult, engine.PolicyVerdict, runner.SandboxEvidence, runner.SqlResult,
        runner.Postcondition, runner.PostconditionResult, runner.DmlEffect, blind_spots.BlindSpots,
        blind_spots.TriggerInfo, blind_spots.FunctionInfo, blind_spots.OperatorInfo, blind_spots.TypeInfo,
        store.Lesson,  # memory_context (FR15)
    ]
    return [(t.__module__, t.__name__) for t in types]


def serializer() -> JsonPlusSerializer:
    """Deserialize only our own state types (plus LangGraph's safe built-ins).

    The default allows any importable class with a warning, and LangGraph will
    block unregistered types in a future version, which would break resuming
    every paused run. An explicit allowlist keeps resume working and keeps a
    tampered checkpoint row from instantiating arbitrary classes.
    """
    return JsonPlusSerializer(allowed_msgpack_modules=_state_types())


def open_checkpointer(settings: Settings | None = None, max_size: int = 10) -> tuple[PostgresSaver, ConnectionPool]:
    """Return (saver, pool). Creates the checkpoint tables if missing. Close the pool on shutdown."""
    url = (settings or get_settings()).meta_database_url.get_secret_value()
    pool = ConnectionPool(url, kwargs=CONN_KWARGS, min_size=1, max_size=max_size, open=True)
    saver = PostgresSaver(pool, serde=serializer())
    saver.setup()
    return saver, pool
