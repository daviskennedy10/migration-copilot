"""deploy/prod_local/init.sql tests (FR3, FR14; guardrail layer 1). Require a Docker daemon.

Boots a throwaway postgres:16 with the real init script, so the running
Compose volume is never touched.
"""

import io
import tarfile
import time
import uuid
from pathlib import Path

import docker
import pytest

from tests.test_sandbox import requires_docker

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[1]
INIT_SQL = ROOT / "deploy" / "prod_local" / "init.sql"
SEED_SQL = ROOT / "deploy" / "prod_local" / "seed.sql"
PASSWORDS = {"COPILOT_READONLY_PASSWORD": "ro-test-pw", "COPILOT_WRITER_PASSWORD": "rw-test-pw"}


@pytest.fixture(scope="module")
def prod_local():
    client = docker.from_env()
    container = client.containers.create(
        "postgres:16",
        name=f"copilot-initsql-test-{uuid.uuid4().hex[:8]}",
        network_mode="none",
        environment={"POSTGRES_PASSWORD": "pg-test-pw", "POSTGRES_DB": "shop", **PASSWORDS},
    )
    try:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(INIT_SQL, arcname="01_init.sql")
            tar.add(SEED_SQL, arcname="02_seed.sql")
        container.put_archive("/docker-entrypoint-initdb.d", buf.getvalue())
        container.start()
        # TCP on 127.0.0.1 only answers after the init scripts have finished.
        deadline = time.monotonic() + 90
        while container.exec_run(["pg_isready", "-h", "127.0.0.1", "-q"]).exit_code != 0:
            container.reload()
            assert container.status == "running", container.logs()[-3000:]
            assert time.monotonic() < deadline, "prod_local test container not ready"
            time.sleep(0.5)
        yield container
    finally:
        container.remove(force=True, v=True)


def _psql(container, role: str, password: str, sql: str) -> tuple[int, str]:
    res = container.exec_run(
        ["psql", "-h", "127.0.0.1", "-U", role, "-d", "shop", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql],
        environment={"PGPASSWORD": password},
        demux=True,
    )
    out, err = res.output
    return res.exit_code, ((out or b"") + (err or b"")).decode().strip()


@requires_docker
@pytest.mark.parametrize(
    "role, password",
    [("copilot_readonly", "ro-test-pw"), ("copilot_writer", "rw-test-pw")],
)
def test_copilot_roles_have_pinned_search_path(prod_local, role, password):
    code, out = _psql(prod_local, role, password, "SHOW search_path")
    assert code == 0, out
    assert out == "public"
    code, out = _psql(prod_local, role, password, "SELECT current_schemas(true)::text")
    assert out == "{pg_catalog,public}"


@requires_docker
def test_writer_role_resolves_builtins_first_and_can_still_create(prod_local):
    code, out = _psql(prod_local, "postgres", "pg-test-pw",
                      "CREATE FUNCTION public.lower(text) RETURNS text LANGUAGE sql AS $$ SELECT 'HIJACKED' $$")
    assert code == 0, out
    try:
        code, out = _psql(prod_local, "copilot_writer", "rw-test-pw", "SELECT lower('ABC')")
        assert (code, out) == (0, "abc")
        code, out = _psql(prod_local, "copilot_writer", "rw-test-pw",
                          "CREATE TABLE init_probe (id int); DROP TABLE init_probe;")
        assert code == 0, out
    finally:
        _psql(prod_local, "postgres", "pg-test-pw", "DROP FUNCTION public.lower(text)")


# --------------------------------------------------------------------------
# scripts/reset_prod_local.sh restores the seed state exactly
# --------------------------------------------------------------------------

import subprocess  # noqa: E402

FINGERPRINT_SQL = """
SELECT json_build_object(
  'schema_acl', (SELECT nspacl::text FROM pg_namespace WHERE nspname = 'public'),
  'schema_owner', (SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'public'),
  'default_acls', (SELECT json_agg(defaclrole::regrole::text || ':' || defaclobjtype::text || ':' || defaclacl::text
                   ORDER BY 1) FROM pg_default_acl),
  'role_settings', (SELECT json_agg(setrole::regrole::text || ':' || array_to_string(setconfig, ',') ORDER BY 1)
                    FROM pg_db_role_setting),
  'tables', (SELECT json_agg(c.relname || ':' || c.relowner::regrole::text || ':' || coalesce(c.relacl::text, '')
             ORDER BY 1) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public'),
  'orders', (SELECT json_agg(o ORDER BY id) FROM (SELECT id, customer_id, status, total FROM orders) o),
  'customers', (SELECT json_agg(c ORDER BY id) FROM (SELECT id, name, email FROM customers) c)
)::text"""


def _fingerprint(container) -> str:
    code, out = _psql(container, "postgres", "pg-test-pw", FINGERPRINT_SQL)
    assert code == 0, out
    return out


def test_reset_script_restores_seed_schema_data_and_privileges(prod_local):
    before = _fingerprint(prod_local)
    for sql in ("CREATE TABLE junk (id int)",
                "ALTER TABLE orders ALTER COLUMN status SET DEFAULT 'x'",
                "UPDATE orders SET status = 'pending' WHERE status IS NULL",
                "ALTER TABLE orders ADD COLUMN note text",
                "INSERT INTO customers (name, email) VALUES ('Zed', 'zed@example.com')"):
        code, out = _psql(prod_local, "copilot_writer", PASSWORDS["COPILOT_WRITER_PASSWORD"], sql)
        assert code == 0, out
    assert _fingerprint(prod_local) != before
    res = subprocess.run(["scripts/reset_prod_local.sh"], cwd=ROOT, capture_output=True, text=True,
                         env={**__import__("os").environ, "PROD_LOCAL_CONTAINER": prod_local.name})
    assert res.returncode == 0, res.stderr
    assert "orders.status IS NULL=3" in res.stdout
    assert _fingerprint(prod_local) == before
    # Roles still work exactly as before.
    code, out = _psql(prod_local, "copilot_readonly", PASSWORDS["COPILOT_READONLY_PASSWORD"],
                      "SELECT count(*) FROM orders")
    assert (code, out) == (0, "10")
