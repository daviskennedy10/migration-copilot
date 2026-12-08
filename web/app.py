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

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from copilot.runs import AWAITING, RUNNING, RunService
from web.auth import parse_users, require_user

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _default_service():
    """Production wiring: PostgresSaver + run index on copilot_meta, real services."""
    from copilot.checkpoint import open_checkpointer
    from copilot.deps import Deps
    from copilot.graph import build_graph
    from copilot.config import get_settings
    from copilot.guards.limits import PostgresRateLimiter
    from copilot.memory.store import PostgresMemoryStore
    from copilot.runs import PostgresRunIndex

    saver, pool = open_checkpointer()
    deps = Deps(memory=PostgresMemoryStore(pool))
    limiter = PostgresRateLimiter(pool, max_per_hour=get_settings().max_runs_per_hour)
    graph = build_graph(checkpointer=saver, deps=deps)
    return RunService(graph, PostgresRunIndex(pool), limiter=limiter, tracer=deps.tracer), pool


def create_app(service: RunService | None = None, users: dict[str, str] | None = None) -> FastAPI:
    """users: name -> password; default from APPROVER_USERS. No users locks every route but /healthz."""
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
    if users is None:
        from copilot.config import get_settings

        users = parse_users(get_settings().approver_users.get_secret_value())
    app.state.users = users
    # Every route on this router needs a valid user; /healthz stays open for the liveness probe.
    router = APIRouter(dependencies=[Depends(require_user)])

    def svc(request: Request) -> RunService:
        return request.app.state.service

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness probe for Compose."""
        return {"status": "ok"}

    @router.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/runs", status_code=303)

    @router.get("/runs", response_class=HTMLResponse)
    def list_runs(request: Request, user: str = Depends(require_user)):
        return TEMPLATES.TemplateResponse(request, "runs.html", {"runs": svc(request).list(), "user": user})

    @router.post("/runs")
    def create_run(request: Request, background: BackgroundTasks, text: str = Form(""),
                   allow_destructive: bool = Form(False), user: str = Depends(require_user)):
        from copilot.guards.limits import RateLimited

        service = svc(request)
        try:
            run_id = service.submit(text, allow_destructive, user)
        except RateLimited as exc:
            raise HTTPException(429, str(exc)) from exc
        background.add_task(service.execute, run_id)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @router.get("/runs/{run_id}.json")
    def run_json(request: Request, run_id: str):
        """Machine-readable view for scripts and transcripts: status, payload, result."""
        view = svc(request).view(run_id)
        if view is None:
            raise HTTPException(404, "no such run")
        v = view.values
        dump = lambda key: v[key].model_dump(mode="json") if v.get(key) is not None else None  # noqa: E731
        return {"run_id": run_id, "request": view.row.request, "status": view.status, "error": view.error,
                "payload": view.payload, "plan": dump("plan"), "approval": dump("approval"),
                "apply_result": dump("apply_result"), "report": v.get("report"),
                "memory_context": v.get("memory_context", []), "retry_count": v.get("retry_count", 0), "overall_attempt": v.get("overall_attempt", 0),
                "human_rounds": v.get("human_rounds", 0),
                "failures": [f.model_dump(mode="json") for f in v.get("failures", [])]}

    @router.get("/runs/{run_id}", response_class=HTMLResponse)
    def show_run(request: Request, run_id: str, user: str = Depends(require_user)):
        view = svc(request).view(run_id)
        if view is None:
            raise HTTPException(404, "no such run")
        return TEMPLATES.TemplateResponse(request, "run.html", {"run": view, "AWAITING": AWAITING,
                                                                "RUNNING": RUNNING, "user": user})

    @router.get("/runs/{run_id}/status", response_class=HTMLResponse)
    def run_status(request: Request, run_id: str, seen: str = ""):
        view = svc(request).view(run_id)
        if view is None:
            raise HTTPException(404, "no such run")
        if seen and view.status != seen:
            return Response(headers={"HX-Refresh": "true"})  # status changed: reload the page
        return TEMPLATES.TemplateResponse(request, "_status.html", {"run": view, "RUNNING": RUNNING})

    @router.post("/runs/{run_id}/decision")
    def decide(request: Request, run_id: str, background: BackgroundTasks,
               action: str = Form(""), feedback: str = Form(""),
               typed_phrase: str = Form(""), approved_hash: str = Form(""),
               user: str = Depends(require_user)):
        service = svc(request)
        if service.view(run_id) is None:
            raise HTTPException(404, "no such run")
        refusal = service.claim_decision(run_id)
        if refusal:
            raise HTTPException(409, refusal)
        # The approver is the authenticated user; any "approver" form field is ignored.
        decision = {"action": action, "approver": user, "feedback": feedback,
                    "typed_phrase": typed_phrase or None, "approved_hash": approved_hash or None}
        background.add_task(service.resume, run_id, decision)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    app.include_router(router)
    return app


app = create_app()
