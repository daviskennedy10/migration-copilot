"""Introspect node (FR3, FR15).

Read the production schema with the read-only role: normalized schema text,
a reference to the schema+data dump for the sandbox, the schema hash for the
FR13 drift check, row counts, sample rows and the blind spots the policy
engine cannot see.
"""

from copilot.deps import Deps
from copilot.state import CopilotState


def introspect(state: CopilotState, deps: Deps) -> dict:
    """FR3: build the SchemaSnapshot. FR15 memory loading is not built yet (empty context)."""
    snapshot = deps.take_snapshot(deps.settings, store=deps.store)
    return {"schema_snapshot": snapshot, "memory_context": []}
