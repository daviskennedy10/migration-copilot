"""Introspect node (FR3, FR15).

Read the production schema with the read-only role: normalized schema text,
a schema+data dump for the sandbox, the schema hash for the FR13 drift check,
row counts, and the blind spots the policy engine cannot see.
"""

from copilot.config import get_settings
from copilot.db.introspect import take_snapshot
from copilot.state import CopilotState


def introspect(state: CopilotState) -> dict:
    """FR3: build the SchemaSnapshot. FR15 memory loading is not built yet (empty context)."""
    return {"schema_snapshot": take_snapshot(get_settings()), "memory_context": []}
