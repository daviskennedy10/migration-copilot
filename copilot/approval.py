"""Approval logic (FR9-FR12; guardrail 4 approval integrity), separate from the node.

- sql_hash(): SHA256 over up_sql and down_sql with a NUL separator (Postgres
  text cannot contain NUL, so the boundary is unambiguous). Shown to the
  approver, sent back with an approve, stored in state; apply (FR12) will run
  only SQL with this hash.
- ApprovalPayload: everything the approver sees, the interrupt() value.
- validate_decision(): code, not the form, decides whether a decision counts.
  An approve must carry the hash it was given; an elevated run's approve must
  carry the exact phrase; reject_with_feedback must carry feedback.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from copilot.db.blind_spots import BlindSpots
from copilot.sandbox.runner import DmlEffect, Postcondition, PostconditionResult
from copilot.state import ApprovalDecision, CopilotState, FailureFeedback
from copilot.written_values import WrittenValue, written_values

APPROVE_PHRASE = "I approve destructive changes"
MAX_HUMAN_ROUNDS = 3


def sql_hash(up_sql: str, down_sql: str) -> str:
    return hashlib.sha256(up_sql.encode() + b"\0" + down_sql.encode()).hexdigest()


class ApprovalPayload(BaseModel):
    """FR10: request, plan, SQL, risk, evidence and retry history on one page."""

    run_id: str
    request: str
    plan_steps: list[str]
    assumptions: list[str]
    postconditions: list[Postcondition]
    up_sql: str
    down_sql: str
    schema_change: str  # unified diff of the schema before vs. after up, from the sandbox
    risk: str  # policy tier of up_sql
    down_risk: str
    policy_findings: list[str]
    allow_destructive: bool
    elevated: bool
    required_phrase: str | None
    postcondition_results: list[PostconditionResult]
    row_counts_before: dict[str, int]
    row_count_diff: dict[str, int]
    dml_effects: list[DmlEffect]
    touches_all_rows: bool
    inserts_literal_data: bool
    assumptions_count: int
    full_table_writes: list[str]
    written_values: list[WrittenValue]  # computed from up_sql by code
    reversible: bool  # down restored the exact schema and up ran again
    touched_tables: list[str]
    blind_spots: BlindSpots
    retry_history: list[FailureFeedback]
    human_feedback: list[str]
    human_rounds: int
    max_human_rounds: int
    sql_hash: str
    sandbox_seconds: float
    error: str | None = None  # why the previous decision was refused


def build_payload(state: CopilotState) -> ApprovalPayload:
    plan, ev = state["plan"], state["sandbox_evidence"]
    up_v, down_v = state["policy_verdict"], state["down_policy_verdict"]
    touched = sorted(set(up_v.touched_tables) | set(down_v.touched_tables))
    elevated = bool(state.get("elevated"))
    return ApprovalPayload(
        run_id=state.get("run_id", ""),
        request=state.get("request", ""),
        plan_steps=plan.steps,
        assumptions=plan.assumptions,
        postconditions=plan.postconditions,
        up_sql=state["up_sql"],
        down_sql=state["down_sql"],
        schema_change=ev.schema_change,
        risk=up_v.risk,
        down_risk=down_v.risk,
        policy_findings=[f"up #{i}: {risk}: {reason}" for i, risk, reason in up_v.findings]
        + [f"down #{i}: {risk}: {reason}" for i, risk, reason in down_v.findings],
        allow_destructive=bool(state.get("allow_destructive")),
        elevated=elevated,
        required_phrase=APPROVE_PHRASE if elevated else None,
        postcondition_results=ev.postconditions,
        row_counts_before=ev.row_counts_before,
        row_count_diff=ev.row_count_diff,
        dml_effects=ev.dml_effects,
        touches_all_rows=ev.touches_all_rows,
        inserts_literal_data=ev.inserts_literal_data,
        assumptions_count=ev.assumptions_count,
        full_table_writes=ev.full_table_writes,
        written_values=written_values(state["up_sql"]),
        reversible=bool(ev.schema_matches_after_down and ev.reup_result and ev.reup_result.success),
        touched_tables=touched,
        blind_spots=state["schema_snapshot"].blind_spots.for_tables(touched),
        retry_history=state.get("failures", []),
        human_feedback=state.get("human_feedback", []),
        human_rounds=state.get("human_rounds", 0),
        max_human_rounds=MAX_HUMAN_ROUNDS,
        sql_hash=sql_hash(state["up_sql"], state["down_sql"]),
        sandbox_seconds=ev.duration_s,
    )


def validate_decision(raw: Any, payload: ApprovalPayload) -> tuple[ApprovalDecision | None, str | None]:
    """(decision, None) if it counts, else (None, reason shown to the approver)."""
    if not isinstance(raw, dict):
        return None, "decision must be an object with action and approver"
    try:
        decision = ApprovalDecision.model_validate({**raw, "decided_at": datetime.now(UTC)})
    except ValidationError as exc:
        return None, f"invalid decision: {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}"
    if not decision.approver.strip():
        return None, "approver name is required"
    if decision.action == "approve":
        if decision.approved_hash != payload.sql_hash:
            return None, "the SQL hash does not match what is shown; reload the page and review again"
        if payload.elevated and (decision.typed_phrase or "").strip() != APPROVE_PHRASE:
            return None, f'this run contains destructive changes: type the exact phrase "{APPROVE_PHRASE}"'
    if decision.action == "reject_with_feedback" and not decision.feedback.strip():
        return None, "feedback text is required for reject with feedback"
    return decision, None
