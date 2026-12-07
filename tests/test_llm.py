"""LLM client tests (FR4, FR5, FR16; guardrail 6 inputs). No network: FakeLLM and a stub Gemini client."""

import json
from types import SimpleNamespace

import pytest
from google.genai import errors

from copilot.config import Settings
from copilot.llm import (
    FakeLLM,
    GeminiLLM,
    LLMConfigError,
    LLMError,
    TransientLLMError,
    get_llm,
    request_hash,
)


def _lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


# --------------------------------------------------------------------------
# FakeLLM: deterministic, free, records calls
# --------------------------------------------------------------------------


def test_fake_returns_scripted_responses_in_order_and_records_calls():
    llm = FakeLLM(["first", "second"])
    assert llm.generate("p1", system="s", node="plan").text == "first"
    assert llm.generate("p2", node="generate").text == "second"
    assert [(c["node"], c["prompt"], c["system"]) for c in llm.calls] == [("plan", "p1", "s"), ("generate", "p2", "")]
    with pytest.raises(LLMError, match="no scripted response"):
        llm.generate("p3")


def test_fake_accepts_a_function_of_the_prompt():
    llm = FakeLLM(lambda system, prompt: prompt.upper())
    r = llm.generate("hello")
    assert r.text == "HELLO"
    assert r.model == "fake"
    assert r.input_tokens > 0 and r.output_tokens > 0


# --------------------------------------------------------------------------
# Disk cache keyed by request hash
# --------------------------------------------------------------------------


def test_request_hash_covers_every_input():
    base = dict(model="m", system="s", prompt="p", json_schema=None, temperature=0.0)
    h = request_hash(**base)
    assert len(h) == 64
    assert request_hash(**base) == h
    for change in ({"model": "m2"}, {"system": "s2"}, {"prompt": "p2"},
                   {"json_schema": {"type": "object"}}, {"temperature": 0.5}):
        assert request_hash(**{**base, **change}) != h


def test_identical_request_is_served_from_disk_cache(tmp_path):
    llm = FakeLLM(["answer"], cache_dir=tmp_path / "cache")
    first = llm.generate("same prompt", system="sys")
    second = llm.generate("same prompt", system="sys")  # no scripted response left: must be cached
    assert (first.cached, second.cached) == (False, True)
    assert second.text == "answer"
    assert second.request_hash == first.request_hash
    assert (tmp_path / "cache" / f"{first.request_hash}.json").exists()
    assert len(llm.calls) == 1


def test_cache_survives_a_new_client_instance(tmp_path):
    FakeLLM(["persisted"], cache_dir=tmp_path).generate("p")
    assert FakeLLM([], cache_dir=tmp_path).generate("p").text == "persisted"


def test_failures_are_not_cached(tmp_path):
    llm = FakeLLM([LLMError("bad request")], cache_dir=tmp_path)
    with pytest.raises(LLMError):
        llm.generate("p")
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# Retry with exponential backoff
# --------------------------------------------------------------------------


def test_transient_errors_are_retried_with_exponential_backoff():
    sleeps = []
    llm = FakeLLM([TransientLLMError("429"), TransientLLMError("503"), "ok"],
                  sleep=sleeps.append, jitter=lambda: 0.0, backoff_base_s=1.0, backoff_max_s=30.0)
    r = llm.generate("p")
    assert r.text == "ok"
    assert r.attempts == 3
    assert sleeps == [1.0, 2.0]


def test_backoff_is_capped():
    sleeps = []
    llm = FakeLLM([TransientLLMError("x")] * 5 + ["ok"], max_attempts=6,
                  sleep=sleeps.append, jitter=lambda: 0.0, backoff_base_s=1.0, backoff_max_s=5.0)
    llm.generate("p")
    assert sleeps == [1.0, 2.0, 4.0, 5.0, 5.0]


def test_gives_up_after_max_attempts(tmp_path):
    sleeps = []
    trace = tmp_path / "trace.jsonl"
    llm = FakeLLM([TransientLLMError("429")] * 3, max_attempts=3, sleep=sleeps.append,
                  jitter=lambda: 0.0, trace_path=trace)
    with pytest.raises(LLMError, match="after 3 attempts"):
        llm.generate("p", node="plan")
    assert len(sleeps) == 2
    [line] = _lines(trace)
    assert (line["outcome"], line["attempts"], line["node"]) == ("error", 3, "plan")


