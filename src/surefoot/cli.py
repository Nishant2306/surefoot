"""`surefoot demo`: watch a run finish, with an optional worker crash on the way."""

from __future__ import annotations

import argparse
import asyncio
import sys

from .adapters.fake_model import FakeModel, invoice_export_script
from .adapters.memory import MemoryArtifacts, MemoryQueue, MemoryStore, SystemClock
from .engine import Engine, NoFaults
from .local import KillOnce, LocalRunner
from .snapshot import load_snapshot
from .state import Limits, Run, StageId


def timeline(run: Run) -> str:
    rows = [f"{'stage':<14}{'try':<5}{'start':>7}{'end':>8}  outcome"]
    attempts = sorted(
        (
            (a.started_at, stage.id, n, a)
            for stage in run.stages.values()
            for n, a in enumerate(stage.attempts, start=1)
        ),
    )
    for started, stage_id, number, attempt in attempts:
        start = (started - run.created_at).total_seconds()
        end = (
            f"{(attempt.ended_at - run.created_at).total_seconds():.2f}s"
            if attempt.ended_at
            else "-"
        )
        outcome = attempt.outcome or "running"
        rows.append(f"{stage_id:<14}{number:<5}{start:>6.2f}s{end:>8}  {outcome}")
    return "\n".join(rows)


async def demo(kill: StageId | None) -> int:
    queue = MemoryQueue()
    engine = Engine(
        store=MemoryStore(),
        queue=queue,
        artifacts=MemoryArtifacts(),
        model=FakeModel(invoice_export_script(load_snapshot("invoice-export")), latency=0.4),
        clock=SystemClock(),
        limits=Limits(lease_seconds=2, run_deadline_seconds=30, redispatch_after_seconds=2),
        faults=KillOnce(kill) if kill else NoFaults(),
    )
    run, _ = await engine.submit(owner="demo", snapshot_id="invoice-export", idempotency_key="demo")
    run = await LocalRunner(engine, queue, tick=0.1).finish(run.id)
    print(timeline(run))
    print(
        f"\nrun {run.status}: {run.model_calls} model calls, "
        f"{run.usage.reported_calls} with reported usage (scripted model, no cost)\n"
    )
    if run.published:
        print(await engine.get_brief(owner="demo", run_id=run.id))
    return 0 if run.status == "succeeded" else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="surefoot")
    commands = parser.add_subparsers(dest="command", required=True)
    demo_parser = commands.add_parser("demo", help="run the sample issue with a scripted model")
    demo_parser.add_argument(
        "--kill",
        type=StageId,
        metavar="STAGE",
        help=f"lose the worker once during this stage ({', '.join(StageId)})",
    )
    args = parser.parse_args()
    return asyncio.run(demo(args.kill))


if __name__ == "__main__":
    sys.exit(main())
