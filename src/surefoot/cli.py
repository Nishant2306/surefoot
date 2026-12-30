"""The `surefoot` command: a demo run, a local API server and access tokens."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import logging
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from .adapters.memory import MemoryArtifacts, MemoryDemo, MemoryQueue, MemoryStore, SystemClock
from .config import FIXTURE, ConfigError, make_model, parse_tokens
from .demo import Demo
from .engine import Engine
from .local import KillOnce, LocalRunner
from .ports import ModelClient
from .state import Limits, Run, RunStatus, StageId, WorkflowId


def timeline(run: Run) -> str:
    rows = [f"{'stage':<14}{'try':<5}{'start':>8}{'end':>9}  outcome"]
    attempts = sorted(
        (
            (attempt.started_at, stage.id, number, attempt)
            for stage in run.stages.values()
            for number, attempt in enumerate(stage.attempts, start=1)
        ),
        key=lambda row: row[:3],
    )
    for started, stage_id, number, attempt in attempts:
        start = (started - run.created_at).total_seconds()
        ended = attempt.ended_at or run.finished_at or started
        end = (ended - run.created_at).total_seconds()
        outcome = attempt.outcome or "running"
        detail = f" ({attempt.error})" if attempt.error else ""
        rows.append(f"{stage_id:<14}{number:<5}{start:>7.2f}s{end:>8.2f}s  {outcome}{detail}")
    return "\n".join(rows)


def local_engine(
    model: ModelClient, limits: Limits, model_timeout: float, queue: MemoryQueue
) -> Engine:
    return Engine(
        store=MemoryStore(),
        queue=queue,
        artifacts=MemoryArtifacts(),
        model=model,
        clock=SystemClock(),
        limits=limits,
        model_timeout_seconds=model_timeout,
    )


def serve(model: str, port: int) -> int:
    """Run the API and a worker in one process, keeping everything in memory."""
    import uvicorn

    from .web import create_api

    @asynccontextmanager
    async def engine() -> AsyncIterator[Engine]:
        async with httpx.AsyncClient(timeout=None) as client:
            queue = MemoryQueue()
            ready = local_engine(*make_model(model, client), queue)
            worker = asyncio.create_task(LocalRunner(ready, queue, tick=0.1).serve())
            try:
                yield ready
            finally:
                worker.cancel()

    token, entry = new_token("local")
    visits = MemoryDemo()
    app = create_api(engine, parse_tokens(entry), lambda e: Demo(e, visits, FIXTURE))
    print(f"Demo page: http://127.0.0.1:{port}\nAPI docs: http://127.0.0.1:{port}/docs")
    print(f"Access token for this session: {token}")
    uvicorn.run(app, port=port, log_level="warning")
    return 0


def new_token(owner: str) -> tuple[str, str]:
    """An access token, and the entry that lets the API recognise it."""
    token = secrets.token_urlsafe(32)
    return token, f"{owner}:{hashlib.sha256(token.encode()).hexdigest()}"


async def demo(kill: StageId | None, model: str, workflow: WorkflowId) -> int:
    async with httpx.AsyncClient(timeout=None) as client:  # The engine enforces the timeout.
        queue = MemoryQueue()
        engine = local_engine(*make_model(model, client), queue)
        if kill:
            engine.faults = KillOnce(kill)
        run, _ = await engine.submit(
            owner="demo", snapshot_id=FIXTURE, idempotency_key="demo", workflow=workflow
        )
        run = await LocalRunner(engine, queue, tick=0.1).finish(run.id)
        print(timeline(run))
        reason = f" ({run.error})" if run.error else ""
        print(
            f"\nrun {run.status}{reason}: {run.workflow} workflow on {run.model}, "
            f"{run.model_calls} model calls ({run.usage.reported_calls} reported), "
            f"{run.usage.input_tokens} tokens in, {run.usage.output_tokens} out\n"
        )
        if run.published:
            print(await engine.get_markdown(owner="demo", run_id=run.id))
        return 0 if run.status in (RunStatus.SUCCEEDED, RunStatus.NEEDS_REVIEW) else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="surefoot")
    commands = parser.add_subparsers(dest="command", required=True)
    demo_parser = commands.add_parser("demo", help="run the sample issue")
    demo_parser.add_argument(
        "--model", default="fake", help="fake (default), gemini[:model] or ollama[:model]"
    )
    demo_parser.add_argument(
        "--workflow", type=WorkflowId, choices=list(WorkflowId), default=WorkflowId.TEAM
    )
    demo_parser.add_argument(
        "--kill",
        type=StageId,
        metavar="STAGE",
        help=f"lose the worker once during this stage ({', '.join(StageId)})",
    )
    serve_parser = commands.add_parser("serve", help="run the API locally, in memory")
    serve_parser.add_argument("--model", default="fake", help="as for demo")
    serve_parser.add_argument("--port", type=int, default=8000)
    token_parser = commands.add_parser("token", help="create an API access token")
    token_parser.add_argument("owner", help="who the token belongs to")

    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # Model text may not fit a Windows code page.
    try:
        if args.command == "token":
            token, entry = new_token(args.owner)
            print(f"Token (keep this secret): {token}\nSUREFOOT_API_TOKENS entry: {entry}")
            return 0
        if args.command == "serve":
            return serve(args.model, args.port)
        return asyncio.run(demo(args.kill, args.model, args.workflow))
    except ConfigError as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
