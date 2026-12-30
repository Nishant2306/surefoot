"""Two web services from one codebase.

The API is what people call. The worker is private: in the cloud, only Cloud Tasks and
Cloud Scheduler may reach it. Keeping them apart means the public service has no route
that runs a stage, and never holds the model key.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from functools import partial
from importlib.resources import files
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .config import cloud_demo, cloud_engine, parse_tokens, required
from .demo import Demo, DemoStatus, Refusal, Refused, visitor_address
from .engine import MAX_ISSUE_CHARS, Engine
from .ports import IdempotencyConflict, NotFound, Task, TooManyActiveRuns
from .snapshot import Citation, Snapshot
from .state import (
    AttemptOutcome,
    ErrorCode,
    Kill,
    Run,
    RunStatus,
    StageId,
    StageStatus,
    Usage,
    WorkflowId,
)
from .transitions import TransitionRejected
from .workflow.schemas import Brief, Claim

EngineContext = Callable[[], AbstractAsyncContextManager[Engine]]
DemoFactory = Callable[[Engine], Demo]

REFUSALS = {
    Refusal.CLOSED: (503, "Live runs are switched off right now."),
    Refusal.DAY_FULL: (429, "Today's live runs are used up. They reset at midnight UTC."),
    Refusal.VISITOR_FULL: (429, "You have used your live runs for today."),
    Refusal.BUSY: (429, "Other visitors have runs going. Try again in half a minute."),
}

# The page loads its own files and one font, and nothing else.
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(max_length=100)
    issue: str | None = Field(default=None, max_length=MAX_ISSUE_CHARS, pattern=r"\S")
    workflow: WorkflowId = WorkflowId.TEAM


class AttemptView(BaseModel):
    """An attempt without its token, which is what lets a worker change the run."""

    started_at: datetime
    ended_at: datetime | None
    outcome: AttemptOutcome | None
    error: ErrorCode | None


class StageView(BaseModel):
    id: StageId
    status: StageStatus
    attempts: list[AttemptView]


class RunView(BaseModel):
    id: str
    status: RunStatus
    error: ErrorCode | None
    workflow: WorkflowId
    workflow_version: str
    snapshot_id: str
    model: str
    created_at: datetime
    deadline: datetime
    finished_at: datetime | None
    stages: list[StageView]
    model_calls: int
    usage: Usage
    has_brief: bool

    @classmethod
    def of(cls, run: Run) -> RunView:
        return cls(
            **run.model_dump(include=set(cls.model_fields) - {"stages", "usage", "has_brief"}),
            stages=[
                StageView(
                    id=stage.id,
                    status=stage.status,
                    attempts=[
                        AttemptView(**a.model_dump(include=set(AttemptView.model_fields)))
                        for a in stage.attempts
                    ],
                )
                for stage in run.stages.values()
            ],
            usage=run.usage,
            has_brief=run.published is not None,
        )


class DemoRunView(RunView):
    lease_seconds: float
    kill: Kill | None

    @classmethod
    def of(cls, run: Run) -> DemoRunView:
        return cls(
            **RunView.of(run).model_dump(), lease_seconds=run.limits.lease_seconds, kill=run.kill
        )


class KillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: StageId


class DemoSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    open: bool


def _app(title: str, engine: EngineContext, *, docs: bool) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with engine() as ready:
            app.state.engine = ready
            yield

    app = FastAPI(
        title=title,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


def _owner(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
) -> str:
    """Who is calling. Tokens are kept and looked up by hash, never in the clear."""
    token = credentials.credentials if credentials else ""
    owner: str | None = request.app.state.tokens.get(hashlib.sha256(token.encode()).hexdigest())
    if not token or owner is None:
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})
    return owner


UsesEngine = Annotated[Engine, Depends(_engine)]
Owner = Annotated[str, Depends(_owner)]


def _demo(request: Request, engine: UsesEngine) -> Demo:
    demo: Demo = request.app.state.demo(engine)
    return demo


def _visitor(request: Request) -> str:
    peer = request.client.host if request.client else ""
    return visitor_address(request.headers.get("x-forwarded-for", ""), peer)


UsesDemo = Annotated[Demo, Depends(_demo)]
Visitor = Annotated[str, Depends(_visitor)]


def create_api(
    engine: EngineContext, tokens: dict[str, str], demo: DemoFactory | None = None
) -> FastAPI:
    """The public API. `tokens` maps the SHA-256 of each access token to its owner."""
    app = _app("Surefoot", engine, docs=True)
    app.state.tokens = tokens

    def problem(status: int, message: str) -> Callable[[Request, Exception], JSONResponse]:
        return lambda request, error: JSONResponse({"detail": message}, status)

    app.add_exception_handler(NotFound, problem(404, "not found"))
    app.add_exception_handler(
        IdempotencyConflict, problem(409, "this Idempotency-Key was used for a different request")
    )
    app.add_exception_handler(TooManyActiveRuns, problem(429, "too many active runs"))

    @app.post("/runs", status_code=202)
    async def submit(
        body: RunRequest,
        response: Response,
        engine: UsesEngine,
        owner: Owner,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=200)],
    ) -> RunView:
        """Start a run. Repeating a request with the same key returns the same run (200)."""
        run, created = await engine.submit(
            owner=owner,
            snapshot_id=body.snapshot_id,
            issue=body.issue,
            workflow=body.workflow,
            idempotency_key=idempotency_key,
        )
        if not created:
            response.status_code = 200
        response.headers["Location"] = f"/runs/{run.id}"
        return RunView.of(run)

    @app.get("/runs/{run_id}")
    async def status(run_id: str, engine: UsesEngine, owner: Owner) -> RunView:
        return RunView.of(await engine.get_run(owner=owner, run_id=run_id))

    @app.post("/runs/{run_id}/cancel")
    async def cancel(run_id: str, engine: UsesEngine, owner: Owner) -> RunView:
        """Cancel a run. If it already finished, its outcome is returned unchanged."""
        return RunView.of(await engine.cancel(owner=owner, run_id=run_id))

    @app.get("/runs/{run_id}/artifact", response_class=PlainTextResponse)
    async def artifact(run_id: str, engine: UsesEngine, owner: Owner) -> PlainTextResponse:
        """The finished brief, as Markdown."""
        brief = await engine.get_markdown(owner=owner, run_id=run_id)
        return PlainTextResponse(brief, media_type="text/markdown")

    if demo is not None:
        _add_demo(app, demo)
    return app


def _add_demo(app: FastAPI, factory: DemoFactory) -> None:
    """The public page and the few things a visitor without a token may do."""

    app.state.demo = factory

    @app.exception_handler(Refused)
    async def refused(request: Request, error: Refused) -> JSONResponse:
        status, message = REFUSALS[error.reason]
        return JSONResponse({"detail": message, "reason": error.reason}, status)

    @app.exception_handler(TransitionRejected)
    async def too_late(request: Request, error: TransitionRejected) -> JSONResponse:
        return JSONResponse({"detail": "too late", "reason": error.reason}, 409)

    @app.get("/demo")
    async def status(demo: UsesDemo, visitor: Visitor) -> DemoStatus:
        return await demo.status(visitor)

    @app.put("/demo")
    async def switch(body: DemoSwitch, demo: UsesDemo, owner: Owner) -> DemoSwitch:
        """The off switch. Needs an access token."""
        await demo.store.set_open(body.open)
        return body

    @app.get("/demo/issue")
    async def issue(demo: UsesDemo) -> dict[str, Any]:
        snapshot = demo.snapshot
        return {
            "title": snapshot.title,
            "issue": snapshot.issue,
            "files": [{"path": s.path, "lines": len(s.lines)} for s in snapshot.sources],
        }

    @app.post("/demo/runs", status_code=202)
    async def start(
        demo: UsesDemo,
        visitor: Visitor,
        idempotency_key: Annotated[str, Header(min_length=16, max_length=100)],
    ) -> DemoRunView:
        return DemoRunView.of(await demo.start(address=visitor, key=idempotency_key))

    @app.get("/demo/runs/{run_id}")
    async def follow(run_id: str, demo: UsesDemo) -> DemoRunView:
        return DemoRunView.of(await demo.get(run_id))

    @app.post("/demo/runs/{run_id}/kill")
    async def kill(run_id: str, body: KillRequest, demo: UsesDemo) -> DemoRunView:
        """Kill the worker on a stage, just before it records its result. Once per run."""
        return DemoRunView.of(await demo.kill(run_id, body.stage))

    @app.get("/demo/runs/{run_id}/brief")
    async def brief(run_id: str, demo: UsesDemo) -> dict[str, Any]:
        return cited_brief(*await demo.brief(run_id))

    @app.middleware("http")
    async def page_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        if not request.url.path.startswith(("/docs", "/openapi")):  # Its page uses a CDN.
            for name, value in PAGE_HEADERS.items():
                response.headers.setdefault(name, value)
        return response

    # Last, because it answers every path that nothing above has claimed.
    app.mount("/", StaticFiles(directory=str(files("surefoot") / "site"), html=True))


def cited_brief(brief: Brief, snapshot: Snapshot, draft: bool) -> dict[str, Any]:
    """The brief with every cited line filled in, so a reader can check each claim."""

    def cite(citation: Citation) -> dict[str, Any]:
        source = snapshot.source(citation.source_id)
        start, end = citation.start_line, citation.end_line
        return {
            "path": source.path if source else citation.source_id,
            "start": start,
            "end": end,
            "lines": source.lines[start - 1 : end] if source else (),
        }

    def claims(found: tuple[Claim, ...]) -> list[dict[str, Any]]:
        return [
            {"text": c.text, "kind": c.kind, "citations": [cite(x) for x in c.citations]}
            for c in found
        ]

    return {
        "title": snapshot.title,
        "draft": draft,
        "summary": brief.summary,
        "requirements": claims(brief.requirements),
        "affected_components": claims(brief.affected_components),
        "test_plan": claims(brief.test_plan),
        "open_questions": brief.open_questions,
    }


def create_worker(engine: EngineContext) -> FastAPI:
    """The private worker. Cloud Run checks the caller's identity before we see a request."""
    app = _app("Surefoot worker", engine, docs=False)

    @app.post("/tasks")
    async def handle(task: Task, engine: UsesEngine) -> dict[str, str]:
        """A 200 means the task is dealt with. Any error makes Cloud Tasks deliver it again."""
        try:
            return {"result": await engine.handle(task)}
        except NotFound:
            return {"result": "unknown_run"}  # Retrying cannot bring it back.

    @app.post("/sweep")
    async def sweep(engine: UsesEngine) -> dict[str, str]:
        await engine.recover_all()
        return {"result": "swept"}

    return app


def api() -> FastAPI:
    """Entry point: `uvicorn --factory surefoot.web:api`."""
    engine = partial(cloud_engine, runs_stages=False)
    return create_api(engine, parse_tokens(required("SUREFOOT_API_TOKENS")), cloud_demo)


def worker() -> FastAPI:
    """Entry point: `uvicorn --factory surefoot.web:worker`."""
    return create_worker(partial(cloud_engine, runs_stages=True))
