"""Shared fixtures."""

import time
import uuid

import docker
import pytest


@pytest.fixture(scope="module")
def meta_url():
    """A throwaway postgres:16 standing in for copilot_meta, on a random 127.0.0.1 port."""
    client = docker.from_env()
    container = client.containers.run(
        "postgres:16", name=f"copilot-meta-test-{uuid.uuid4().hex[:8]}", detach=True,
        environment={"POSTGRES_PASSWORD": "meta-test-pw", "POSTGRES_DB": "copilot_meta"},
        ports={"5432/tcp": ("127.0.0.1", None)},
    )
    try:
        deadline = time.monotonic() + 60
        while container.exec_run(["pg_isready", "-h", "127.0.0.1", "-q"]).exit_code != 0:
            assert time.monotonic() < deadline, "meta test container not ready"
            time.sleep(0.5)
        container.reload()
        port = container.ports["5432/tcp"][0]["HostPort"]
        yield f"postgresql://postgres:meta-test-pw@127.0.0.1:{port}/copilot_meta"
    finally:
        container.remove(force=True, v=True)
