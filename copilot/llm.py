"""Swappable LLM client (FR4, FR5; FR16 trace lines; inputs to guardrail 6 budgets).

Every client shares one generate() path:
- disk cache keyed by the SHA256 of (model, system, prompt, JSON schema,
  temperature), so identical calls are free and repeatable (PRD: eval rate limits);
- retry with capped exponential backoff and jitter, for transient errors only;
- one JSONL trace line per call with tokens, latency, attempts and outcome.
  The prompt text is never logged, only its hash, because prompts carry schema
  and data from the target database.

GeminiLLM talks to the Gemini API. FakeLLM returns scripted text so unit tests
are deterministic and free. The model name comes from GEMINI_MODEL and is never
hard-coded: verify it with `scripts/smoke_llm.py --list-models`.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from copilot.config import Settings, get_settings


class LLMError(RuntimeError):
    """A call failed and will not be retried (or retries ran out)."""


class TransientLLMError(LLMError):
    """A failure worth retrying (rate limit, server error, timeout)."""


class LLMConfigError(LLMError):
    """The client cannot be built from the current settings."""


class LLMResponse(BaseModel):
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cached: bool
    attempts: int
    request_hash: str


class LLM(Protocol):
    def generate(self, prompt: str, *, system: str = "", node: str = "",
                 json_schema: dict | None = None, temperature: float = 0.0) -> LLMResponse: ...


def request_hash(*, model: str, system: str, prompt: str, json_schema: dict | None, temperature: float,
                 salt: str = "") -> str:
    payload = {"model": model, "system": system, "prompt": prompt, "json_schema": json_schema,
               "temperature": temperature}
    if salt:  # eval runs salt with the run index so repeats are independent samples
        payload["salt"] = salt
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class BaseLLM:
    """Cache, retry and trace logic shared by every client."""

    model: str

    def __init__(
        self,
        *,
        cache_dir: str | Path | None = None,
        trace_path: str | Path | None = None,
        max_attempts: int = 5,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
        cache_salt: str = "",
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.perf_counter,
    ):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.trace_path = Path(trace_path) if trace_path else None
        self.max_attempts = max_attempts
        self.backoff_base_s = backoff_base_s
        self.backoff_max_s = backoff_max_s
        self.cache_salt = cache_salt
        self._sleep, self._jitter, self._clock = sleep, jitter, clock

    # Subclasses implement these two.
    def _complete(self, system: str, prompt: str, json_schema: dict | None,
                  temperature: float) -> tuple[str, int, int]:
        raise NotImplementedError

    def _is_transient(self, exc: Exception) -> bool:
        return isinstance(exc, TransientLLMError)

    def generate(self, prompt: str, *, system: str = "", node: str = "",
                 json_schema: dict | None = None, temperature: float = 0.0) -> LLMResponse:
        key = request_hash(model=self.model, system=system, prompt=prompt,
                           json_schema=json_schema, temperature=temperature, salt=self.cache_salt)
        started = self._clock()
        cached = self._cache_get(key)
        if cached is not None:
            resp = cached.model_copy(update={"cached": True, "attempts": 0,
                                             "latency_ms": self._elapsed_ms(started)})
            self._trace(node, resp, outcome="ok")
            return resp

        attempts = 0
        while True:
            attempts += 1
            try:
                text, in_tok, out_tok = self._complete(system, prompt, json_schema, temperature)
                break
            except Exception as exc:  # classified below; non-transient errors are not retried
                transient = self._is_transient(exc)
                if transient and attempts < self.max_attempts:
                    self._sleep(self._backoff(attempts))
                    continue
                error = f"{type(exc).__name__}: {exc}"
                if transient:
                    error = f"gave up after {attempts} attempts: {error}"
                self._trace(node, None, outcome="error", key=key, attempts=attempts,
                            latency_ms=self._elapsed_ms(started), error=error)
                raise exc if isinstance(exc, LLMError) and not transient else LLMError(error) from exc

        resp = LLMResponse(text=text, model=self.model, input_tokens=in_tok, output_tokens=out_tok,
                           latency_ms=self._elapsed_ms(started), cached=False, attempts=attempts,
                           request_hash=key)
        self._cache_put(key, resp)
        self._trace(node, resp, outcome="ok")
        return resp

    def _backoff(self, attempt: int) -> float:
        delay = min(self.backoff_max_s, self.backoff_base_s * 2 ** (attempt - 1))
        return min(self.backoff_max_s, delay + self._jitter() * self.backoff_base_s * 0.5)

    def _elapsed_ms(self, started: float) -> int:
        return round((self._clock() - started) * 1000)

    def _cache_get(self, key: str) -> LLMResponse | None:
        if self.cache_dir is None:
            return None
        path = self.cache_dir / f"{key}.json"
        return LLMResponse.model_validate_json(path.read_text()) if path.exists() else None

    def _cache_put(self, key: str, resp: LLMResponse) -> None:
        if self.cache_dir is None:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_dir / f"{key}.json.tmp"
        tmp.write_text(resp.model_dump_json())
        tmp.replace(self.cache_dir / f"{key}.json")  # atomic: no half-written cache entries

    def _trace(self, node: str, resp: LLMResponse | None, *, outcome: str, key: str = "",
               attempts: int = 0, latency_ms: int = 0, error: str | None = None) -> None:
        if self.trace_path is None:
            return
        line: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "node": node,
            "model": self.model,
            "request_hash": resp.request_hash if resp else key,
            "input_tokens": resp.input_tokens if resp else 0,
            "output_tokens": resp.output_tokens if resp else 0,
            "latency_ms": resp.latency_ms if resp else latency_ms,
            "cached": resp.cached if resp else False,
            "attempts": resp.attempts if resp else attempts,
            "outcome": outcome,
        }
        if error:
            line["error"] = error
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self.trace_path.open("a") as f:
            f.write(json.dumps(line) + "\n")


class FakeLLM(BaseLLM):
    """Deterministic stand-in for unit tests: scripted strings, exceptions, or a function.

    Token counts are estimated (4 characters per token) so budget code is testable.
    """

    def __init__(self, responses: list[str | Exception] | Callable[[str, str], str],
                 model: str = "fake", **kwargs: Any):
        super().__init__(**kwargs)
        self.model = model
        self._responses = responses if callable(responses) else list(responses)
        self.calls: list[dict[str, Any]] = []

    def _complete(self, system, prompt, json_schema, temperature):
        self.calls.append({"system": system, "prompt": prompt, "json_schema": json_schema,
                           "temperature": temperature, "node": self._current_node})
        if callable(self._responses):
            text = self._responses(system, prompt)
        elif not self._responses:
            raise LLMError("FakeLLM: no scripted response left")
        else:
            item = self._responses.pop(0)
            if isinstance(item, Exception):
                raise item
            text = item
        return text, max(1, len(system + prompt) // 4), max(1, len(text) // 4)

    def generate(self, prompt: str, *, node: str = "", **kwargs: Any) -> LLMResponse:
        self._current_node = node
        return super().generate(prompt, node=node, **kwargs)


_TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}


class GeminiLLM(BaseLLM):
    """Gemini API via google-genai. Model name from settings (GEMINI_MODEL)."""

    def __init__(self, settings: Settings, client: Any = None, **kwargs: Any):
        kwargs.setdefault("cache_dir", settings.llm_cache_dir or None)
        kwargs.setdefault("trace_path", settings.llm_trace_path or None)
        kwargs.setdefault("max_attempts", settings.llm_max_attempts)
        kwargs.setdefault("backoff_base_s", settings.llm_backoff_base_s)
        kwargs.setdefault("backoff_max_s", settings.llm_backoff_max_s)
        kwargs.setdefault("cache_salt", settings.llm_cache_salt)
        super().__init__(**kwargs)
        self.model = settings.gemini_model
        if client is None:
            from google import genai

            client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
        self._client = client

    def _complete(self, system, prompt, json_schema, temperature):
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=temperature,
            response_mime_type="application/json" if json_schema else None,
            response_json_schema=json_schema,
        )
        resp = self._client.models.generate_content(model=self.model, contents=prompt, config=config)
        usage = resp.usage_metadata
        in_tok = (usage.prompt_token_count or 0) if usage else 0
        # Thinking tokens are billed as output tokens.
        out_tok = ((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)) if usage else 0
        return resp.text or "", in_tok, out_tok

    def _is_transient(self, exc: Exception) -> bool:
        import httpx
        from google.genai import errors

        if isinstance(exc, errors.APIError):
            return exc.code in _TRANSIENT_HTTP
        return isinstance(exc, (httpx.TimeoutException, httpx.TransportError, TransientLLMError))


def get_llm(settings: Settings | None = None) -> GeminiLLM:
    """The production client. Live calls belong in demo scripts and the eval harness only."""
    s = settings or get_settings()
    if not s.gemini_api_key.get_secret_value():
        raise LLMConfigError("GEMINI_API_KEY is not set")
    if not s.gemini_model:
        raise LLMConfigError("GEMINI_MODEL is not set (verify it with scripts/smoke_llm.py --list-models)")
    return GeminiLLM(s)
