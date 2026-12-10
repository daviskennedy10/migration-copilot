"""Demo: the self-correction loop on prod_local with real Gemini (FR4, FR5, FR7, FR8, FR16).

    uv run python scripts/demo_trap.py                  # orders.status NOT NULL (23502 trap)
    uv run python scripts/demo_trap.py --trap fk        # foreign key with orphan rows (23503)
    uv run python scripts/demo_trap.py --trap missing   # reference to a table that does not exist
    uv run python scripts/demo_trap.py --trap all --no-cache

Runs intake -> introspect -> plan -> generate -> policy -> sandbox -> verify,
looping on failures, and stops BEFORE approval (interrupt_before), so nothing
is ever applied. Prints the attempt-by-attempt trace as it happens.

The fk and missing traps plant fixture tables in prod_local through
`docker compose exec prod_local psql -U postgres` (the container's own
superuser, not a copilot credential) and remove them afterwards.

Live Gemini calls belong only in demo scripts and the eval harness.
"""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from copilot.config import Settings, get_settings  # noqa: E402
from copilot.deps import Deps  # noqa: E402
from copilot.graph import build_graph  # noqa: E402
from copilot.llm import LLMConfigError, get_llm  # noqa: E402

TRAPS = {
    "notnull": {
        "request": "make orders.status NOT NULL",
        "setup": [],
        "teardown": [],
    },
    "fk": {
        "request": "add a foreign key from order_items.order_id to orders.id",
        # Created as copilot_writer so the apply role owns it (only an owner may ALTER a table).
        "setup": [
            "SET ROLE copilot_writer; CREATE TABLE order_items "
            "(id bigint PRIMARY KEY, order_id bigint, sku text NOT NULL, qty int NOT NULL)",
            "SET ROLE copilot_writer; INSERT INTO order_items VALUES (1, 1, 'A-1', 2), (2, 2, 'B-7', 1), "
            "(3, 3, 'A-1', 5), (4, 3, 'C-3', 1), (5, 4, 'B-7', 2), (6, 5, 'A-1', 1), (7, 6, 'C-3', 3), "
            "(8, 404, 'A-1', 1), (9, 777, 'B-7', 2)",
        ],
        "teardown": ["DROP TABLE IF EXISTS order_items"],
    },
    "missing": {
        "request": "add a region column to customers and fill it from the customer_regions lookup table",
        "setup": [],
        "teardown": [],
    },
}


def _superuser_psql(statements: list[str]) -> None:
    for stmt in statements:
        subprocess.run(["docker", "compose", "exec", "-T", "prod_local", "psql", "-U", "postgres", "-d", "shop",
                        "-v", "ON_ERROR_STOP=1", "-q", "-c", stmt], check=True, capture_output=True)


