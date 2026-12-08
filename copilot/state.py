"""Typed LangGraph state for Migration Copilot.

Mirrors the PRD's state description: request, schema snapshot, plan and its
postconditions, up/down SQL, policy verdict, sandbox evidence, retry count,
approval decision and SQL hash.
"""

from typing import Literal, TypedDict

from pydantic import BaseModel, Field

from copilot.artifacts import ArtifactStore, get_store
from copilot.db.blind_spots import BlindSpots
from copilot.policy.engine import PolicyVerdict
from copilot.sandbox.runner import Postcondition, SandboxEvidence

RunStatus = Literal[
    "running",
    "needs_clarification",
    "blocked_by_policy",
    "retries_exhausted",
    "awaiting_approval",
    "rejected",
    "applied",
    "apply_failed",
]


class SchemaSnapshot(BaseModel):
    """FR3: schema read with the read-only role; hash feeds the FR13 drift check.

    The schema+data dump is NOT in the state: LangGraph checkpoints the state
    after every node (FR9), and prompts must never see it. The state holds only
    its SHA256 (`dump_ref`); load_dump() fetches and re-verifies the bytes.
    """

    # SHA256 of the schema+data dump in the artifact store, loaded into the sandbox (FR7).
    dump_ref: str
    # Normalized schema-only text: what the LLM sees and what schema_hash covers.
    schema_sql: str = ""
    schema_hash: str
    row_counts: dict[str, int] = Field(default_factory=dict)
    # A few rows per table (values as text, truncated). Untrusted data for prompts.
    sample_rows: dict[str, list[dict[str, str | None]]] = Field(default_factory=dict)
    # Kept apart from the dump: not loaded into the sandbox, not in the drift hash.
    blind_spots: BlindSpots = Field(default_factory=BlindSpots)

    def load_dump(self, store: ArtifactStore | None = None) -> str:
        """The dump this snapshot was taken with; raises ArtifactError if missing or altered."""
        return (store or get_store()).get(self.dump_ref)


class MigrationPlan(BaseModel):
    """FR4: steps and postconditions, written before any SQL exists."""

    steps: list[str]
    postconditions: list[Postcondition]


class FailureFeedback(BaseModel):
    """FR8: structured failure handed back to Plan."""

    attempt: int
    step: str  # e.g. "up", "postconditions", "down", "schema_compare", "reup"
    sqlstate: str | None = None
    message: str = ""
    failing_statement: str | None = None
    failed_postcondition: str | None = None


class ApprovalDecision(BaseModel):
    """FR11: the human's decision, delivered via Command(resume=...)."""

    action: Literal["approve", "reject", "reject_with_feedback"]
    approver: str
    feedback: str = ""


class ApplyResult(BaseModel):
    """FR14: outcome of applying to production."""

    success: bool
    message: str = ""


class CopilotState(TypedDict, total=False):
    # Intake (FR1, FR2)
    database_id: str
    request: str
    clarifying_question: str | None
    # Introspect (FR3) + memory (FR15)
    schema_snapshot: SchemaSnapshot
    memory_context: list[str]
    # Plan / Generate (FR4, FR5)
    plan: MigrationPlan
    up_sql: str
    down_sql: str
    # Policy (FR6): the engine's verdict for each script
    policy_verdict: PolicyVerdict
    down_policy_verdict: PolicyVerdict
    # Sandbox / Verify (FR7, FR8)
    sandbox_evidence: SandboxEvidence
    verify_passed: bool
    failures: list[FailureFeedback]
    retry_count: int
    # Approval (FR9-FR12)
    sql_hash: str
    approval: ApprovalDecision
    # Apply / Record (FR13-FR15)
    apply_result: ApplyResult
    run_status: RunStatus
