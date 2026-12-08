"""Services the nodes use, injected so tests can swap them (FakeLLM, fake sandbox).

build_graph() binds one Deps to every node. Each service is created on first
use, so building the graph needs no API key, Docker or database.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from copilot.artifacts import ArtifactStore
from copilot.config import Settings, get_settings
from copilot.llm import LLM
from copilot.trace import Tracer


class Deps:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm: LLM | None = None,
        prove: Callable[..., Any] | None = None,
        take_snapshot: Callable[..., Any] | None = None,
        store: ArtifactStore | None = None,
        tracer: Tracer | None = None,
        schema_hash_now: Callable[..., str] | None = None,
        memory: Any = None,
    ):
        self.settings = settings or get_settings()
        self._llm, self._prove, self._take_snapshot = llm, prove, take_snapshot
        self._store, self._tracer = store, tracer
        self._schema_hash_now = schema_hash_now
        self._memory = memory

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            from copilot.llm import get_llm

            self._llm = get_llm(self.settings)
        return self._llm

    @property
    def prove(self) -> Callable[..., Any]:
        """FR7 proof function with prove_migration's signature."""
        if self._prove is None:
            from copilot.sandbox.runner import prove_migration

            self._prove = prove_migration
        return self._prove

    @property
    def take_snapshot(self) -> Callable[..., Any]:
        if self._take_snapshot is None:
            from copilot.db.introspect import take_snapshot

            self._take_snapshot = take_snapshot
        return self._take_snapshot

    @property
    def schema_hash_now(self) -> Callable[..., str]:
        """FR13: the target's current schema hash (read-only role), for the drift check."""
        if self._schema_hash_now is None:
            from copilot.db.introspect import current_schema_hash

            self._schema_hash_now = current_schema_hash
        return self._schema_hash_now

    @property
    def memory(self) -> Any:
        """FR15 ledger and lessons (copilot.memory.store.MemoryStore) in copilot_meta."""
        if self._memory is None:
            from copilot.memory.store import PostgresMemoryStore

            self._memory = PostgresMemoryStore(self.settings.meta_database_url.get_secret_value())
        return self._memory

    @property
    def store(self) -> ArtifactStore:
        if self._store is None:
            self._store = ArtifactStore(self.settings.artifact_dir)
        return self._store

    @property
    def tracer(self) -> Tracer:
        if self._tracer is None:
            self._tracer = Tracer(self.settings.trace_path or None)
        return self._tracer
