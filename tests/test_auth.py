"""Basic auth on the web app (FR10, FR11): every route except /healthz; the approver is the user."""

import base64

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from copilot.graph import build_graph
from copilot.runs import MemoryRunIndex, RunService
from tests.test_loop import FIXED, NO_NULLS, PASSED, FakeProve, _plan, _run_deps
from web.app import create_app
from web.auth import authenticate, parse_users

USERS = {"ada": "correct horse", "ben": "pa:ss,word?"}


def test_parse_users():
    assert parse_users("ada:correct horse, ben:pa:ss") == {"ada": "correct horse", "ben": "pa:ss"}
    assert parse_users("") == {}
    with pytest.raises(ValueError):
        parse_users("nopassword")
    with pytest.raises(ValueError):
        parse_users(":pw")


def test_authenticate_checks_name_and_password():
    assert authenticate(USERS, "ada", "correct horse") == "ada"
    assert authenticate(USERS, "ada", "correct horse ") is None
    assert authenticate(USERS, "ada", "pa:ss,word?") is None  # ben's password
    assert authenticate(USERS, "mallory", "correct horse") is None
    assert authenticate({}, "ada", "x") is None


def test_authenticate_uses_constant_time_comparison(monkeypatch):
    import web.auth as auth

    calls = []
    real = auth.compare_digest
    monkeypatch.setattr(auth, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
    auth.authenticate(USERS, "zz", "wrong")
    # Every user's name AND password is compared, even after a mismatch: no early exit.
    assert len(calls) == 2 * len(USERS)


@pytest.fixture
def app_parts(tmp_path):
    deps, _ = _run_deps(tmp_path, [_plan(NO_NULLS), FIXED], prove=FakeProve([PASSED]))
    service = RunService(build_graph(checkpointer=InMemorySaver(), deps=deps), MemoryRunIndex())
    client = TestClient(create_app(service, users=USERS))
    client.__enter__()
    return client, service


@pytest.mark.parametrize("method,path", [("get", "/runs"), ("get", "/runs/x"), ("post", "/runs"),
                                         ("post", "/runs/x/decision"), ("get", "/runs/x/status"), ("get", "/")])
def test_every_route_requires_auth(app_parts, method, path):
    client, _ = app_parts
    r = getattr(client, method)(path, follow_redirects=False)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic")
    bad = getattr(client, method)(path, auth=("ada", "wrong"), follow_redirects=False)
    assert bad.status_code == 401


def test_healthz_stays_open_for_the_liveness_probe(app_parts):
    client, _ = app_parts
    assert client.get("/healthz").json() == {"status": "ok"}


def test_no_configured_users_locks_everything(tmp_path):
    deps, _ = _run_deps(tmp_path, [])
    service = RunService(build_graph(checkpointer=InMemorySaver(), deps=deps), MemoryRunIndex())
    client = TestClient(create_app(service, users={}))
    client.__enter__()
    r = client.get("/runs", auth=("ada", "correct horse"))
    assert r.status_code == 503 and "APPROVER_USERS" in r.text


def test_recorded_approver_is_the_authenticated_user_not_a_form_field(app_parts):
    client, service = app_parts
    auth = ("ben", "pa:ss,word?")
    r = client.post("/runs", data={"text": "make orders.status NOT NULL"}, auth=auth, follow_redirects=False)
    run_id = r.headers["location"].rsplit("/", 1)[-1]
    page = client.get(f"/runs/{run_id}", auth=auth).text
    assert "Signed in as <strong>ben</strong>" in page
    payload = service.view(run_id).payload
    client.post(f"/runs/{run_id}/decision", auth=auth,
                data={"action": "approve", "approver": "mallory", "approved_hash": payload["sql_hash"]})
    assert service.view(run_id).values["approval"].approver == "ben"


def test_header_with_bad_encoding_is_401(app_parts):
    client, _ = app_parts
    r = client.get("/runs", headers={"Authorization": "Basic " + base64.b64encode(b"\xff\xfe").decode()})
    assert r.status_code == 401
