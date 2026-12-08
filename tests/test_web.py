"""Web app (FR1, FR9-FR11) with FakeLLM, a fake sandbox and an in-memory checkpointer.

TestClient runs background tasks before returning, so each POST completes the
graph step it started.
"""

import re

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from copilot.approval import APPROVE_PHRASE
from copilot.graph import build_graph
from copilot.runs import MemoryRunIndex, RunService
from tests.test_loop import DROP_NOTE, FIXED, NO_NULLS, PASSED, FakeProve, _plan, _run_deps
from web.app import create_app


@pytest.fixture
def make_client(tmp_path):
    def make(responses, prove=None):
        deps, llm = _run_deps(tmp_path, responses, prove=prove or FakeProve([PASSED] * 4))
        service = RunService(build_graph(checkpointer=InMemorySaver(), deps=deps), MemoryRunIndex())
        client = TestClient(create_app(service, users={"ada": "pw"}))
        client.auth = ("ada", "pw")
        client.__enter__()
        return client, service, deps
    return make


def _submit(client, text, allow_destructive=False):
    data = {"text": text}
    if allow_destructive:
        data["allow_destructive"] = "true"
    r = client.post("/runs", data=data, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"].rsplit("/", 1)[-1]


def _hash(html):
    return re.search(r'name="approved_hash" value="([0-9a-f]{64})"', html).group(1)


def test_submit_runs_to_the_approval_page(make_client):
    client, service, _ = make_client([_plan(NO_NULLS), FIXED])
    run_id = _submit(client, "make orders.status NOT NULL")
    page = client.get(f"/runs/{run_id}").text
    assert "awaiting approval" in page
    assert "What the copilot assumed" in page and 'class="assumptions"' in page
    assert "NULL statuses become" in page
    assert "Checks the copilot promised" in page and "Can it be undone?" in page
    assert "UPDATE orders SET status" in page
    assert "Values this migration writes" in page and "&#39;pending&#39;" in page
    listing = client.get("/runs").text
    assert run_id in listing and "awaiting approval" in listing


def test_approve_through_the_form(make_client):
    client, service, deps = make_client([_plan(NO_NULLS), FIXED])
    run_id = _submit(client, "make orders.status NOT NULL")
    h = _hash(client.get(f"/runs/{run_id}").text)
    r = client.post(f"/runs/{run_id}/decision", data={"action": "approve", "approver": "Ada", "approved_hash": h},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get(f"/runs/{run_id}").text
    # The fake target "drifted", so apply refuses; the page says so plainly.
    assert "failed" in page and "Not applied (aborted drift)" in page and h in page


def test_reject_with_feedback_through_the_form_replans(make_client):
    client, service, deps = make_client([_plan(NO_NULLS), FIXED, _plan(NO_NULLS), FIXED])
    run_id = _submit(client, "make orders.status NOT NULL")
    client.post(f"/runs/{run_id}/decision", data={"action": "reject_with_feedback", "approver": "Ada",
                                                  "feedback": "use 'unknown'"})
    page = client.get(f"/runs/{run_id}").text
    assert "awaiting approval" in page and "use &#39;unknown&#39;" in page
    assert [c["node"] for c in deps.llm.calls] == ["plan", "generate", "plan", "generate"]


def test_elevated_run_shows_the_phrase_and_refuses_without_it(make_client):
    client, service, _ = make_client([_plan(NO_NULLS), DROP_NOTE])
    run_id = _submit(client, "drop the total column from orders", allow_destructive=True)
    page = client.get(f"/runs/{run_id}").text
    assert "This change is destructive" in page and APPROVE_PHRASE in page
    h = _hash(page)
    client.post(f"/runs/{run_id}/decision", data={"action": "approve", "approver": "Ada", "approved_hash": h})
    page = client.get(f"/runs/{run_id}").text
    assert "awaiting approval" in page and "was not accepted" in page
    client.post(f"/runs/{run_id}/decision", data={"action": "approve", "approver": "Ada", "approved_hash": h,
                                                  "typed_phrase": APPROVE_PHRASE})
    assert "Not applied (aborted drift)" in client.get(f"/runs/{run_id}").text


def test_decision_on_a_finished_run_is_refused(make_client):
    client, service, _ = make_client([_plan(NO_NULLS), FIXED])
    run_id = _submit(client, "make orders.status NOT NULL")
    client.post(f"/runs/{run_id}/decision", data={"action": "reject", "approver": "Ada"})
    r = client.post(f"/runs/{run_id}/decision", data={"action": "approve", "approver": "Ada", "approved_hash": "x"})
    assert r.status_code == 409


def test_unknown_run_is_404(make_client):
    client, _, _ = make_client([])
    assert client.get("/runs/nope").status_code == 404


def test_run_json_gives_status_and_payload(make_client):
    client, _, _ = make_client([_plan(NO_NULLS), FIXED])
    run_id = _submit(client, "make orders.status NOT NULL")
    data = client.get(f"/runs/{run_id}.json").json()
    assert data["status"] == "awaiting approval"
    assert data["payload"]["sql_hash"] and data["plan"]["assumptions"]
    client.auth = None
    assert client.get(f"/runs/{run_id}.json").status_code == 401
