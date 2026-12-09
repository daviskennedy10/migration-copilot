"""Check the Capability to Code Map in README.md against the code. Exit 1 on any problem.

The map is the table between <!-- capability-map:start --> and <!-- capability-map:end -->.
For each row:
- every `path:START-END` in the Source column must name an existing file, and the range
  must lie inside it;
- every `symbol` in the Key Class / Function column must be DEFINED inside one of the
  row's ranges: a def/class/assignment for .py files (dotted names like `Sandbox._start`
  check the last part), or literal text for other files.

    uv run python scripts/check_capability_map.py
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REF = re.compile(r"`([\w./-]+):(\d+)-(\d+)`")
SYMBOL = re.compile(r"`([A-Za-z_][\w.]*)`")


def definitions(path: Path) -> dict[str, list[tuple[int, int]]]:
    """name -> spans of its def/class/assignment anywhere in the module."""
    out: dict[str, list[tuple[int, int]]] = {}
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.setdefault(node.name, []).append((node.lineno, node.end_lineno or node.lineno))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    out.setdefault(t.id, []).append((node.lineno, node.end_lineno or node.lineno))
    return out


def rows(readme: str) -> list[list[str]]:
    m = re.search(r"<!-- capability-map:start -->(.*?)<!-- capability-map:end -->", readme, re.S)
    if not m:
        raise SystemExit("README.md has no capability-map markers")
    lines = [ln for ln in m.group(1).strip().splitlines() if ln.startswith("|")]
    return [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines[2:]]  # skip header + rule


def check(readme_path: Path = ROOT / "README.md") -> list[str]:
    problems: list[str] = []
    table = rows(readme_path.read_text())
    if not table:
        return ["capability map is empty"]
    for cells in table:
        if len(cells) != 5:
            problems.append(f"row does not have 5 columns: {cells[:2]}")
            continue
        category, _, source, key, _ = cells
        refs = [(p, int(a), int(b)) for p, a, b in REF.findall(source)]
        if not refs:
            problems.append(f"{category}: no `path:start-end` reference")
        valid = []
        for path, a, b in refs:
            f = ROOT / path
            if not f.is_file():
                problems.append(f"{category}: missing file {path}")
                continue
            n = len(f.read_text().splitlines())
            if not (1 <= a <= b <= n):
                problems.append(f"{category}: {path}:{a}-{b} is outside the file (1-{n})")
                continue
            valid.append((f, a, b))
        for sym in SYMBOL.findall(key):
            name = sym.split(".")[-1]
            found = False
            for f, a, b in valid:
                if f.suffix == ".py":
                    found = any(a <= s and e <= b for s, e in definitions(f).get(name, []))
                else:
                    found = name in "\n".join(f.read_text().splitlines()[a - 1:b])
                if found:
                    break
            if not found:
                problems.append(f"{category}: `{sym}` is not defined inside any cited range")
    return problems


def main() -> int:
    problems = check()
    for p in problems:
        print("FAIL", p)
    table = rows((ROOT / "README.md").read_text())
    print(f"{len(table)} rows checked, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
