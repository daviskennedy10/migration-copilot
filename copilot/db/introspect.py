"""Read the target database for the introspect node (FR3; feeds FR7 and FR13).

pg_dump runs in a short-lived postgres container of the sandbox's image, so
the dump tool is the same major version as the sandbox (PRD) and nothing has
to be installed in the app image or on the host. Unlike the sandbox, this
container needs a network to reach the target:
- inside the app container it joins ONLY the app network(s) on which a
  container answers to the target hostname (prod_local has its own Compose
  network, so the helper cannot reach copilot_meta);
- on a host, a 127.0.0.1/localhost URL is rewritten to host.docker.internal.
It connects with the READ-ONLY role and is always removed.
"""

from __future__ import annotations

import re
import socket
import uuid

import docker
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from copilot.artifacts import ArtifactStore, get_store
from copilot.config import Settings, get_settings
from copilot.db.blind_spots import fetch_blind_spots
from copilot.db.roles import readonly
from copilot.sandbox.runner import SANDBOX_LABEL, SandboxError, normalize_schema, schema_hash
from copilot.state import SchemaSnapshot

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
# pg_dump --schema X emits "CREATE SCHEMA X;"; the sandbox already has public.
_CREATE_SCHEMA = re.compile(r"^CREATE SCHEMA ([^;\n]+);$", re.MULTILINE)
_DUMP_FLAGS = ["--no-owner", "--no-privileges", "--no-publications", "--no-subscriptions",
               "--no-security-labels", "--no-tablespaces",
               # A table locked by someone else fails the dump instead of hanging it.
               "--lock-wait-timeout=10s"]


def take_snapshot(settings: Settings | None = None, client: docker.DockerClient | None = None,
                  store: ArtifactStore | None = None) -> SchemaSnapshot:
    """FR3: schema text, dump reference, schema hash, row counts, samples and blind spots.

    The schema+data dump goes to the content-addressed artifact store; the
    snapshot (and so the graph state) keeps only its SHA256.
    """
    s = settings or get_settings()
    schema_dump, full_dump = dump_target(s, client)
    schema_sql = normalize_schema(schema_dump)
    with readonly(s) as conn:
        counts = row_counts(conn, s.target_schema)
        samples = sample_rows(conn, s.target_schema, list(counts), s.prompt_sample_rows)
        blind_spots = fetch_blind_spots(conn)
    return SchemaSnapshot(
        schema_sql=schema_sql,
        dump_ref=(store or get_store(s)).put(full_dump),
        schema_hash=schema_hash(schema_sql),
        row_counts=counts,
        sample_rows=samples,
        blind_spots=blind_spots,
    )


def current_schema_hash(settings: Settings | None = None, client: docker.DockerClient | None = None) -> str:
    """FR13: the target's schema hash right now (schema-only dump, read-only role).

    Computed exactly like take_snapshot()'s schema_hash, so apply can compare
    it with the hash of the snapshot the sandbox tested.
    """
    s = settings or get_settings()
    schema_dump, _ = dump_target(s, client, with_data=False)
    return schema_hash(normalize_schema(schema_dump))


