"""HTTP Basic auth for the web app (FR10, FR11).

Users come from APPROVER_USERS ("name:password,name2:password2"); the
password is everything after the first colon. The authenticated name is
the approver recorded with a decision, never a form field.

authenticate() compares every configured user's name and password with
hmac.compare_digest and never exits early, so response time does not reveal
which part, or which user, matched. Basic auth sends the password on every
request: fine on 127.0.0.1, needs TLS anywhere else.
"""

from __future__ import annotations

import base64
import binascii
from hmac import compare_digest

from fastapi import HTTPException, Request


def parse_users(spec: str) -> dict[str, str]:
    users: dict[str, str] = {}
    for entry in filter(None, (e.strip() for e in spec.split(","))):
        name, sep, password = entry.partition(":")
        if not sep or not name.strip() or not password:
            raise ValueError("APPROVER_USERS entries must look like name:password")
        users[name.strip()] = password
    return users


def authenticate(users: dict[str, str], username: str, password: str) -> str | None:
    matched = None
    for name, pw in users.items():
        name_ok = compare_digest(name.encode(), username.encode())
        pw_ok = compare_digest(pw.encode(), password.encode())
        if name_ok & pw_ok:
            matched = name
    return matched


def _credentials(request: Request) -> tuple[str, str] | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(value, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None
    username, sep, password = decoded.partition(":")
    return (username, password) if sep else None


def require_user(request: Request) -> str:
    """FastAPI dependency: the authenticated user's name, or 401 / 503."""
    users: dict[str, str] = request.app.state.users
    if not users:
        raise HTTPException(503, "no approvers configured: set APPROVER_USERS")
    creds = _credentials(request)
    user = authenticate(users, *creds) if creds else None
    if user is None:
        raise HTTPException(401, "authentication required", headers={"WWW-Authenticate": 'Basic realm="copilot"'})
    return user
