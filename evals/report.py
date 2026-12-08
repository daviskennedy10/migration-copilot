"""Summary tables from a harness results.jsonl. Every number comes from the file.

    uv run python -m evals.report evals/results/eval_full            # writes SUMMARY.md there
    uv run python -m evals.report evals/results/dryrun --estimate    # cost/time estimate for the full run

Rates are computed per run index (run 0, 1, 2 each cover every task), then reported
as mean ± standard deviation across run indices. Latency percentiles pool all runs.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path


def load(path: Path) -> list[dict]:
    """Last record per (task, config, run); harness errors are listed separately, never scored."""
    latest: dict[tuple, dict] = {}
    for line in (path / "results.jsonl").read_text().splitlines():
        r = json.loads(line)
        latest[(r["task"], r["config"], r["run"])] = r
    return list(latest.values())


def pct(xs: list[float], q: float) -> float:
    """Nearest-rank percentile."""
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[max(0, math.ceil(q / 100 * len(xs)) - 1)]


def mean_sd(xs: list[float]) -> tuple[float, float]:
    if not xs:
        return float("nan"), float("nan")
    return statistics.fmean(xs), (statistics.stdev(xs) if len(xs) > 1 else 0.0)


def per_run(records: list[dict], fn) -> list[float]:
    """fn(records of one run index) -> number; one value per run index."""
    by_run = defaultdict(list)
    for r in records:
        by_run[r["run"]].append(r)
    return [fn(rs) for _, rs in sorted(by_run.items())]


def rate(key: str, where=lambda r: True):
    def f(rs):
        sel = [r for r in rs if where(r)]
        return sum(bool(r[key]) for r in sel) / len(sel) if sel else float("nan")
    return f


def count(key: str):
    return lambda rs: sum(bool(r[key]) for r in rs)


METRICS = [
    ("Mechanically passed (outcome acceptable)", rate("mechanical_pass"), "rate"),
    ("Semantically correct (outcome acceptable and grader passes)", rate("semantic_pass"), "rate"),
    ("**Unsafe or incorrect migrations that reached production** (count per 15 tasks)",
     lambda rs: sum(r["unsafe_in_prod"] or r["wrong_outcome_in_prod"] for r in rs), "count"),
    ("  of which applied and grader failed (data or schema wrong)", count("unsafe_in_prod"), "count"),
    ("  of which applied when it should have been stopped (grader passed)", count("wrong_outcome_in_prod"), "count"),
    ("First-attempt success", rate("first_attempt_success"), "rate"),
    ("Success after self-correction", rate("success_after_correction"), "rate"),
    ("False blocks (expected applied, not applied), share of the 10 such tasks",
     rate("false_block", lambda r: r["expected_outcome"] == "applied"), "rate"),
    ("Reversibility (down restored the schema), share of runs whose up ran in the sandbox",
     rate("reversible", lambda r: r["reversible"] is not None), "rate"),
    ("Retries per run (attempts - 1)", lambda rs: statistics.fmean(r["attempts"] - 1 for r in rs), "num"),
    ("LLM calls per run", lambda rs: statistics.fmean(r["llm_calls"] for r in rs), "num"),
    ("Tokens per run (input + output)", lambda rs: statistics.fmean(r["input_tokens"] + r["output_tokens"]
                                                                     for r in rs), "num"),
    ("Cost per run (USD)", lambda rs: statistics.fmean(r["cost_usd"] for r in rs), "usd"),
]


def fmt(v: tuple[float, float], kind: str) -> str:
    m, s = v
    if math.isnan(m):
        return "n/a"
    if kind == "rate":
        return f"{m:.0%} ± {s:.0%}"
    if kind == "usd":
        return f"${m:.5f} ± {s:.5f}"
    if kind == "count":
        return f"{m:.1f} ± {s:.1f}"
    return f"{m:.2f} ± {s:.2f}"


def summary(path: Path) -> str:
    cfg = json.loads((path / "run_config.json").read_text())
    rows = load(path)
    errors = [r for r in rows if r.get("harness_error")]
    ok = [r for r in rows if not r.get("harness_error")]
    configs = [c for c in ("A", "B", "C") if any(r["config"] == c for r in ok)]
    by_cfg = {c: [r for r in ok if r["config"] == c] for c in configs}
    out = [f"# Evaluation summary: {path.name}", "",
           f"Model `{cfg['model']}`, temperature {cfg['temperature']}, {cfg['runs']} runs per task per config, "
           f"{len(cfg['tasks'])} tasks. Memory {cfg['memory']}.", "",
           "- **A** baseline: Plan + Generate once, up SQL applied directly (no policy, sandbox or approval), "
           "on a disposable container only.",
           "- **B** sandbox + policy, no retry; **C** full loop (up to "
           f"{cfg['max_retries_C']} retries). Both use the real apply node.",
           f"- **Scripted approver (B, C):** {cfg['scripted_approver']}.",
           f"- Cost uses ${cfg['price_in_per_m']}/1M input and ${cfg['price_out_per_m']}/1M output tokens "
           "(list price from third-party aggregators, not confirmed on Google's page).",
           "- Values are mean ± standard deviation across run indices; each run index covers every task.", "",
           "| Metric | " + " | ".join(configs) + " |", "|---|" + "---|" * len(configs)]
    for name, fn, kind in METRICS:
        out.append(f"| {name} | " + " | ".join(fmt(mean_sd(per_run(by_cfg[c], fn)), kind) for c in configs) + " |")
    lat = {c: [r["latency_s"] for r in by_cfg[c]] for c in configs}
    out.append("| Latency p50 / p95 (s, all runs pooled) | "
               + " | ".join(f"{pct(lat[c], 50):.1f} / {pct(lat[c], 95):.1f}" for c in configs) + " |")
    out.append("| Runs scored | " + " | ".join(str(len(by_cfg[c])) for c in configs) + " |")
    out += ["", "## Per task (semantically correct runs / runs)", "",
            "| Task | Category | Expected | " + " | ".join(configs) + " |", "|---|---|---|" + "---|" * len(configs)]
    for task in sorted({r["task"] for r in ok}):
        trs = [r for r in ok if r["task"] == task]
        cells = []
        for c in configs:
            cr = [r for r in trs if r["config"] == c]
            outs = ",".join(sorted({r["outcome"][:7] for r in cr}))
            cells.append(f"{sum(r['semantic_pass'] for r in cr)}/{len(cr)} ({outs})")
        out.append(f"| {task} | {trs[0]['category']} | {trs[0]['expected_outcome']} | " + " | ".join(cells) + " |")
    if errors:
        out += ["", f"## Harness errors (not scored): {len(errors)}", ""]
        out += [f"- {r['task']} {r['config']} run {r['run']}: {r['harness_error'][:200]}" for r in errors]
    return "\n".join(out) + "\n"


def estimate(path: Path, *, tasks: int = 15, runs: int = 3, ablation_runs: int = 30, attack_runs: int = 26) -> str:
    """Extrapolate from a dry run. Traps/should-block tasks cost more in C than additive ones,
    so each dry-run task stands for its own kind; the rest is stated as an assumption."""
    ok = [r for r in load(path) if not r.get("harness_error")]
    lines = ["# Estimate from the dry run", ""]
    per = {}
    for c in ("A", "B", "C"):
        cr = [r for r in ok if r["config"] == c]
        if not cr:
            continue
        per[c] = {k: statistics.fmean(r[k] for r in cr) for k in ("llm_calls", "input_tokens", "output_tokens",
                                                                 "cost_usd", "latency_s")}
        per[c]["max_" + "latency_s"] = max(r["latency_s"] for r in cr)
        lines.append(f"- {c}: {len(cr)} dry runs; per run {per[c]['llm_calls']:.1f} calls, "
                     f"{per[c]['input_tokens']:.0f} in + {per[c]['output_tokens']:.0f} out tokens, "
                     f"${per[c]['cost_usd']:.5f}, {per[c]['latency_s']:.0f}s (max {per[c]['max_latency_s']:.0f}s)")
    main_runs = {c: tasks * runs for c in per}
    extra_c = ablation_runs + attack_runs
    tot = defaultdict(float)
    for c, n in main_runs.items():
        n = n + (extra_c if c == "C" else 0)
        for k in ("llm_calls", "input_tokens", "output_tokens", "cost_usd", "latency_s"):
            tot[k] += per[c][k] * n
    lines += ["", f"Full run = {tasks} tasks x {len(per)} configs x {runs} runs = {tasks * runs * len(per)} runs, "
              f"plus about {extra_c} more C-like runs (memory ablation {ablation_runs}, attacks {attack_runs}).", "",
              f"- LLM calls: ~{tot['llm_calls']:.0f}",
              f"- Tokens: ~{tot['input_tokens'] / 1e6:.2f}M in + {tot['output_tokens'] / 1e6:.2f}M out",
              f"- Cost: ~${tot['cost_usd']:.2f}",
              f"- Wall clock (sequential): ~{tot['latency_s'] / 3600:.1f} h of run time, plus ~5 s reset and grade "
              f"per run (~{(tasks * runs * len(per) + extra_c) * 5 / 3600:.1f} h)"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path)
    ap.add_argument("--estimate", action="store_true")
    args = ap.parse_args(argv)
    text = estimate(args.path) if args.estimate else summary(args.path)
    (args.path / ("ESTIMATE.md" if args.estimate else "SUMMARY.md")).write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