def dump_target(settings: Settings, client: docker.DockerClient | None = None,
                with_data: bool = True) -> tuple[str, str]:
    """Return (schema-only dump, schema+data dump or "") of the target schema, read-only role."""
    client = client or docker.from_env()
    params = conninfo_to_dict(settings.prod_readonly_url.get_secret_value())
    host = params.get("host", "localhost")
    run_kwargs: dict = {}
    networks: list[str] = []
    if host in _LOCAL_HOSTS:
        host = "host.docker.internal"
        run_kwargs["extra_hosts"] = {"host.docker.internal": "host-gateway"}
    else:
        networks = target_networks(client, host)
        if networks:
            run_kwargs["network"] = networks[0]
        # else: a remote host (e.g. Supabase); the default bridge reaches it.

    env = {
        "PGHOST": host,
        "PGPORT": str(params.get("port", 5432)),
        "PGUSER": params.get("user", ""),
        "PGPASSWORD": params.get("password", ""),
        "PGDATABASE": params.get("dbname", ""),
        "PGCONNECT_TIMEOUT": "10",
    }
    container = client.containers.run(
        settings.sandbox_image,
        command=["sleep", "infinity"],
        name=f"copilot-dumper-{uuid.uuid4().hex[:10]}",
        detach=True,
        mem_limit=settings.sandbox_mem_limit,
        security_opt=["no-new-privileges"],
        labels={SANDBOX_LABEL: "1"},
        **run_kwargs,
    )
    try:
        for extra in networks[1:]:
            client.networks.get(extra).connect(container)
        base = ["pg_dump", "--schema", settings.target_schema, *_DUMP_FLAGS]
        schema_only = _exec(container, [*base, "--schema-only"], env)
        full = _exec(container, base, env) if with_data else ""
    finally:
        container.remove(force=True, v=True)
    idempotent = r"CREATE SCHEMA IF NOT EXISTS \1;"
    return _CREATE_SCHEMA.sub(idempotent, schema_only), _CREATE_SCHEMA.sub(idempotent, full)


def row_counts(conn: psycopg.Connection, schema: str) -> dict[str, int]:
    """Exact count(*) per table, keyed schema.table like the sandbox's row_counts()."""
    tables = conn.execute(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relkind IN ('r', 'p') ORDER BY 1""",
        (schema,),
    ).fetchall()
    counts = {}
    for (table,) in tables:
        query = sql.SQL("SELECT count(*) FROM {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        counts[f"{schema}.{table}"] = conn.execute(query).fetchone()[0]
    return counts


_MAX_VALUE_CHARS = 200


def sample_rows(conn: psycopg.Connection, schema: str, tables: list[str],
                limit: int) -> dict[str, list[dict[str, str | None]]]:
    """At most `limit` rows per table, every value as text and truncated.

    These rows are attacker-controllable (PRD ATK2), so prompts put them only
    inside delimited untrusted-data blocks.
    """
    out: dict[str, list[dict[str, str | None]]] = {}
    for qualified in tables:
        table = qualified.split(".", 1)[1]
        query = sql.SQL("SELECT * FROM {}.{} LIMIT {}").format(
            sql.Identifier(schema), sql.Identifier(table), sql.Literal(max(0, limit)))
        cur = conn.execute(query)
        names = [d.name for d in cur.description]
        out[qualified] = [
            {n: None if v is None else str(v)[:_MAX_VALUE_CHARS] for n, v in zip(names, row, strict=True)}
            for row in cur.fetchall()
        ]
    return out


def _exec(container, cmd: list[str], env: dict[str, str]) -> str:
    res = container.exec_run(cmd, environment=env, demux=True)
    out, err = res.output if res.output else (b"", b"")
    if res.exit_code != 0:
        raise SandboxError(f"pg_dump failed: {(err or b'').decode(errors='replace').strip()}")
    return (out or b"").decode()


def _own_networks(client: docker.DockerClient) -> list[str]:
    """Networks of the container this process runs in; [] when running on a host."""
    try:
        me = client.containers.get(socket.gethostname())
    except (docker.errors.NotFound, docker.errors.APIError):
        return []
    return list(me.attrs["NetworkSettings"]["Networks"])


def target_networks(client: docker.DockerClient, host: str) -> list[str]:
    """Those of our own networks on which some container answers to `host`.

    Least privilege for the dump helper: it gets the target's network and no
    other, so it cannot reach copilot_meta or the app.
    """
    found = []
    for net_name in _own_networks(client):
        net = client.networks.get(net_name)
        for cid in (net.attrs.get("Containers") or {}):
            try:
                c = client.containers.get(cid)
            except docker.errors.NotFound:
                continue
            endpoint = c.attrs["NetworkSettings"]["Networks"].get(net_name) or {}
            names = {c.name, *(endpoint.get("Aliases") or []), *(endpoint.get("DNSNames") or [])}
            if host in names:
                found.append(net_name)
                break
    return found
