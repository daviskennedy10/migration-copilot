"""The README's Capability to Code Map points at real files, ranges and symbols."""

from pathlib import Path

from scripts.check_capability_map import ROOT, check


def test_readme_map_is_valid():
    assert check() == []


def test_checker_catches_bad_paths_ranges_and_symbols(tmp_path):
    text = (ROOT / "README.md").read_text()
    bad = (text.replace("`copilot/db/roles.py:23-36`", "`copilot/db/nope.py:23-36`")
               .replace("`web/auth.py:32-63`", "`web/auth.py:32-9999`")
               .replace("`sql_hash`, `apply`", "`sql_hashh`, `apply`"))
    p = tmp_path / "README.md"
    p.write_text(bad)
    problems = check(p)
    assert any("missing file copilot/db/nope.py" in x for x in problems)
    assert any("outside the file" in x for x in problems)
    assert any("`sql_hashh` is not defined" in x for x in problems)


def test_symbol_must_be_inside_the_cited_range(tmp_path):
    text = (ROOT / "README.md").read_text().replace("`copilot/approval.py:30-31`", "`copilot/approval.py:1-20`")
    p = tmp_path / "README.md"
    p.write_text(text)
    assert any("`sql_hash` is not defined inside" in x for x in check(p))
