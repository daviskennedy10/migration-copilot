"""FastAPI approval UI (FR10, FR11).

Only a health check exists so the app container boots; the approval form is
built in a later session.
"""

from fastapi import FastAPI

app = FastAPI(title="Migration Copilot")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe for Compose."""
    return {"status": "ok"}