class _HostOnly(BaseSettings):
    """Host-side override, kept out of copilot.config so feature code never sees it."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    host_meta_database_url: str = ""  # plain str: this module is also loaded unregistered by tests


def _resolves(host: str) -> bool:
    try:
        socket.gethostbyname(host)
        return True
    except OSError:
        return False


def _host_meta_url(s: Settings) -> str:
    """HOST_META_DATABASE_URL (environment, then .env); else META_DATABASE_URL with
    copilot_meta:5432 swapped for its published port 127.0.0.1:5434."""
    url = _HostOnly().host_meta_database_url
    return url or s.meta_database_url.get_secret_value().replace("@copilot_meta:5432/", "@127.0.0.1:5434/")


def _host_reachable_settings(s: Settings) -> Settings:
    """From the host, prod_local:5432 is published on 127.0.0.1:5433 and copilot_meta on 127.0.0.1:5434."""
    update = {}
    if not _resolves("prod_local"):
        fix = s.prod_readonly_url.get_secret_value().replace("@prod_local:5432/", "@127.0.0.1:5433/")
        update["prod_readonly_url"] = SecretStr(fix)
    if not _resolves("copilot_meta"):
        update["meta_database_url"] = SecretStr(_host_meta_url(s))
    return s.model_copy(update=update) if update else s


def _indent(text: str, n: int = 6) -> str:
    return textwrap.indent(text.strip(), " " * n)


def _print_update(node: str, out: dict, state: dict) -> None:
    attempt = state.get("retry_count", 0) + 1
    if node == "introspect":
        snap = out["schema_snapshot"]
        print(f"introspect: {len(snap.row_counts)} tables {snap.row_counts}, schema hash {snap.schema_hash[:12]},"
              f" dump {snap.dump_ref[:12]} (by hash, not in state)")
    elif node == "plan":
        print(f"\n=== attempt {attempt} ===")
        p = out["plan"]
        print("  plan steps:")
        for s in p.steps:
            print(f"    - {s}")
        print("  postconditions:")
        for pc in p.postconditions:
            print(f"    - {pc.name}: {pc.sql}")
    elif node == "generate":
        if state.get("_last") == "policy":
            print(f"\n=== attempt {attempt} (regenerate after policy block; same plan) ===")
        print("  up_sql:")
        print(_indent(out["up_sql"]))
        print("  down_sql:")
        print(_indent(out["down_sql"]))
    elif node == "policy":
        if out.get("policy_passed"):
            print(f"  policy: pass (up {out['policy_verdict'].risk}, down {out['down_policy_verdict'].risk})")
        else:
            for f in out["failures"][len(state.get("failures", [])):]:
                print(f"  policy: BLOCKED {f.category} in {f.script}: {f.reason}")
                print(f"          statement: {f.failing_statement}")
    elif node == "sandbox":
        ev = out["sandbox_evidence"]
        if ev.success:
            print(f"  sandbox: PASS in {ev.duration_s}s; postconditions "
                  f"{[p.name for p in ev.postconditions if p.passed]}; down restores schema: "
                  f"{ev.schema_matches_after_down}; re-up ok")
            for e in ev.dml_effects:
                print(f"    {e.command} {e.table}: {e.rows_affected} of {e.table_rows} rows"
                      + ("  <-- FLAG: every row" if e.affects_all_rows else ""))
        else:
            print(f"  sandbox: FAIL at step '{ev.failed_step}'")
    elif node == "verify":
        if out.get("verify_passed"):
            print("  verify: PASS -> approval (paused here; nothing applied)")
        else:
            f = out["failures"][-1]
            code = f" SQLSTATE {f.sqlstate}" if f.sqlstate else ""
            print(f"  verify: FAIL{code}: {f.message}")
            if f.failing_statement:
                print(f"          statement: {f.failing_statement}")
            for pc in f.failed_postconditions:
                print(f"          postcondition: {pc}")
    elif node == "record":
        print("\n=== run ended ===")
        print(_indent(out["report"], 2))


def run_trap(name: str, settings: Settings, allow_destructive: bool = False) -> dict:
    trap = TRAPS[name]
    print(f"\n######## trap: {name} ########\nrequest: {trap['request']}")
    _superuser_psql(trap["teardown"])
    _superuser_psql(trap["setup"])
    try:
        deps = Deps(settings, llm=get_llm(settings))
        graph = build_graph(checkpointer=InMemorySaver(), deps=deps, interrupt_before=["approval"])
        state: dict = {}
        config = {"configurable": {"thread_id": uuid.uuid4().hex}}
        for chunk in graph.stream({"request": trap["request"], "database_id": "prod_local",
                                   "allow_destructive": allow_destructive}, config,
                                  stream_mode="updates"):
            for node, out in chunk.items():
                if not isinstance(out, dict):
                    continue
                _print_update(node, out, state)
                state.update(out)
                state["_last"] = node
    finally:
        _superuser_psql(trap["teardown"])
    print("\n  trace lines (FR16):")
    for line in deps.tracer.lines:
        if line["event"] == "node":
            print(f"    node={line['node']:<10} attempt={line['attempt']} outcome={line['outcome']:<8}"
                  f" tokens={line['tokens']:<5} ms={line['ms']}")
        else:
            print(f"    {line['event']}: " + ", ".join(f"{k}={v}" for k, v in line.items()
                                                     if k not in ("ts", "event", "run_id")))
    status = state.get("run_status")
    print(f"\n  result: {status}; attempts used {state.get('retry_count', 0) + (1 if state.get('verify_passed') else 0)}"
          f"; tokens {state.get('tokens_used', 0)}")
    return state


def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--trap", choices=[*TRAPS, "all"], default="notnull")
    ap.add_argument("--no-cache", action="store_true", help="bypass the LLM disk cache")
    ap.add_argument("--allow-destructive", action="store_true",
                    help="the human's submission-time permission for destructive up SQL (run becomes elevated)")
    args = ap.parse_args(argv)

    settings = _host_reachable_settings(settings or get_settings())
    if args.no_cache:
        settings = settings.model_copy(update={"llm_cache_dir": ""})
    try:
        get_llm(settings)
    except LLMConfigError as exc:
        print(f"config error: {exc}")
        return 2
    names = list(TRAPS) if args.trap == "all" else [args.trap]
    results = {name: run_trap(name, settings, args.allow_destructive) for name in names}
    print("\n######## summary ########")
    for name, st in results.items():
        print(f"  {name:<8} status={st.get('run_status')} failures={len(st.get('failures', []))}"
              f" first_try={'yes' if st.get('verify_passed') and not st.get('failures') else 'no'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
