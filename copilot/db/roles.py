"""Read-only and write connections (FR3, FR14; guardrail layer 1: credential separation).

readonly() is for every LLM-facing node: the copilot_readonly role, and the
session is read-only on the client side too (belt and braces on top of the
role's default_transaction_read_only).

writer() returns the only connection that can change production. It may be
used by copilot/nodes/apply.py and nowhere else, after a valid approval;
tests/test_roles.py fails the build if any other module imports it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg

from copilot.config import Settings, get_settings


@contextmanager
def readonly(settings: Settings | None = None) -> Iterator[psycopg.Connection]:
    """FR3: copilot_readonly connection; every transaction it opens is READ ONLY."""
    s = settings or get_settings()
    with psycopg.connect(s.prod_readonly_url.get_secret_value(), connect_timeout=10) as conn:
        conn.read_only = True
        yield conn


@contextmanager
def writer(settings: Settings | None = None) -> Iterator[psycopg.Connection]:
    """FR14: copilot_writer connection, autocommit off. ONLY copilot/nodes/apply.py may call this."""
    s = settings or get_settings()
    with psycopg.connect(s.prod_write_url.get_secret_value(), connect_timeout=10, autocommit=False) as conn:
        yield conn
