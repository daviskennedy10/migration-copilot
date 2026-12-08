"""Typed LangGraph state for Migration Copilot.

Mirrors the PRD's state description: request, schema snapshot, plan and its
postconditions, up/down SQL, policy verdict, sandbox evidence, retry count,
approval decision and SQL hash.
"""

from datetime import datetime
from typing import Literal, TypedDict

from pydantic import BaseModel, Field, computed_field, model_validator

from copilot.artifacts import ArtifactStore, get_store
from copilot.db.blind_spots import BlindSpots
from copilot.memory.store import Lesson
from copilot.policy.engine import PolicyVerdict
from copilot.sandbox.runner import Postcondition, PostconditionResult, SandboxEvidence

RunStatus = Literal[
    "running",
    "needs_clarification",
    "blocked_by_policy",
    "retries_exhausted",
    "token_budget_exceeded",
    "awaiting_approval",
    "approved",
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
    # Every value, default or data the plan chose that the request did not state,
    # and every irreversible choice. Required: the approver sees them highlighted.
    assumptions: list[str]
    postconditions: list[Postcondition]


class FailureFeedback(BaseModel):
    """FR8: one structured failure of one attempt, fed back into the next prompt.

    Numbering: `round` is the human round (1 + reject-with-feedback count),
    `attempt` the attempt within that round, `overall` one counter per run that
    never resets. Shown as "round 2, attempt 1 (overall 5)".

    source "policy": the engine blocked the SQL (routes back to Plan).
    source "sandbox": Postgres or a postcondition said no (routes back to Plan).
    Messages and statements here are untrusted text (Postgres errors can carry
    attacker data, PRD ATK3); prompts quote them in delimited blocks only.
    """

    attempt: int
    round: int = 1
    overall: int | None = None  # None (older checkpoints) -> attempt
    source: Literal["policy", "sandbox"]
    # policy: "policy"; sandbox: load|plan|up|postconditions|down|schema_compare|reup
    step: str
    script: Literal["up", "down"] | None = None
    category: str | None = None  # policy: forbidden | destructive
    reason: str = ""  # policy: the engine's reason text
    sqlstate: str | None = None
    message: str = ""
    detail: str | None = None
    failing_statement: str | None = None
    failed_postconditions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _default_overall(self) -> "FailureFeedback":
        if self.overall is None:
            self.overall = self.attempt
        return self

    @computed_field
    @property
    def label(self) -> str:
        return f"round {self.round}, attempt {self.attempt} (overall {self.overall})"


class ApprovalDecision(BaseModel):
    """FR11: the human's decision, delivered via Command(resume=...)."""

    action: Literal["approve", "reject", "reject_with_feedback"]
    approver: str
    feedback: str = ""
    # The phrase typed for an elevated (destructive) run.
    typed_phrase: str | None = None
    # SHA256 of up_sql + down_sql the approver saw (FR12); must match on approve.
    approved_hash: str | None = None
    decided_at: datetime | None = None


class ApplyResult(BaseModel):
    """FR12-FR14: what the apply node did. Only "applied" changed production."""

    outcome: Literal["applied", "aborted_hash", "aborted_phrase", "aborted_drift", "rolled_back"]
    success: bool
    reason: str = ""
    sqlstate: str | None = None
    failing_statement: str | None = None
    statements_run: int = 0
    postconditions: list[PostconditionResult] = Field(default_factory=list)
    schema_hash_expected: str = ""
    schema_hash_found: str = ""
    lock_timeout_ms: int = 0
    statement_timeout_ms: int = 0
    finished_at: datetime | None = None


class CopilotState(TypedDict, total=False):
    # Intake (FR1, FR2)
    run_id: str
    database_id: str
    # Set by the human at submission time (form checkbox / CLI flag), never by the LLM.
    allow_destructive: bool
    request: str
    clarifying_question: str | None
    # Introspect (FR3) + memory (FR15)
    schema_snapshot: SchemaSnapshot
    # FR15 lessons for the tables in the request (newest first, at most 5).
    memory_context: list[Lesson]
    # Plan / Generate (FR4, FR5)
    plan: MigrationPlan
    up_sql: str
    down_sql: str
    # Policy (FR6): the engine's verdict for each script
    policy_verdict: PolicyVerdict
    down_policy_verdict: PolicyVerdict
    policy_passed: bool
    # True when allow_destructive let destructive up SQL through: approval then
    # requires the typed phrase.
    elevated: bool
    # Sandbox / Verify (FR7, FR8)
    sandbox_evidence: SandboxEvidence
    verify_passed: bool
    failures: list[FailureFeedback]
    # Failed attempts so far, policy and sandbox together (one budget, FR8).
    retry_count: int
    # Monotonic attempt counter for the whole run (Plan increments it; never reset).
    overall_attempt: int
    # LLM tokens spent in this run (FR16; guardrail 6 input).
    tokens_used: int
    # Approval (FR9-FR12)
    sql_hash: str
    approval: ApprovalDecision
    # reject_with_feedback rounds so far (capped) and the approvers' instructions.
    human_rounds: int
    human_feedback: list[str]
    # Apply / Record (FR13-FR15)
    apply_result: ApplyResult
    run_status: RunStatus
    # Plain-text end-of-run summary written by Record.
    report: str
