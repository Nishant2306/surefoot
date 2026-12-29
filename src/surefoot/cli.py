"""`surefoot demo`: watch a run finish, with an optional worker crash on the way."""

from __future__ import annotations

import argparse
import asyncio
import io
import logging
import os
import sys
from pathlib import Path

import httpx

from .adapters import gemini, ollama
from .adapters.fake_model import FakeModel, invoice_export_script
from .adapters.memory import MemoryArtifacts, MemoryQueue, MemoryStore, SystemClock
from .engine import Engine, NoFaults
from .local import KillOnce, LocalRunner
from .ports import ModelClient
from .snapshot import load_snapshot
from .state import Limits, Run, RunStatus, StageId, WorkflowId

FIXTURE = "invoice-export"

# Per provider: limits for the run, and how long to wait for one model call.
SETTINGS = {
    "fake": (Limits(lease_seconds=2, run_deadline_seconds=30, redispatch_after_seconds=2), 1.5),
    "gemini": (Limits(lease_seconds=45, max_stage_attempts=5, backoff_base_seconds=2), 40),
    "ollama": (Limits(lease_seconds=330, run_deadline_seconds=2400), 300),
}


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


def setting(name: str, env_file: Path = Path(".env")) -> str:
    """Read a setting from the environment, or from a local .env file."""
    if value := os.environ.get(name):
        return value
    if env_file.is_file():
        for line in env_file.read_text("utf-8-sig").splitlines():
            key, found, value = line.partition("=")
            if found and key.strip() == name:
                return value.strip().strip("\"'")
    return ""


def make_model(spec: str, client: httpx.AsyncClient) -> ModelClient:
    """Build a model from `provider` or `provider:model`."""
    provider, _, model = spec.partition(":")
    if provider == "fake" and not model:
        return FakeModel(invoice_export_script(load_snapshot(FIXTURE)), latency=0.4)
    if provider == "gemini":
        key = setting("GEMINI_API_KEY")
        if not key:
            raise SystemExit("Set GEMINI_API_KEY in the environment or in .env")
        return gemini.GeminiModel(client, key, model or gemini.DEFAULT_MODEL)
    if provider == "ollama":
        return ollama.OllamaModel(client, model or ollama.DEFAULT_MODEL)
    raise SystemExit(f"Unknown model {spec!r}. Use fake, gemini or ollama[:model]")


async def demo(kill: StageId | None, model: str, workflow: WorkflowId) -> int:
    async with httpx.AsyncClient(timeout=None) as client:  # The engine enforces the timeout.
        chosen = make_model(model, client)
        limits, model_timeout = SETTINGS[model.partition(":")[0]]
        queue = MemoryQueue()
        engine = Engine(
            store=MemoryStore(),
            queue=queue,
            artifacts=MemoryArtifacts(),
            model=chosen,
            clock=SystemClock(),
            limits=limits,
            model_timeout_seconds=model_timeout,
            faults=KillOnce(kill) if kill else NoFaults(),
        )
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
            print(await engine.get_brief(owner="demo", run_id=run.id))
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
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # Model text may not fit a Windows code page.
    return asyncio.run(demo(args.kill, args.model, args.workflow))


if __name__ == "__main__":
    sys.exit(main())
