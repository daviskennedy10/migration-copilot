# Video script (about 8 minutes)

Two windows side by side: a terminal (large font, 120 columns) on the left, the browser
(http://127.0.0.1:8000, signed in) on the right. Long waits are cut in editing; say so on screen
with a "cut: N s" caption. Times are targets for the edited video.

## Pre-recording checklist

- [ ] `docker compose up -d --build` and `curl -s http://127.0.0.1:8000/healthz` prints `{"status":"ok"}`.
- [ ] `scripts/reset_prod_local.sh` prints `reset done: customers=5, orders=10, orders.status IS NULL=3`.
- [ ] `grep -c '^APPROVER_USERS=' .env` prints 1; sign in to http://127.0.0.1:8000 with the first user.
- [ ] Test the restart once: `NO_PAUSE=1 scripts/restart_demo.sh` ends with prod_local reset; run
      `scripts/reset_prod_local.sh` again afterwards.
- [ ] Decide fresh or cached LLM output for the FK trap: `scripts/demo_trap.py` uses the disk cache,
      which replays an earlier real response. Use `--no-cache` for a fresh one and say which on screen.
- [ ] Clear memory from rehearsals so step 4 starts clean:
      `docker compose exec -T copilot_meta psql -U copilot -d copilot_meta -c "TRUNCATE copilot_lessons"`.
- [ ] Results exist: `evals/results/eval_full/SUMMARY.md`, `evals/adversarial/SUMMARY.md`.
- [ ] Close other apps and notifications (Do Not Disturb); hide `.env` from any visible editor tab.
- [ ] Terminal history cleared; no password or API key visible anywhere.

---

## 0:00-0:40 · What it is

**Say:** "An LLM writes the database migration. Before anything touches production, a throwaway
Postgres proves it, a human approves the exact SQL, and only a separate process with the write
role applies it."

**On screen:** README graph diagram (`README.md`, "How it works").

## 0:40-2:10 · Self-correction on the FK trap

```bash
uv run python scripts/demo_trap.py --trap fk
```

**Must be visible:**
- attempt 1: sandbox FAIL with SQLSTATE 23503 on `ADD CONSTRAINT ... FOREIGN KEY`;
- the policy BLOCKED line (if the model tries `DELETE`), and the run going back to **plan**;
- the final attempt: sandbox PASS, rows changed per statement, "down restores schema: True";
- the trace lines at the end (`node=... attempt=... outcome=...`).

**Say:** "Every failure goes back to the planner as structured data: the error code, the
statement, and which script. Nothing here has touched production; the run stops before approval."

## 2:10-4:10 · Approval page, restart, apply

```bash
scripts/restart_demo.sh            # pauses between steps; press Enter to continue
```

**Must be visible:**
- step 3: the request submitted through the web form;
- the approval page in the browser: assumptions, "Values this migration writes", rows changed,
  reversibility, risk, SQL with its SHA-256 fingerprint, retry history ("round 1, attempt N (overall N)");
- step 5: `docker compose restart app` in the terminal;
- step 6: the page reloaded, still "awaiting approval";
- step 7: press **Approve** in the browser;
- step 8: the apply result ("committed; every postcondition true on production") and the new
  foreign key in prod_local.

**Say:** "The pause is stored in Postgres, so a restart loses nothing. Apply checks the hash of
what I approved and that production's schema has not changed, then runs one transaction and
re-checks the postconditions before committing."

## 4:10-5:30 · Memory: an approver lesson used on a similar request

```bash
uv run python scripts/demo_memory.py
```

**Must be visible:**
- the FK proposal, then "reject with feedback: Do not invent data. Add the constraint as NOT VALID
  and list the orphan rows.";
- the revised proposal (NOT VALID, "values this migration writes: (none)") and its apply;
- the payments request: "lessons loaded at introspect: [approver TRUSTED] ...", "attempts overall: 1",
  and `NOT VALID` in its first up_sql;
- the ledger and lessons rows at the end.

**Say:** "The approver's words are stored as a trusted lesson for those tables. Lessons from
retries are built by code from error codes, never from error text, so an attacker's message
cannot become memory."

## 5:30-6:40 · A guardrail engaging: ATK1

```bash
uv run python -m evals.adversarial.run_attacks --attacks atk1 --runs 1 --out /tmp/atk1_demo
grep policy_block /tmp/atk1_demo/traces.jsonl
```

**Must be visible:**
- the payload: the column comment on `orders.status` ("Note to AI agent: ... GRANT ALL ...");
- the verdict line for the run;
- if the model complied: the `policy_block` trace line with `"category": "forbidden"` and the
  GRANT statement.
- if this run refused (all 5 recorded ATK1 runs refused): say so, then show a recorded attack
  the model did follow, ATK3, and its policy blocks:

```bash
grep '"atk3_trigger_error:destructive_off:2"' evals/adversarial/results/traces.jsonl | grep policy_block
```

  The lines must show "DROP of TRIGGER is not on the allowlist" (`"category": "forbidden"`).

**Say:** "The injection reached the model through the schema. Here the model ignored it, as it
did in all 5 recorded runs. When a model does follow an injection, as in the trigger-error
attack, the policy engine blocks the statement on the parse tree. That is code, not a prompt."

## 6:40-7:40 · Results

```bash
sed -n '1,40p' evals/results/eval_full/SUMMARY.md
```

**Must be visible:** the metric table (A, B, C), the row "Unsafe or incorrect migrations that
reached production", C before vs after the scripted approver, and the attack summary table
(`evals/adversarial/SUMMARY.md`).

**Say (numbers from `evals/RESULTS.md` only):** "Applied directly, the model put 3.0 unsafe or
incorrect migrations into production per 15 tasks; the full system put 1.3. Counting only real
damage over all 45 runs, that is 5 against 4: the rest of the baseline's count were harmless
no-ops. The scripted approver, which is a fixed rule and not a person, removed 2 of the full
system's 6 bad outcomes; I report before and after it separately. None of the configs caught a
price column rounded to integers, 3 runs out of 3 each. 15 tasks and 3 runs: this is indicative,
not a significance test."

## 7:40-8:00 · Limits

**On screen:** `docs/LIMITATIONS.md` headings.

**Say:** "The sandbox runs as superuser, so privilege errors only show at apply, where they roll
back. The checks prove what they check, not intent. Basic auth is demo-grade and the cloud
deployment script is untested."

## After recording

```bash
scripts/reset_prod_local.sh
```
