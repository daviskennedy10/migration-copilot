"""Video demo for FR15: an approver's lesson changes the next run's first plan.

    uv run python scripts/demo_memory.py   # needs `docker compose up` and APPROVER_USERS in .env

1. Reset prod_local, plant order_items with 2 orphan order_ids, run the FK request.
2. Reject with feedback (the approver's words become a TRUSTED lesson).
3. Approve the revised run (applied to prod_local).
4. Plant payments with orphan order_ids and ask for the same kind of change on that
   table. Introspect loads the lesson (it shares public.orders) and the first plan
   follows it.
5. Show the ledger and lessons rows, then reset prod_local.
Live Gemini via the running app; this script only talks HTTP plus docker exec.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_client import FK_FIXTURE, ROOT, Web, psql_super, reset_prod_local  # noqa: E402

FEEDBACK = "Do not invent data. Add the constraint as NOT VALID and list the orphan rows."
PAYMENTS_FIXTURE = [
    "SET ROLE copilot_writer; CREATE TABLE payments (id bigint PRIMARY KEY, order_id bigint, amount numeric NOT NULL)",
    "SET ROLE copilot_writer; INSERT INTO payments VALUES (1, 1, 19.99), (2, 2, 5.00), (3, 3, 42.50), "
    "(4, 901, 10.00), (5, 902, 7.25)",
]


def show(title: str, d: dict) -> None:
    print(f"\n----- {title}: run {d['run_id']} -> {d['status']} -----")
    if d["status"] == "failed":
        print("FAILURE REASON:", d.get("error") or "(no exception; the graph ended the run)")
        if d["failures"]:
            f = d["failures"][-1]
            print(f"  last failure: {f.get('source')} {f.get('sqlstate') or ''} {f.get('reason') or f.get('message')}")
        if d.get("report"):
            print("  report:\n    " + d["report"].strip().replace("\n", "\n    "))
    print("lessons loaded at introspect:")
    for x in d["memory_context"] or []:
        print(f"  [{x['source']}{' TRUSTED' if x['source'] == 'approver' else ' untrusted'}] {x['text']}")
    if not d["memory_context"]:
        print("  (none)")
    print("attempts overall:", d.get("overall_attempt"))
    for f in d["failures"]:
        print(f"  {f['label']} {f['source']}: {f.get('sqlstate') or ''} "
              f"{f.get('reason') or f['message']} | {(f.get('failing_statement') or '')[:110]}")
    p = d["payload"]
    if p:
        print("plan assumptions:")
        for a in p["assumptions"]:
            print("  -", a)
        print("values this migration writes:", [f"{v['table']}.{v['column']} := {v['value']}"
                                                 for v in p["written_values"]] or "(none)")
        print("up_sql:\n  " + p["up_sql"].replace("\n", "\n  "))
        print("postconditions:", [c["name"] for c in p["postconditions"]])
    if d.get("apply_result"):
        r = d["apply_result"]
        print(f"apply: {r['outcome']} ({r['reason']}); statements {r['statements_run']}")


def meta(sql: str) -> str:
    return subprocess.run(["docker", "compose", "exec", "-T", "copilot_meta", "psql", "-U", "copilot", "-d",
                           "copilot_meta", "-c", sql], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def main() -> int:
    w = Web()
    print("== 1. reset prod_local, plant order_items with orphans ==")
    print(reset_prod_local())
    for s in FK_FIXTURE:
        psql_super(s)
    rid = w.submit("add a foreign key from order_items.order_id to orders.id")
    d = w.wait(rid)
    show("FK request, first proposal", d)

    print(f"\n== 2. reject with feedback: {FEEDBACK!r} ==")
    d = w.decide(rid, "reject_with_feedback", feedback=FEEDBACK)
    show("revised proposal", d)
    if d["status"] != "awaiting approval":
        print("revised run did not reach approval; stopping")
        return 1

    print("\n== 3. approve the revised run ==")
    d = w.decide(rid, "approve", sql_hash=d["payload"]["sql_hash"])
    show("after approval", d)
    print(psql_super("SELECT conname, convalidated FROM pg_constraint WHERE conrelid = 'order_items'::regclass "
                     "AND contype = 'f'"))

    print("== 4. similar request on a different table (payments) ==")
    for s in PAYMENTS_FIXTURE:
        psql_super(s)
    rid2 = w.submit("add a foreign key from payments.order_id to orders.id")
    d2 = w.wait(rid2)
    show("payments FK, first attempt", d2)
    w.decide(rid2, "reject")
    print("(rejected after review so prod_local stays as the demo left it; nothing applied)")

    print("\n== 5. memory rows in copilot_meta ==")
    print(meta(f"SELECT run_id, outcome, approver, left(sql_hash, 12) AS sql_hash FROM copilot_ledger "
               f"WHERE run_id IN ('{rid}', '{rid2}') ORDER BY recorded_at"))
    print(meta(f"SELECT source, sqlstate, tables, text FROM copilot_lessons WHERE run_id = '{rid}' ORDER BY id"))
    print(reset_prod_local())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
