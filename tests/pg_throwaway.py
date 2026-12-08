"""A throwaway prod_local for apply tests: real init.sql + seed.sql, random 127.0.0.1 port.

Never the live demo database. Each password is random per session, so a scan
for it in state or prompts cannot match by accident.
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import docker
from pydantic import SecretStr

from copilot.config import Settings

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class ThrowawayProd:
    container: object
    settings: Settings
    superuser_url: str
    writer_password: str

    def reset(self) -> None:
        res = subprocess.run(["scripts/reset_prod_local.sh"], cwd=ROOT, capture_output=True, text=True,
                             env={**os.environ, "PROD_LOCAL_CONTAINER": self.container.name})
        assert res.returncode == 0, res.stderr


def start() -> ThrowawayProd:
    client = docker.from_env()
    ro_pw, rw_pw, su_pw = (f"{k}-{uuid.uuid4().hex}" for k in ("ro", "rw", "su"))
    container = client.containers.create(
        "postgres:16", name=f"copilot-apply-test-{uuid.uuid4().hex[:8]}",
        environment={"POSTGRES_PASSWORD": su_pw, "POSTGRES_DB": "shop",
                     "COPILOT_READONLY_PASSWORD": ro_pw, "COPILOT_WRITER_PASSWORD": rw_pw},
        ports={"5432/tcp": ("127.0.0.1", None)},
    )
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(ROOT / "deploy/prod_local/init.sql", arcname="01_init.sql")
        tar.add(ROOT / "deploy/prod_local/seed.sql", arcname="02_seed.sql")
    container.put_archive("/docker-entrypoint-initdb.d", buf.getvalue())
    container.start()
    deadline = time.monotonic() + 90
    while container.exec_run(["pg_isready", "-h", "127.0.0.1", "-q"]).exit_code != 0:
        container.reload()
        assert container.status == "running" and time.monotonic() < deadline, container.logs()[-2000:]
        time.sleep(0.5)
    container.reload()
    port = container.ports["5432/tcp"][0]["HostPort"]
    url = lambda user, pw: f"postgresql://{user}:{pw}@127.0.0.1:{port}/shop"  # noqa: E731
    settings = Settings(_env_file=None, prod_readonly_url=SecretStr(url("copilot_readonly", ro_pw)),
                        prod_write_url=SecretStr(url("copilot_writer", rw_pw)),
                        apply_lock_timeout_ms=500, apply_statement_timeout_ms=2_000)
    return ThrowawayProd(container, settings, url("postgres", su_pw), rw_pw)
