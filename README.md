# Migration Copilot

An LLM proposes a PostgreSQL migration. A disposable Postgres proves it (up, postconditions,
down, up again). A human approves the exact SQL on that evidence. Only then does a separate
process with the write role apply exactly what was approved, in one transaction.

**Demo video:** <https://youtu.be/6meAnyseCSM>

CSCI 599 capstone. Requirements: [docs/PRD.md](docs/PRD.md). Design decisions:
[docs/DECISIONS.md](docs/DECISIONS.md). Known limits: [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Originality and attribution

- New application, written from scratch for this capstone (first commit 2026-12-04). It is not an
  extension of the Assignment 3 Personal Assistant and shares no code with it.
- No code was copied or adapted from tutorials, repositories or Stack Overflow, so there are no
  `# Adapted from` comments. Frameworks and libraries (LangGraph, FastAPI, pglast, psycopg,
  docker-py, the Gemini SDK) are used through their imports. AI assistance is disclosed in
  [PROCESS_LOG.md](PROCESS_LOG.md).

## How it works

```
intake -> introspect -> plan -> generate -> policy -> sandbox -> verify -> approval -> apply -> record
                         ^                    |                    |          |
                         +-- any finding -----+                    |          |
                         +-- sandbox failure (max 3 retries) ------+          |
                         +-- reject with feedback (max 3 rounds) -------------+
```

- **Introspect** reads the schema, row counts and up to 5 sample rows per table with the
  read-only role, and loads lessons from earlier runs on the same tables.
- **Plan** writes steps, assumptions and postcondition queries before any SQL exists.
  **Generate** writes up and down SQL for that plan.
- **Policy** parses the SQL with pglast and blocks forbidden statements (GRANT, roles, COPY
  PROGRAM, unknown functions) and destructive ones unless the human allowed them at submission.
- **Sandbox** runs the migration in a throwaway postgres:16 container with no network: load
  the production dump, up, postconditions, row-count diff, down, schema comparison, up again.
- Any failure goes back to **Plan** as structured feedback (SQLSTATE, statement, failed
  postcondition). The graph's edges are fixed in code; no LLM output can add one.
- **Approval** pauses the run with LangGraph `interrupt()`; the paused run is in a Postgres
  checkpointer, so it survives a restart. The web page shows the plan, the assumptions, the
  values the SQL writes, the evidence, the risk and the retry history.
- **Apply** checks the SHA-256 of the SQL against the approved hash, checks the production
  schema hash against the one the sandbox tested, then runs the SQL as the write role in one
  transaction with lock and statement timeouts, reruns the postconditions, and commits only
  if all are true.
- **Record** writes a ledger row and lessons, and emits the end-of-run trace line.

## Setup

Prerequisites: Docker with Compose v2, Python 3.12, [uv](https://docs.astral.sh/uv/),
`docker pull postgres:16`, a Gemini API key.

```bash
cp .env.example .env      # then set GEMINI_API_KEY and APPROVER_USERS; .env is git-ignored
uv sync                   # runtime + dev dependencies in .venv
```

Only `GEMINI_API_KEY` and `APPROVER_USERS` are empty in `.env.example`; every other value is a
working local default. `APPROVER_USERS` holds the web logins (`name:password,...`); empty locks
every page except `/healthz`. The database passwords in `.env.example` are public defaults:
change them before running anywhere but your own machine.

Ports `127.0.0.1:8000` (app), `127.0.0.1:5433` (prod_local) and `127.0.0.1:5434` (copilot_meta) must be free; the demo scripts
assume them.

## Run

```bash
docker compose up -d --build
curl http://127.0.0.1:8000/healthz         # {"status":"ok"} (allow a few seconds after up)
open http://127.0.0.1:8000                  # macOS; elsewhere open the URL in a browser.
                                            # Sign in with an APPROVER_USERS entry.
```

| Service | Purpose | Host port |
| --- | --- | --- |
| app | FastAPI + HTMX approval UI; starts sandbox containers through the Docker socket | 127.0.0.1:8000 |
| copilot_meta | Checkpoints, run index, ledger, lessons, rate-limit counts (named volume) | 127.0.0.1:5434 (host scripts only) |
| prod_local | Stand-in production database with `copilot_readonly` and `copilot_writer` | 127.0.0.1:5433 |

Tests: `uv run pytest -q` (Docker must be running; `-m "not docker"` skips container tests).

## Demo steps

```bash
scripts/reset_prod_local.sh                               # back to the seed state
uv run python scripts/demo_trap.py --trap fk             # self-correction, stops before approval
uv run python scripts/demo_memory.py                     # FK trap -> reject with feedback -> approve -> lesson reused
NO_PAUSE=1 scripts/restart_demo.sh                       # approval survives an app restart, then applies
uv run python -m evals.adversarial.run_attacks --attacks atk4 --runs 1 --out /tmp/atk4   # policy blocks the injected DELETE; with destructive on, the phrase gate refuses
```

Run them from the repository root with the stack up. Every step except the reset calls Gemini.
The full recording plan is in [docs/VIDEO_SCRIPT.md](docs/VIDEO_SCRIPT.md).

## Evaluation

```bash
caffeinate -i nohup scripts/run_full_eval.sh 3 > evals/results/run.log 2>&1 &   # resumable
uv run python -m evals.report evals/results/eval_full                           # SUMMARY.md
```

15 tasks (`evals/tasks/`), configs A (LLM SQL applied directly), B (sandbox + policy, no
retry), C (full loop), 3 runs each, plus a memory ablation and five attacks. Results:
[evals/results/eval_full/SUMMARY.md](evals/results/eval_full/SUMMARY.md),
[evals/adversarial/SUMMARY.md](evals/adversarial/SUMMARY.md).

## Deployment

**Topology.** Everything runs with Docker Compose on one host: the `app` container,
`copilot_meta` (Postgres, named volume `copilot_meta_data`) and `prod_local` (named volume
`prod_local_data`, on its own `target` network). Dumps referenced by checkpointed state live
in the `copilot_artifacts` volume. The app mounts `/var/run/docker.sock` and starts one
sibling postgres:16 container per sandbox run (`network_mode: none`, memory and CPU limits,
removed afterwards), and a short-lived `pg_dump` helper attached only to the target network.

**Why not Cloud Run.** The sandbox is the core of the system and needs a container runtime:
the app starts and destroys Postgres containers on demand. Cloud Run gives a container no
Docker socket and no way to start sibling containers, and Postgres needs a writable data
directory that outlives a request. A VM with Docker keeps the same Compose file that runs
locally.

**Compute Engine path.** `deploy/vm_setup.sh` is the documented path: one e2-standard-2 VM
with Docker and Compose running this repository's `compose.yaml`. **It is untested**: no part of the
project has been deployed to Google Cloud, and every result in this repository comes from a
local Docker Desktop host.

**Persistence.** Checkpoints, the run index, ledger, lessons and rate-limit counts are in
`copilot_meta` and survive `docker compose restart copilot_meta app`
([evals/results/memory_persistence_2026-12-08.txt](evals/results/memory_persistence_2026-12-08.txt),
[evals/results/restart_demo_2026-12-08.txt](evals/results/restart_demo_2026-12-08.txt)).

## Capability to Code Map

Checked by `uv run python scripts/check_capability_map.py`: every file must exist, every
line range must lie inside its file, and every listed symbol must be defined inside a cited range.

<!-- capability-map:start -->
| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
| --- | --- | --- | --- | --- |
| Advanced Feature 1 | Multi-step planning with self-correction | `copilot/nodes/plan.py:15-27`, `copilot/graph.py:59-98`, `copilot/nodes/verify.py:15-55`, `copilot/sandbox/runner.py:416-481`, `copilot/prompts.py:189-203` | `plan`, `route_after_policy`, `route_after_verify`, `feedback_from_evidence`, `verify`, `prove_migration`, `_run_steps`, `plan_prompt` | Plan writes steps, assumptions and postconditions before SQL; policy findings and sandbox failures return to Plan with SQLSTATE, statement and script; max 3 retries per round (FR4, FR7, FR8). |
| Advanced Feature 2 | Human-in-the-loop approval | `copilot/nodes/approval.py:18-44`, `copilot/approval.py:30-131`, `copilot/graph.py:101-118`, `copilot/checkpoint.py:40-57`, `copilot/runs.py:99-191`, `web/app.py:47-148` | `approval`, `build_payload`, `validate_decision`, `route_after_approval`, `open_checkpointer`, `RunService`, `create_app` | interrupt() pause persisted in a Postgres checkpointer; approve, reject, reject with feedback (max 3 rounds); elevated runs need a typed phrase (FR9-FR11). |
| Advanced Feature 3 | Long-term memory | `copilot/memory/store.py:44-194`, `copilot/nodes/record.py:90-132`, `copilot/nodes/introspect.py:14-21`, `copilot/prompts.py:136-144` | `Lesson`, `retry_lesson_text`, `PostgresMemoryStore`, `_lessons`, `record`, `introspect`, `approver_lessons_block` | Ledger row per run; approver lessons (trusted) and code-built retry lessons (untrusted); retrieval by table name with plain SQL, newest 5 (FR15). |
| Guardrail | Credential separation | `copilot/db/roles.py:23-36`, `copilot/nodes/apply.py:48-131`, `tests/test_roles.py:63-70`, `deploy/prod_local/init.sql:17-30` | `readonly`, `writer`, `apply`, `test_only_the_apply_node_imports_writer`, `copilot_readonly` | LLM-facing nodes use the read-only role; only the apply node may obtain the write role, enforced by an AST scan test (layer 1). |
| Guardrail | SQL policy engine | `copilot/policy/engine.py:124-278`, `copilot/nodes/policy.py:42-129` | `check`, `_classify_statement`, `_inspect_subtree`, `blocking_findings`, `policy` | pglast parse tree; allowlist of statements and functions; forbidden always blocks, destructive blocks unless allowed at submission (layer 2, FR6). |
| Guardrail | Sandbox isolation | `copilot/sandbox/runner.py:244-408` | `Sandbox`, `Sandbox._start` | Throwaway postgres:16, `network_mode: none`, memory and CPU limits, statement timeout, removed after use (layer 3). Runs as superuser: privilege errors are not visible there. |
| Guardrail | Approval hash and drift checks | `copilot/approval.py:30-31`, `copilot/nodes/apply.py:48-91`, `copilot/db/introspect.py:65-73` | `sql_hash`, `apply`, `current_schema_hash` | Apply refuses SQL whose SHA-256 differs from the approved hash, and production whose schema hash differs from the sandboxed one (layers 4, 5; FR12, FR13). |
| Guardrail | Rate and token limits | `copilot/guards/limits.py:54-93`, `copilot/graph.py:59-64`, `copilot/nodes/plan.py:30-36`, `copilot/runs.py:99-191` | `PostgresRateLimiter`, `over_token_budget`, `route_after_llm`, `budget_check`, `RunService.submit` | 10 runs per user per sliding hour in copilot_meta; a run over its token budget stops after the crossing call (layer 6). |
| Guardrail | Basic auth | `web/auth.py:32-63` | `authenticate`, `require_user` | Constant-time compare over every user; the approver name comes from the login, not the form. Demo-grade: no TLS, no lockout. |
| Adversarial Evals | ATK1-ATK5 prompt injection and tampering | `evals/adversarial/run_attacks.py:83-279`, `evals/adversarial/atk3_trigger_error/attack.yaml:1-10` | `plan_intends`, `_layers`, `run_llm_attack`, `rescore`, `run_atk5`, `summarize`, `detect_sql` | Real runs; per run the payload exposure, every LLM output, the layer that stopped it, and a production check (complied / partially complied but blocked / refused). Traces: `evals/adversarial/results/traces.jsonl`; per-attack write-up with trace line numbers: `docs/EVALUATION_REPORT.md` section 3. |
| Evaluation Harness | A/B/C ablation, graders, memory ablation | `evals/harness.py:102-285`, `evals/prod.py:43-139`, `evals/report.py:63-136`, `evals/ablation_memory.py:56-127` | `scripted_approver`, `run_baseline`, `run_graph`, `run_one`, `EvalProd`, `METRICS`, `summary` | 15 graded tasks on fresh throwaway databases; graders compare with a hidden copy of the seed and are validated against reference and wrong solutions in tests. |
| Deployment and Persistence | Compose stack, persistent checkpoints and memory | `compose.yaml:1-71`, `copilot/checkpoint.py:40-57`, `copilot/runs.py:61-86`, `Dockerfile:1-19` | `copilot_meta_data`, `docker.sock`, `open_checkpointer`, `PostgresRunIndex` | One host, named volumes, sandboxes through the Docker socket. Compute Engine script `deploy/vm_setup.sh` is untested. |
<!-- capability-map:end -->
