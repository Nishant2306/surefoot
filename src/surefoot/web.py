"""Two web services from one codebase.

The API is what people call. The worker is private: in the cloud, only Cloud Tasks and
Cloud Scheduler may reach it. Keeping them apart means the public service has no route
that runs a stage, and never holds the model key.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from functools import partial
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .config import cloud_engine, parse_tokens, required
from .engine import MAX_ISSUE_CHARS, Engine
from .ports import IdempotencyConflict, NotFound, Task, TooManyActiveRuns
from .state import (
    AttemptOutcome,
    ErrorCode,
    Run,
    RunStatus,
    StageId,
    StageStatus,
    Usage,
    WorkflowId,
)

EngineContext = Callable[[], AbstractAsyncContextManager[Engine]]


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


def create_api(engine: EngineContext, tokens: dict[str, str]) -> FastAPI:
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
        brief = await engine.get_brief(owner=owner, run_id=run_id)
        return PlainTextResponse(brief, media_type="text/markdown")

    return app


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
    return create_api(engine, parse_tokens(required("SUREFOOT_API_TOKENS")))


def worker() -> FastAPI:
    """Entry point: `uvicorn --factory surefoot.web:worker`."""
    return create_worker(partial(cloud_engine, runs_stages=True))
