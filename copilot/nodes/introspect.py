"""Introspect node (FR3, FR15).

Read the production schema with the read-only role: normalized schema text,
a reference to the schema+data dump for the sandbox, the schema hash for the
FR13 drift check, row counts, sample rows and the blind spots the policy
engine cannot see. Then load FR15 lessons for the tables the request names.
"""

from copilot.deps import Deps
from copilot.prompts import focus_tables
from copilot.state import CopilotState


def introspect(state: CopilotState, deps: Deps) -> dict:
    """FR3 snapshot; FR15 lessons for the tables the request names (plain SQL, newest first, max 5)."""
    snapshot = deps.take_snapshot(deps.settings, store=deps.store)
    tables = focus_tables({"schema_snapshot": snapshot, "request": state.get("request", "")})
    lessons = deps.memory.lessons_for(tables, limit=5)
    deps.tracer.emit("memory_loaded", run_id=state.get("run_id"), tables=tables, lessons=len(lessons),
                     sources=[lesson.source for lesson in lessons])
    return {"schema_snapshot": snapshot, "memory_context": lessons}
