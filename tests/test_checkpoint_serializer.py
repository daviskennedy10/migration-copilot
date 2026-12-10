"""FR9/FR15: every state type survives the checkpoint allowlist serializer.

A paused run is resumed from its checkpoint, so a type missing from the allowlist
comes back as a plain dict and breaks the node that reads it (reject with feedback
crashed in plan with "'dict' object has no attribute 'source'").
"""

from copilot.checkpoint import serializer
from copilot.memory.store import LedgerEntry, Lesson
from copilot.prompts import approver_lessons_block


def test_memory_context_lessons_round_trip_as_lessons():
    lessons = [Lesson(run_id="r1", tables=["public.orders"], source="approver", text="Do not invent data."),
               Lesson(run_id="r2", tables=["public.orders"], sqlstate="23503", source="retry", text="fk orphans")]
    serde = serializer()
    back = serde.loads_typed(serde.dumps_typed({"memory_context": lessons}))["memory_context"]
    assert back == lessons
    assert all(isinstance(x, Lesson) for x in back)
    assert "Do not invent data." in approver_lessons_block(back)


def test_allowlist_still_blocks_unlisted_classes():
    entry = LedgerEntry(run_id="r1", request="x", outcome="rejected")  # never part of graph state
    serde = serializer()
    back = serde.loads_typed(serde.dumps_typed({"x": entry}))["x"]
    assert not isinstance(back, LedgerEntry)
