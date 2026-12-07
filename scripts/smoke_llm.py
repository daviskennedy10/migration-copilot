"""Live Gemini smoke test: one real call, then the same call again from the disk cache.

    uv run python scripts/smoke_llm.py                # round trip + cache hit
    uv run python scripts/smoke_llm.py --list-models  # verify GEMINI_MODEL exists

Reads GEMINI_API_KEY and GEMINI_MODEL from .env. This is a demo script: it is
the only place, besides the eval harness, that makes live LLM calls.
"""

from __future__ import annotations

import argparse
import json
import sys

from copilot.config import Settings, get_settings
from copilot.llm import LLM, LLMError, get_llm

SCHEMA = {"type": "object", "properties": {"status": {"type": "string"}}, "required": ["status"]}
PROMPT = 'Reply with the JSON object {"status": "ok"} and nothing else.'


def main(argv: list[str] | None = None, *, settings: Settings | None = None, llm: LLM | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list-models", action="store_true", help="list models that support generateContent")
    args = parser.parse_args(argv)
    s = settings or get_settings()

    try:
        client = llm or get_llm(s)
    except LLMError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.list_models:
        from google import genai

        api = genai.Client(api_key=s.gemini_api_key.get_secret_value())
        names = sorted(m.name for m in api.models.list() if "generateContent" in (m.supported_actions or []))
        print("\n".join(names))
        configured = f"models/{s.gemini_model}"
        print(f"\nGEMINI_MODEL={s.gemini_model}: {'FOUND' if configured in names else 'NOT FOUND'}")
        return 0 if configured in names else 1

    try:
        for label in ("live", "repeat"):
            r = client.generate(PROMPT, system="You are a terse test endpoint.", node="smoke",
                                json_schema=SCHEMA)
            print(f"[{label}] model={r.model} cached={r.cached} attempts={r.attempts} "
                  f"tokens_in={r.input_tokens} tokens_out={r.output_tokens} latency_ms={r.latency_ms}")
            print(f"  text: {r.text}")
        if json.loads(r.text).get("status") != "ok":
            raise ValueError(f"unexpected answer: {r.text!r}")
    except (LLMError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print("OK: round trip, JSON output and cache hit all work.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
