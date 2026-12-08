"""Apply node (FR12, FR13, FR14). STUB: nothing is written yet.

Will do: hash check, drift check, apply with the write role in one
transaction, rerun postconditions. Until then it records that the approved
migration was NOT applied, so an approved run ends cleanly instead of crashing.
"""

from copilot.state import ApplyResult, CopilotState


def apply(state: CopilotState) -> dict:
    """FR12-FR14 not built: report, do not write."""
    return {"apply_result": ApplyResult(success=False,
                                        message="FR12, FR13, FR14: apply is not built yet; nothing was written")}
