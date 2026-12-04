FROM python:3.12-slim

# uv from the official image, pinned for reproducible builds.
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /usr/local/bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"

# Dependencies first for layer caching.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY copilot ./copilot
COPY web ./web
COPY evals ./evals
RUN uv sync --frozen --no-dev

EXPOSE 8000
CMD ["uvicorn", "web.app:app", "--host", "0.0.0.0", "--port", "8000"]
