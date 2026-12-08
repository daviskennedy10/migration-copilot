"""Application settings loaded from the environment / .env (pydantic-settings).

Every value here has a matching line in .env.example.
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # LLM (FR4, FR5) - model name must be verified before the LLM session.
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = ""
    # Disk cache keyed by request hash, and the JSONL call trace (FR16).
    llm_cache_dir: str = ".llm_cache"
    # Eval knobs: temperature for Plan/Generate, and a salt mixed into the cache key
    # so repeated eval runs are independent samples (empty = unsalted, as before).
    llm_temperature: float = 0.0
    llm_cache_salt: str = ""
    llm_trace_path: str = "evals/results/llm_calls.jsonl"
    llm_max_attempts: int = 5
    llm_backoff_base_s: float = 1.0
    llm_backoff_max_s: float = 30.0

    # Databases. Readonly URL is for LLM-facing nodes (FR3); the write URL is
    # only ever read inside the apply node (guardrail layer 1, FR12-FR14).
    meta_database_url: SecretStr = SecretStr("")
    prod_readonly_url: SecretStr = SecretStr("")
    prod_write_url: SecretStr = SecretStr("")
    # Schema the introspect node dumps and counts (FR3).
    target_schema: str = "public"
    # Content-addressed blobs kept out of graph state, e.g. the target dump (FR3, FR7).
    artifact_dir: str = "data/artifacts"
    # Node transition trace, one JSON line per node and per policy block (FR16).
    trace_path: str = "evals/results/trace.jsonl"
    # Sample rows per touched table shown to the LLM (untrusted data, FR4/FR5).
    prompt_sample_rows: int = 5

    # Budgets and rate limits (guardrail layer 6, FR1, FR8).
    max_retries: int = 3
    max_runs_per_hour: int = 10
    max_tokens_per_run: int = 200_000
    max_request_chars: int = 2_000

    # Sandbox (guardrail layer 3, FR7).
    sandbox_image: str = "postgres:16"
    sandbox_mem_limit: str = "512m"
    sandbox_cpus: float = 1.0
    sandbox_statement_timeout_ms: int = 30_000
    sandbox_ready_timeout_s: int = 60

    # Web basic auth (FR10, FR11): "name:password,name2:password2". Empty locks the UI.
    approver_users: SecretStr = SecretStr("")

    # Apply (FR14).
    apply_lock_timeout_ms: int = 5_000
    apply_statement_timeout_ms: int = 60_000


@lru_cache
def get_settings() -> Settings:
    return Settings()
