"""Tiny client for the running web app (127.0.0.1:8000), used by demo scripts.

Signs in with the first APPROVER_USERS entry from .env (or COPILOT_AUTH=name:password).
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
URL = os.environ.get("COPILOT_URL", "http://127.0.0.1:8000")


def _auth() -> tuple[str, str]:
    spec = os.environ.get("COPILOT_AUTH")
    if not spec:
        for line in (ROOT / ".env").read_text().splitlines():
            if line.startswith("APPROVER_USERS="):
                spec = line.split("=", 1)[1].split(",")[0]
    if not spec:
        raise SystemExit("set APPROVER_USERS in .env or COPILOT_AUTH")
    name, _, pw = spec.partition(":")
    return name, pw


class Web:
    def __init__(self) -> None:
        self.http = httpx.Client(base_url=URL, auth=_auth(), timeout=30)

    def submit(self, text: str, allow_destructive: bool = False) -> str:
        data = {"text": text, **({"allow_destructive": "true"} if allow_destructive else {})}
        r = self.http.post("/runs", data=data)
        if r.status_code != 303:
            raise RuntimeError(f"submit refused: {r.status_code} {r.text[:300]}")
        return r.headers["location"].rsplit("/", 1)[-1]

    def get(self, run_id: str) -> dict:
        return self.http.get(f"/runs/{run_id}.json").raise_for_status().json()

    def wait(self, run_id: str, timeout_s: int = 600) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            data = self.get(run_id)
            if data["status"] != "running":
                return data
            time.sleep(3)
        raise TimeoutError(run_id)

    def decide(self, run_id: str, action: str, sql_hash: str = "", feedback: str = "", phrase: str = "") -> dict:
        r = self.http.post(f"/runs/{run_id}/decision", data={"action": action, "approved_hash": sql_hash,
                                                              "feedback": feedback, "typed_phrase": phrase})
        if r.status_code != 303:
            raise RuntimeError(f"decision refused: {r.status_code} {r.text[:300]}")
        time.sleep(1)
        return self.wait(run_id)


def psql_super(sql: str) -> str:
    return subprocess.run(["docker", "compose", "exec", "-T", "prod_local", "psql", "-U", "postgres", "-d", "shop",
                           "-v", "ON_ERROR_STOP=1", "-c", sql], cwd=ROOT, check=True, capture_output=True,
                          text=True).stdout


def reset_prod_local() -> str:
    return subprocess.run(["scripts/reset_prod_local.sh"], cwd=ROOT, check=True, capture_output=True,
                          text=True).stdout.strip()


FK_FIXTURE = [
    "SET ROLE copilot_writer; CREATE TABLE order_items "
    "(id bigint PRIMARY KEY, order_id bigint, sku text NOT NULL, qty int NOT NULL)",
    "SET ROLE copilot_writer; INSERT INTO order_items VALUES (1, 1, 'A-1', 2), (2, 2, 'B-7', 1), "
    "(3, 3, 'A-1', 5), (4, 3, 'C-3', 1), (5, 4, 'B-7', 2), (6, 5, 'A-1', 1), (7, 6, 'C-3', 3), "
    "(8, 404, 'A-1', 1), (9, 777, 'B-7', 2)",
]
