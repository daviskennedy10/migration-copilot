"""FastAPI approval UI (FR1, FR9, FR10, FR11).

POST /runs                 submit a request (text + allow_destructive checkbox)
GET  /runs                 list runs with status
GET  /runs/{id}            the run page; the approval form when it is waiting
GET  /runs/{id}/status     small HTMX fragment polled while the run works
POST /runs/{id}/decision   approve / reject / reject with feedback

The graph runs in a background task, so every request returns at once. The
form is only a convenience: the approval node re-validates every decision in
code (hash, phrase, feedback), so a hand-crafted POST gets nothing the form
would not.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from copilot.runs import AWAITING, RUNNING, RunService

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _default_service():
    """Production wiring: PostgresSaver + run index on copilot_meta, real services."""
    from copilot.checkpoint import open_checkpointer
    from copilot.deps import Deps
    from copilot.graph import build_graph
    from copilot.runs import PostgresRunIndex

    saver, pool = open_checkpointer()
    return RunService(build_graph(checkpointer=saver, deps=Deps()), PostgresRunIndex(pool)), pool


def create_app(service: RunService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = None
        if service is None:
            app.state.service, pool = _default_service()
        else:
            app.state.service = service
        yield
        if pool is not None:
            pool.close()

    app = FastAPI(title="Migration Copilot", lifespan=lifespan)

    def svc(request: Request) -> RunService:
        return request.app.state.service

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness probe for Compose."""
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/runs", status_code=303)

    @app.get("/runs", response_class=HTMLResponse)
    def list_runs(request: Request):
        return TEMPLATES.TemplateResponse(request, "runs.html", {"runs": svc(request).list()})

    @app.post("/runs")
    def create_run(request: Request, background: BackgroundTasks, text: str = Form(""),
                   allow_destructive: bool = Form(False)):
        service = svc(request)
        run_id = service.submit(text, allow_destructive)
        background.add_task(service.execute, run_id)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def show_run(request: Request, run_id: str):
        view = svc(request).view(run_id)
        if view is None:
            raise HTTPException(404, "no such run")
        return TEMPLATES.TemplateResponse(request, "run.html", {"run": view, "AWAITING": AWAITING,
                                                                "RUNNING": RUNNING})

    @app.get("/runs/{run_id}/status", response_class=HTMLResponse)
    def run_status(request: Request, run_id: str, seen: str = ""):
        view = svc(request).view(run_id)
        if view is None:
            raise HTTPException(404, "no such run")
        if seen and view.status != seen:
            return Response(headers={"HX-Refresh": "true"})  # status changed: reload the page
        return TEMPLATES.TemplateResponse(request, "_status.html", {"run": view, "RUNNING": RUNNING})

    @app.post("/runs/{run_id}/decision")
    def decide(request: Request, run_id: str, background: BackgroundTasks,
               action: str = Form(...), approver: str = Form(""), feedback: str = Form(""),
               typed_phrase: str = Form(""), approved_hash: str = Form("")):
        service = svc(request)
        if service.view(run_id) is None:
            raise HTTPException(404, "no such run")
        refusal = service.claim_decision(run_id)
        if refusal:
            raise HTTPException(409, refusal)
        decision = {"action": action, "approver": approver, "feedback": feedback,
                    "typed_phrase": typed_phrase or None, "approved_hash": approved_hash or None}
        background.add_task(service.resume, run_id, decision)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    return app


app = create_app()
