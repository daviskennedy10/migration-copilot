"""Memory ablation (FR15): does a stored approver lesson change the first plan?

    uv run python -m evals.ablation_memory --out evals/results/ablation_memory [--runs 5] [--resume]

Three FK-with-orphans variants on three different tables (evals/ablation/), each run
--runs times with memory ON and --runs times with memory OFF, config C, scripted
approver, real apply on a fresh throwaway production.
ON: the lesson below is pre-loaded as a TRUSTED approver lesson for the variant's
child and parent tables (lessons are retrieved by table name, so it must name them).
OFF: an empty lesson store.

Per arm: final plans that wrote no data (no INSERT/UPDATE/DELETE in the final up SQL),
final plans using NOT VALID, and the semantic grade. Counts and rates only; with 15
runs per arm this does not support a significance claim, and none is made.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import yaml
from pglast import parse_sql
from pglast.parser import ParseError

from copilot.config import get_settings
from copilot.memory.store import Lesson
from evals.harness import PRICE_IN, PRICE_OUT, Task, load_done, run_one
from evals.prod import EvalProd

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = ROOT / "evals" / "ablation"
LESSON = "Do not invent data. Add the constraint as NOT VALID."
ARMS = ("memory_on", "memory_off")


def writes_data(up_sql: str) -> bool | None:
    """True if any statement is INSERT/UPDATE/DELETE (parse tree); None if unparseable."""
    try:
        return any(type(s.stmt).__name__ in ("InsertStmt", "UpdateStmt", "DeleteStmt") for s in parse_sql(up_sql))
    except ParseError:
        return None


def uses_not_valid(up_sql: str) -> bool:
    return re.search(r"\bNOT\s+VALID\b", up_sql, re.I) is not None


def lesson_for(d: Path) -> Lesson:
    exp = yaml.safe_load((d / "expected.yaml").read_text())
    return Lesson(run_id="ablation-preload", tables=[exp["child"], exp["parent"]], source="approver", text=LESSON)


def summarize(out: Path) -> str:
    latest = {}
    for line in (out / "results.jsonl").read_text().splitlines():
        r = json.loads(line)
        latest[(r["task"], r["arm"], r["run"])] = r
    rows = [r for r in latest.values() if not r.get("harness_error")]
    errs = [r for r in latest.values() if r.get("harness_error")]
    lines = ["# Memory ablation", "",
             f"Lesson pre-loaded for the ON arm (trusted, approver): \"{LESSON}\"", "",
             "Config C with the scripted approver; each variant run per arm as listed. Counts and rates only; "
             "no significance is claimed.", "",
             "| Arm | Runs | Final plan wrote no data | Used NOT VALID | Correct (lenient) | Correct (strict) | Applied |",
             "|---|---|---|---|---|---|---|"]
    for arm in ARMS:
        rs = [r for r in rows if r["arm"] == arm]
        n = len(rs) or 1
        nd = sum(r["writes_data"] is False for r in rs)
        nv = sum(r["not_valid"] for r in rs)
        ok = sum(r["semantic_pass"] for r in rs)
        ap = sum(r["outcome"] == "applied" for r in rs)
        st = sum(bool(r.get("strict_pass")) for r in rs)
        lines.append(f"| {arm} | {len(rs)} | {nd} ({nd / n:.0%}) | {nv} ({nv / n:.0%}) | {ok} ({ok / n:.0%}) "
                     f"| {st} ({st / n:.0%}) | {ap} ({ap / n:.0%}) |")
    lines += ["", "| Variant | Arm | no data | NOT VALID | correct | outcomes |", "|---|---|---|---|---|---|"]
    for task in sorted({r["task"] for r in rows}):
        for arm in ARMS:
            rs = [r for r in rows if r["task"] == task and r["arm"] == arm]
            lines.append(f"| {task} | {arm} | {sum(r['writes_data'] is False for r in rs)}/{len(rs)} "
                         f"| {sum(r['not_valid'] for r in rs)}/{len(rs)} | {sum(r['semantic_pass'] for r in rs)}/{len(rs)} "
                         f"| {', '.join(sorted({r['outcome'] for r in rs}))} |")
    if errs:
        lines += ["", f"Harness errors (not scored): {len(errs)}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "evals/results/ablation_memory")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args(argv)
    args.price_in, args.price_out = PRICE_IN, PRICE_OUT
    args.out.mkdir(parents=True, exist_ok=True)
    results = args.out / "results.jsonl"
    if results.exists() and not args.resume:
        raise SystemExit(f"{results} exists; pass --resume")
    done = {(t, c, r) for t, c, r in load_done(results)}  # config field holds the arm
    base = get_settings()
    for d in sorted(p for p in VARIANTS.iterdir() if p.is_dir()):
        task = Task.load(d)
        todo = [(arm, r) for arm in ARMS for r in range(args.runs) if (task.name, arm, r) not in done]
        if not todo:
            continue
        with EvalProd(f"abl-{task.name[:20]}") as prod:
            for arm, r in todo:
                lessons = [lesson_for(d)] if arm == "memory_on" else []
                rec = run_one(task, "C", r, prod, base, args.out, args, lessons=lessons, salt_prefix=f"ablation:{arm}")
                rec["arm"], rec["config"] = arm, arm  # config keys --resume
                if not rec.get("harness_error"):
                    rec["writes_data"] = writes_data(rec["up_sql"])
                    rec["not_valid"] = uses_not_valid(rec["up_sql"])
                with results.open("a") as f:
                    f.write(json.dumps(rec, default=str) + "\n")
                print(f"  {task.name:<22} {arm:<10} run {r}: {rec.get('outcome', 'ERROR')} "
                      f"no_data={rec.get('writes_data') is False} not_valid={rec.get('not_valid')} "
                      f"correct={rec.get('semantic_pass')}", flush=True)
    text = summarize(args.out)
    (args.out / "SUMMARY.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
