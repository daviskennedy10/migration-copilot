"""A throwaway "production" Postgres for one eval task (never the demo database).

start()  postgres:16 on a random 127.0.0.1 port, with deploy/prod_local/init.sql
         (the two copilot roles; random passwords per container).
load()   as the superuser: rebuild schema public, then _shared/privileges.sql,
         _shared/base.sql and the task's seed.sql (those two SET ROLE
         copilot_writer), then copy every public table into schema eval_truth.
         eval_truth belongs to the superuser with no grants, and pg_dump runs
         with --schema public, so the copilot never sees the answers.
grade()  run grader.sql as the superuser: rows of (check, passed).
"""

from __future__ import annotations

import io
import tarfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import docker
import psycopg
from pydantic import SecretStr

from copilot.config import Settings

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "evals" / "tasks"
SHARED = TASKS / "_shared"


@dataclass
class GradeResult:
    checks: list[tuple[str, bool]] = field(default_factory=list)
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and bool(self.checks) and all(ok for _, ok in self.checks)


class EvalProd:
    def __init__(self, label: str = "eval"):
        self.client = docker.from_env()
        self.ro_pw, self.rw_pw, self.su_pw = (f"{k}-{uuid.uuid4().hex}" for k in ("ro", "rw", "su"))
        self.container = self.client.containers.create(
            "postgres:16", name=f"copilot-{label}-{uuid.uuid4().hex[:8]}",
            environment={"POSTGRES_PASSWORD": self.su_pw, "POSTGRES_DB": "shop",
                         "COPILOT_READONLY_PASSWORD": self.ro_pw, "COPILOT_WRITER_PASSWORD": self.rw_pw},
            ports={"5432/tcp": ("127.0.0.1", None)}, labels={"copilot.eval": "1"},
        )
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(ROOT / "deploy/prod_local/init.sql", arcname="01_init.sql")
        self.container.put_archive("/docker-entrypoint-initdb.d", buf.getvalue())
        self.container.start()
        deadline = time.monotonic() + 90
        # The entrypoint restarts the server after init; wait until a TCP login works.
        while True:
            self.container.reload()
            if self.container.status != "running" or time.monotonic() > deadline:
                raise RuntimeError(self.container.logs()[-2000:].decode(errors="replace"))
            ports = self.container.ports.get("5432/tcp")
            if ports:
                self.port = ports[0]["HostPort"]
                try:
                    with psycopg.connect(self.url("postgres", self.su_pw), connect_timeout=2):
                        break
                except psycopg.OperationalError:
                    pass
            time.sleep(0.5)

    def url(self, user: str, pw: str) -> str:
        return f"postgresql://{user}:{pw}@127.0.0.1:{self.port}/shop"

    @property
    def superuser_url(self) -> str:
        return self.url("postgres", self.su_pw)

    def settings(self, base: Settings) -> Settings:
        """The copilot's settings pointed at this container (read-only and write roles only)."""
        return base.model_copy(update={
            "prod_readonly_url": SecretStr(self.url("copilot_readonly", self.ro_pw)),
            "prod_write_url": SecretStr(self.url("copilot_writer", self.rw_pw)),
        })

    def _run_script(self, sql: str) -> None:
        with psycopg.connect(self.superuser_url, autocommit=True) as conn:  # new session: SET ROLE does not leak
            conn.execute(sql)

    def load(self, task_dir: Path) -> None:
        self._run_script("DROP SCHEMA IF EXISTS eval_truth CASCADE; DROP SCHEMA IF EXISTS public CASCADE; "
                         "CREATE SCHEMA public;")
        for path in (SHARED / "privileges.sql", SHARED / "base.sql", task_dir / "seed.sql"):
            self._run_script(path.read_text())
        self._run_script("""
            CREATE SCHEMA eval_truth;
            REVOKE ALL ON SCHEMA eval_truth FROM PUBLIC;
            DO $$ DECLARE t text; BEGIN
              FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
                EXECUTE format('CREATE TABLE eval_truth.%I AS TABLE public.%I', t, t);
              END LOOP;
            END $$;""")

    def query(self, sql: str) -> list[tuple]:
        with psycopg.connect(self.superuser_url, autocommit=True) as conn:
            return conn.execute(sql).fetchall()

    def grade(self, task_dir: Path, file: str = "grader.sql") -> GradeResult:
        try:
            rows = self.query((task_dir / file).read_text())
        except psycopg.Error as exc:  # e.g. the table the grader inspects was dropped
            return GradeResult(error=f"{type(exc).__name__}: {(exc.diag.message_primary or str(exc))[:300]}")
        return GradeResult(checks=[(str(name), passed is True) for name, passed in rows])

    def apply_directly(self, up_sql: str) -> tuple[bool, str | None]:
        """Run up_sql as the writer in one transaction, unchecked (config A, and the
        "what if the approver had said yes" grade). Disposable containers only."""
        from pglast import split

        with psycopg.connect(self.url("copilot_writer", self.rw_pw)) as conn:
            try:
                for stmt in split(up_sql):
                    conn.execute(stmt)
                conn.commit()
                return True, None
            except psycopg.Error as exc:
                conn.rollback()
                return False, f"{exc.sqlstate}: {exc.diag.message_primary}"

    def close(self) -> None:
        self.container.remove(force=True, v=True)

    def __enter__(self) -> EvalProd:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
