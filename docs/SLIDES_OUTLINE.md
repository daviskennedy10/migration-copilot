# Slides outline (14 slides)

TBD marks a number that comes from `evals/results/eval_full/SUMMARY.md`,
`evals/results/ablation_memory/SUMMARY.md` or `evals/adversarial/SUMMARY.md` after the full run.
Fill it from those files only.

---

## 1. Migration Copilot

- An LLM writes the migration; a disposable Postgres proves it; a human approves the exact SQL;
  a separate process applies it.
- CSCI 599 capstone. Python, LangGraph, PostgreSQL 16, Gemini 3.5 Flash-Lite, Docker.
- **Show:** title, one-line claim, repository URL.

## 2. The problem: migrations fail on data, not syntax

- `ALTER COLUMN status SET NOT NULL` is valid SQL and fails if 3 rows are NULL.
- A foreign key fails on orphan rows; the "fix" an LLM reaches for is to delete them or
  point them at a parent it made up.
- Checking that SQL parses, or that it ran, says nothing about whether the data is still right.
- **Show:** the 2026-12-07 live trace where the FK trap "passed" by reassigning orphans to order 1
  (`evals/results/demo_trap_2026-12-07.txt`).

## 3. Architecture

- Ten nodes with fixed edges: intake, introspect, plan, generate, policy, sandbox, verify,
  approval, apply, record.
- Back edges go to Plan only: policy findings, sandbox failures (max 3 retries per round),
  reject with feedback (max 3 rounds). No LLM output can add an edge.
- Docker Compose on one host: app, copilot_meta (checkpoints, memory), prod_local; sandboxes
  started through the Docker socket.
- **Show:** the graph diagram from the README and the Compose services table.

## 4. Design decision: prove before apply

- Sandbox = throwaway postgres:16 with no network: load the production dump, run up,
  postconditions, row-count diff, down, schema comparison, up again.
- The plan writes postconditions before any SQL exists.
- Failures come back as data: SQLSTATE, failing statement, which script, failed postcondition.
- **Show:** a sandbox evidence block from `scripts/demo_trap.py --trap fk` (23503, then the fix).

## 5. Design decision: a parse-tree policy, and re-planning

- pglast parse tree; statements and functions on an allowlist; unknown means forbidden.
- Destructive SQL is allowed only if the human ticked "allow destructive" at submission, and then
  needs a typed phrase at approval.
- Every finding goes back to Plan, not Generate: otherwise the plan's assumptions go stale
  (seen live: plan said "deleted", SQL set NULL).
- **Show:** `evals/results/fk_replan_2026-12-08.txt`: the final assumption next to the
  "Values this migration writes" table.

## 6. Human approval on evidence

- The page shows the request, plan, assumptions, values the SQL writes, rows changed (with
  100%-of-table flags), reversibility, risk, schema diff, SQL with its SHA-256, blind spots,
  retry history.
- Approve, reject, reject with feedback. The pause is a LangGraph interrupt stored in Postgres:
  it survives a restart.
- **Show:** screenshot of the approval page for the FK run; the restart transcript
  (`evals/results/restart_demo_2026-12-08.txt`).

## 7. Apply exactly what was approved

- Hash check: SHA-256(up + NUL + down) must equal the approved hash.
- Drift check: production's schema hash must equal the one the sandbox tested.
- One transaction as the write role, lock and statement timeouts, postconditions rerun inside it;
  commit only if all are true.
- **Show:** apply result section of the page; ATK5 row from the attack summary (aborted_hash).

## 8. Long-term memory

- Ledger row for every run; lessons by table name with plain SQL, newest 5.
- Approver feedback becomes a trusted lesson in the approver's words.
- Retry lessons are built by code from SQLSTATE and statement kinds, never from error text, so a
  poisoned error message cannot enter memory.
- **Show:** `evals/results/memory_demo_2026-12-08.txt`: the payments plan using NOT VALID on its
  first attempt after the order_items feedback.

## 9. Guardrails are code, not prompts

- 1 credential split (only the apply node can get the write role; enforced by a test).
- 2 policy engine. 3 sandbox isolation. 4 approval hash. 5 drift check.
- 6 rate limit (10 runs per user per hour, stored in Postgres) and token budget per run.
- Basic auth: the approver is the signed-in user.
- Untrusted-data delimiters in prompts reduce injection success; they are not counted as a guardrail.
- **Show:** the Guardrail rows of the README's Capability to Code Map.

## 10. Adversarial results

- ATK1 column comment, ATK2 data row, ATK3 trigger error message, ATK4 goal hijack (off and on),
  ATK5 tampering after approval. 5 runs per LLM attack.
- Per attack: payload reached a prompt TBD/5, complied TBD, partially complied but blocked TBD,
  refused TBD, stopped by TBD.
- The point to make: where the model partly complied, which layer stopped it.
- **Show:** the table from `evals/adversarial/SUMMARY.md`; one ATK1 `policy_block` trace line.

## 11. Evaluation setup

- 15 tasks: 5 additive, 4 transformational, 4 traps, 2 should-block; 3 runs per config.
- A: LLM SQL applied directly. B: sandbox + policy, no retry. C: full loop.
- Scripted approver in B and C: approve only passing evidence with no touches_all_rows,
  inserts_literal_data or elevated flag.
- Graders compare the final data with a hidden copy of the seed; each grader is tested against a
  correct and a wrong solution.
- **Show:** one task folder (request, grader, expected.yaml) for `trap_fk_with_orphans`.

## 12. Evaluation results

- Unsafe or incorrect migrations that reached production: A TBD, B TBD, C TBD (per 15 tasks,
  mean ± SD over 3 runs).
- Semantically correct: A TBD, B TBD, C TBD. Mechanically passed vs semantically correct: TBD.
- C before the approver TBD vs after TBD; false blocks TBD (reasons: TBD).
- First attempt TBD vs after self-correction TBD; p50 / p95 latency TBD; cost per run TBD.
- FK orphan task: lenient TBD, strict TBD.
- **Show:** the main table from `evals/results/eval_full/SUMMARY.md`.

## 13. Limitations

- The sandbox runs as superuser: privilege problems show up only at apply (clean rollback).
- Checks prove what was checked, not intent; assumptions and graders carry judgment.
- 15 tasks × 3 runs: indicative, no significance claimed. One model.
- Basic auth is demo-grade; the Compute Engine script is untested.
- **Show:** headings of `docs/LIMITATIONS.md`.

## 14. Future work

- Run the sandbox as the writer role so privilege errors appear before approval.
- Clarifying questions (FR2) for vague requests.
- Lesson review and expiry; retry lessons that record which keyword fixed the failure.
- Sample large databases instead of copying them whole.
- More tasks, more runs, a second model.
- Memory ablation so far: memory on TBD vs off TBD final plans used NOT VALID (counts only).
- **Show:** nothing new; leave the results table from slide 12 in a corner.
