"""Content-addressed artifact store for large blobs kept out of graph state.

The full schema+data dump of the target (FR3, loaded into the FR7 sandbox) can
be large, and LangGraph checkpoints the whole state after every node (FR9).
So the state holds only the dump's SHA256; the bytes live here, one file per
hash. get() re-hashes what it reads, so a tampered or truncated file is
refused instead of silently loaded into the sandbox.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

from copilot.config import Settings, get_settings

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class ArtifactError(RuntimeError):
    """Missing, malformed or corrupted artifact."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class ArtifactStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, digest: str) -> Path:
        if not _HEX64.match(digest):  # also stops path traversal through the key
            raise ArtifactError(f"not a sha256 hex digest: {digest!r}")
        return self.root / digest[:2] / f"{digest}.sql"

    def put(self, text: str) -> str:
        """Store text and return its SHA256. Idempotent; writes are atomic."""
        digest = sha256_text(text)
        path = self._path(digest)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
            tmp.write_text(text)
            os.replace(tmp, path)
        return digest

    def get(self, digest: str) -> str:
        path = self._path(digest)
        if not path.exists():
            raise ArtifactError(f"artifact {digest[:12]} not found in {self.root}")
        text = path.read_text()
        if sha256_text(text) != digest:
            raise ArtifactError(f"artifact {digest[:12]} does not match its hash")
        return text


def get_store(settings: Settings | None = None) -> ArtifactStore:
    return ArtifactStore((settings or get_settings()).artifact_dir)
