"""Content-addressed artifact store: the dump stays out of graph state (FR3, FR7, FR9)."""

import pytest

from copilot.artifacts import ArtifactError, ArtifactStore, sha256_text
from copilot.state import SchemaSnapshot

DUMP = "CREATE TABLE t (id int);\nCOPY t (id) FROM stdin;\n1\n\\.\n"


def test_put_returns_sha256_and_get_round_trips(tmp_path):
    store = ArtifactStore(tmp_path)
    digest = store.put(DUMP)
    assert digest == sha256_text(DUMP)
    assert store.get(digest) == DUMP
    assert store.put(DUMP) == digest  # idempotent
    assert len(list(tmp_path.rglob("*.sql"))) == 1


def test_tampered_artifact_is_refused(tmp_path):
    store = ArtifactStore(tmp_path)
    digest = store.put(DUMP)
    next(tmp_path.rglob("*.sql")).write_text(DUMP + "DROP TABLE t;\n")
    with pytest.raises(ArtifactError, match="does not match"):
        store.get(digest)


@pytest.mark.parametrize("bad", ["../../etc/passwd", "abc", "A" * 64])
def test_key_must_be_a_hex_digest(tmp_path, bad):
    with pytest.raises(ArtifactError, match="not a sha256"):
        ArtifactStore(tmp_path).get(bad)


def test_missing_artifact_raises(tmp_path):
    with pytest.raises(ArtifactError, match="not found"):
        ArtifactStore(tmp_path).get("0" * 64)


def test_snapshot_holds_hash_and_loads_dump(tmp_path):
    store = ArtifactStore(tmp_path)
    snap = SchemaSnapshot(dump_ref=store.put(DUMP), schema_sql="CREATE TABLE t (id int);", schema_hash="h")
    assert "COPY" not in snap.model_dump_json()
    assert snap.load_dump(store) == DUMP
