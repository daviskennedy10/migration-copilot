# Migration Copilot

An LLM proposes the migration, a real Postgres instance judges it, a human approves on evidence, and only then does a separate, privileged process apply exactly what was approved.

CSCI 599 Assignment 4 capstone. Full requirements: [docs/PRD.md](docs/PRD.md).

## Status

| Part | State |
| --- | --- |
| Repo layout, Compose stack, prod_local seed and roles | Done |
| Typed state, 10-node graph with fixed edges | Done (nodes are stubs) |
| Sandbox runner (FR7) | Done, tested |
| Policy engine, LLM nodes, approval UI, apply, memory | Not started |

## Prerequisites

- Docker (Desktop or Engine) with Compose v2
- Python 3.12 and [uv](https://docs.astral.sh/uv/) (`brew install uv`)
- `docker pull postgres:16` (used by Compose and by every sandbox)

## Setup

```bash
cp .env.example .env      # fill in real values; .env is git-ignored
uv sync                   # creates .venv with runtime + dev dependencies
```

## Run

```bash
docker compose up --build
curl http://127.0.0.1:8000/healthz
```

Services:

| Service | Purpose | Host port |
| --- | --- | --- |
| app | FastAPI approval UI; starts sandbox containers via the mounted Docker socket | 127.0.0.1:8000 |
| copilot_meta | Checkpoints, ledger, lessons, conventions (named volume) | not exposed |
| prod_local | Stand-in production DB with `copilot_readonly` and `copilot_writer` roles; `orders.status` has NULLs | 127.0.0.1:5433 |

## Tests

```bash
uv run pytest -v               # all tests (sandbox tests need Docker)
uv run pytest -v -m "not docker"
```

## Deploy

TBD: Google Compute Engine VM running Docker Compose (`deploy/vm_setup.sh`).

## Capability to Code Map

| Menu feature | How this project meets it | Where it lives (file:lines) | Demo moment |
| --- | --- | --- | --- |
| | | | |
