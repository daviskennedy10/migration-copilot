"""Eval knobs: a cache salt (so repeats are real samples) and a temperature setting."""

from copilot.llm import FakeLLM, request_hash
from tests.test_loop import FIXED, NO_NULLS, PASSED, FakeProve, _plan, _run_deps

ARGS = {"model": "m", "system": "s", "prompt": "p", "json_schema": None, "temperature": 0.7}


def test_salt_changes_the_cache_key_and_empty_salt_keeps_the_old_key():
    assert request_hash(**ARGS) == request_hash(**ARGS, salt="")
    assert request_hash(**ARGS, salt="run-1") != request_hash(**ARGS, salt="run-2")
    assert request_hash(**ARGS, salt="run-1") != request_hash(**ARGS)


def test_same_prompt_with_different_salt_is_a_new_call(tmp_path):
    llm = FakeLLM(["a", "b"], cache_dir=tmp_path, cache_salt="run-1")
    assert llm.generate("p", node="plan").text == "a"
    assert llm.generate("p", node="plan").cached is True
    llm.cache_salt = "run-2"
    assert llm.generate("p", node="plan").text == "b"


def test_plan_and_generate_use_the_temperature_setting(tmp_path):
    from langgraph.checkpoint.memory import InMemorySaver

    from copilot.graph import build_graph

    deps, llm = _run_deps(tmp_path, [_plan(NO_NULLS), FIXED], prove=FakeProve([PASSED]))
    deps.settings = deps.settings.model_copy(update={"llm_temperature": 0.7})
    build_graph(checkpointer=InMemorySaver(), deps=deps).invoke(
        {"request": "make orders.status NOT NULL", "run_id": "t"}, {"configurable": {"thread_id": "t"}})
    assert [c["temperature"] for c in llm.calls] == [0.7, 0.7]
