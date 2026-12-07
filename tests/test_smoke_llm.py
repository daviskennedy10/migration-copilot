"""scripts/smoke_llm.py tests: offline only (FakeLLM / missing config). The live run is manual."""

import importlib.util
from pathlib import Path

from copilot.config import Settings
from copilot.llm import FakeLLM

_spec = importlib.util.spec_from_file_location(
    "smoke_llm", Path(__file__).resolve().parents[1] / "scripts" / "smoke_llm.py")
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)


def test_missing_config_exits_2_with_a_clear_message(capsys):
    code = smoke.main([], settings=Settings(_env_file=None))
    assert code == 2
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().err


def test_round_trip_and_cache_hit_with_fake_llm(tmp_path, capsys):
    llm = FakeLLM(['{"status": "ok"}'], cache_dir=tmp_path)
    assert smoke.main([], llm=llm) == 0
    out = capsys.readouterr().out
    assert '"status": "ok"' in out
    assert "cached=False" in out and "cached=True" in out
    assert len(llm.calls) == 1  # the second call was served from the cache


def test_wrong_answer_fails(tmp_path, capsys):
    assert smoke.main([], llm=FakeLLM(["not json"], cache_dir=tmp_path)) == 1
    assert "FAIL" in capsys.readouterr().err
