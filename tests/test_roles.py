"""Credential separation tests (FR3, FR14; guardrail layer 1)."""

import ast
from pathlib import Path

import psycopg
import pytest

from copilot.config import get_settings
from copilot.db.roles import readonly, writer

ROOT = Path(__file__).resolve().parents[1]
SCANNED_DIRS = ["copilot", "web", "evals", "scripts"]
# The only module allowed to obtain write credentials; roles.py defines writer().
ALLOWED = {"copilot/nodes/apply.py", "copilot/db/roles.py"}


def uses_writer(source: str) -> bool:
    """True if the module imports or references copilot.db.roles.writer in any form."""
    tree = ast.parse(source)
    roles_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "copilot.db.roles":
            if any(a.name in ("writer", "*") for a in node.names):
                return True
        if isinstance(node, ast.ImportFrom) and node.module == "copilot.db":
            roles_aliases |= {a.asname or a.name for a in node.names if a.name == "roles"}
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "copilot.db.roles":
                    roles_aliases.add(a.asname or "copilot.db.roles")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "writer":
            if ast.unparse(node.value) in roles_aliases:
                return True
    return False


@pytest.mark.parametrize(
    "source",
    [
        "from copilot.db.roles import writer",
        "from copilot.db.roles import readonly, writer as w",
        "from copilot.db.roles import *",
        "from copilot.db import roles\nroles.writer()",
        "from copilot.db import roles as r\nwith r.writer() as c: pass",
        "import copilot.db.roles\ncopilot.db.roles.writer()",
        "import copilot.db.roles as R\nR.writer",
    ],
)
def test_detector_catches_every_import_form(source):
    assert uses_writer(source)


@pytest.mark.parametrize(
    "source",
    ["from copilot.db.roles import readonly", "from copilot.db import roles\nroles.readonly()", "writer = 1"],
)
def test_detector_ignores_readonly_use(source):
    assert not uses_writer(source)


def test_only_the_apply_node_imports_writer():
    offenders = []
    for d in SCANNED_DIRS:
        for path in sorted((ROOT / d).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel not in ALLOWED and uses_writer(path.read_text()):
                offenders.append(rel)
    assert offenders == [], f"only copilot/nodes/apply.py may use writer(): {offenders}"


# --------------------------------------------------------------------------
# Live connections against prod_local (127.0.0.1:5433 from the host)
# --------------------------------------------------------------------------


def _host_settings():
    s = get_settings()
    fix = lambda secret: secret.get_secret_value().replace("@prod_local:5432/", "@127.0.0.1:5433/")  # noqa: E731
    return s.model_copy(update={"prod_readonly_url": type(s.prod_readonly_url)(fix(s.prod_readonly_url)),
                                "prod_write_url": type(s.prod_write_url)(fix(s.prod_write_url))})


def _prod_local_available() -> bool:
    try:
        with readonly(_host_settings()):
            return True
    except Exception:
        return False


requires_prod_local = pytest.mark.skipif(not _prod_local_available(), reason="prod_local not reachable on :5433")


@pytest.mark.prod_local
@requires_prod_local
def test_readonly_connection_cannot_write():
    with readonly(_host_settings()) as conn:
        assert conn.execute("SELECT current_user").fetchone()[0] == "copilot_readonly"
        assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] >= 0
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("CREATE TABLE should_not_exist (id int)")


@pytest.mark.prod_local
@requires_prod_local
def test_writer_connection_is_the_writer_role_with_pinned_search_path():
    with writer(_host_settings()) as conn:
        assert conn.execute("SELECT current_user").fetchone()[0] == "copilot_writer"
        assert conn.execute("SHOW search_path").fetchone()[0] == "public"
        assert conn.autocommit is False