def test_non_transient_error_is_not_retried():
    sleeps = []
    llm = FakeLLM([LLMError("invalid argument"), "never"], sleep=sleeps.append)
    with pytest.raises(LLMError, match="invalid argument"):
        llm.generate("p")
    assert sleeps == []


# --------------------------------------------------------------------------
# JSONL trace: tokens and latency, never the prompt text
# --------------------------------------------------------------------------


def test_every_call_is_logged_to_jsonl(tmp_path):
    trace = tmp_path / "results" / "llm_calls.jsonl"
    ticks = iter([10.0, 10.25, 20.0, 20.001])
    llm = FakeLLM(["one"], trace_path=trace, cache_dir=tmp_path / "c", clock=lambda: next(ticks))
    llm.generate("secret prompt", node="plan")
    llm.generate("secret prompt", node="plan")  # cache hit
    first, second = _lines(trace)
    assert set(first) >= {"ts", "node", "model", "request_hash", "input_tokens", "output_tokens",
                          "latency_ms", "cached", "attempts", "outcome"}
    assert (first["latency_ms"], first["cached"], first["outcome"]) == (250, False, "ok")
    assert (second["latency_ms"], second["cached"]) == (1, True)
    assert first["input_tokens"] > 0
    assert "secret prompt" not in trace.read_text()


# --------------------------------------------------------------------------
# GeminiLLM against a stub SDK client
# --------------------------------------------------------------------------


class StubModels:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def generate_content(self, *, model, contents, config=None):
        self.requests.append({"model": model, "contents": contents, "config": config})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _response(text, prompt_tokens=12, output_tokens=5, thoughts=3):
    usage = SimpleNamespace(prompt_token_count=prompt_tokens, candidates_token_count=output_tokens,
                            thoughts_token_count=thoughts)
    return SimpleNamespace(text=text, usage_metadata=usage)


def _gemini(outcomes, **kw):
    stub = SimpleNamespace(models=StubModels(outcomes))
    settings = Settings(_env_file=None, gemini_api_key="k", gemini_model="gemini-test-model")
    kw = {"cache_dir": None, "trace_path": None, **kw}  # never touch the repo cache or trace
    return GeminiLLM(settings, client=stub, sleep=lambda s: None, jitter=lambda: 0.0, **kw), stub.models


def test_gemini_maps_request_and_usage():
    llm, models = _gemini([_response('{"ok": true}')])
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    r = llm.generate("prompt", system="be careful", json_schema=schema, temperature=0.2)
    [req] = models.requests
    assert req["model"] == "gemini-test-model"
    assert req["contents"] == "prompt"
    assert req["config"].system_instruction == "be careful"
    assert req["config"].temperature == 0.2
    assert req["config"].response_mime_type == "application/json"
    assert req["config"].response_json_schema == schema
    assert (r.text, r.input_tokens, r.output_tokens) == ('{"ok": true}', 12, 8)  # thinking tokens bill as output


@pytest.mark.parametrize("code", [429, 500, 503])
def test_gemini_retries_rate_limits_and_server_errors(code):
    llm, models = _gemini([errors.APIError(code, {"error": {"code": code, "message": "x"}}), _response("ok")])
    assert llm.generate("p").attempts == 2


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_gemini_does_not_retry_client_errors(code):
    llm, models = _gemini([errors.APIError(code, {"error": {"code": code, "message": "nope"}}), _response("x")])
    with pytest.raises(LLMError):
        llm.generate("p")
    assert len(models.requests) == 1


def test_get_llm_requires_key_and_model():
    with pytest.raises(LLMConfigError, match="GEMINI_API_KEY"):
        get_llm(Settings(_env_file=None, gemini_model="m"))
    with pytest.raises(LLMConfigError, match="GEMINI_MODEL"):
        get_llm(Settings(_env_file=None, gemini_api_key="k"))
