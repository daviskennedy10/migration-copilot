"""scripts/demo_trap.py offline checks. The live Gemini run is manual (evals/results/demo_trap_*.txt)."""

import importlib.util
from pathlib import Path

from copilot.config import Settings
from copilot.state import FailureFeedback

_spec = importlib.util.spec_from_file_location(
    "demo_trap", Path(__file__).resolve().parents[1] / "scripts" / "demo_trap.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


def test_missing_key_exits_2(capsys):
    assert demo.main([], settings=Settings(_env_file=None, gemini_model="m")) == 2
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().out


def test_prints_verify_failure_with_sqlstate(capsys):
    fb = FailureFeedback(attempt=1, source="sandbox", step="up", sqlstate="23502",
                         message="column contains null values", failing_statement="ALTER TABLE orders ...")
    demo._print_update("verify", {"verify_passed": False, "failures": [fb]}, {})
    out = capsys.readouterr().out
    assert "SQLSTATE 23502" in out and "ALTER TABLE orders" in out


def test_every_trap_has_teardown_for_its_setup():
    for name, trap in demo.TRAPS.items():
        assert bool(trap["setup"]) == bool(trap["teardown"]), name
