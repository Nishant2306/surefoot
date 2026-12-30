"""Makes the runs: every request through both workflows, and some with a lost worker."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from surefoot.adapters.memory import MemoryQueue
from surefoot.cli import local_engine
from surefoot.local import KillOnce, LocalRunner
from surefoot.ports import FaultPoint, ModelClient, ModelError, ModelRequest, ModelResponse
from surefoot.state import AttemptOutcome, Limits, StageId, WorkflowId

from .cases import Case
from .records import Job, Record, load_all, save

USUAL_CALLS = 8  # A team run with one revision, and one retry.
MOST_CALLS = 12  # What one run may use at most.
KILLS = (StageId.PLAN, StageId.REQUIREMENTS, StageId.REPOSITORY, StageId.DRAFT, StageId.REVIEW)


class StopEarly(Exception):
    """Going on would waste calls or record a failure that is not the workflow's fault."""


class Meter:
    """Counts calls to the model, and keeps to a number of calls a minute and in total."""

    def __init__(self, model: ModelClient, *, per_minute: int, most: int) -> None:
        self._model = model
        self._per_minute = per_minute
        self._most = most
        self._recent: deque[float] = deque()
        self.calls = 0
        self.refused: str | None = None

    @property
    def name(self) -> str:
        return self._model.name

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        self._recent.append(time.monotonic())
        try:
            return await self._model.generate(request)
        except ModelError as error:
            # A wrong key or an empty daily quota says nothing about the workflow.
            if not error.retryable and "HTTP" in str(error):
                self.refused = str(error)
            raise

    async def make_room(self, calls: int, *, most: int | None = None) -> None:
        """Wait until `calls` more fit in this minute. Waiting here keeps it out of run times."""
        if self.calls + (most or calls) > self._most:
            raise StopEarly(f"{self.calls} calls made, and the next step could pass {self._most}")
        calls = min(calls, self._per_minute)
        while True:
            now = time.monotonic()
            while self._recent and now - self._recent[0] >= 60:
                self._recent.popleft()
            if len(self._recent) + calls <= self._per_minute:
                return
            await asyncio.sleep(60 - (now - self._recent[0]))

    def check(self) -> None:
        if self.refused:
            raise StopEarly(self.refused)


def plan_jobs(cases: Iterable[str], kills: int) -> list[Job]:
    """Both workflows for each request, taking turns to go first, then the runs with a kill."""
    names = list(cases)
    jobs = []
    for number, case in enumerate(names):
        pair = [Job(case=case, workflow=w) for w in (WorkflowId.TEAM, WorkflowId.SOLO)]
        jobs += pair if number % 2 == 0 else pair[::-1]
    # Spread over the requests and the stages, instead of the first few of each.
    step = max(1, len(names) // kills) if kills else 1
    jobs += [
        Job(case=case, workflow=WorkflowId.TEAM, kill=KILLS[number % len(KILLS)])
        for number, case in enumerate(names[::step][:kills])
    ]
    return jobs


async def run_job(
    job: Job, case: Case, model: ModelClient, limits: Limits, call_seconds: float
) -> Record:
    queue = MemoryQueue()
    engine = local_engine(model, limits, call_seconds, queue)
    engine.load_snapshot = lambda _: case.snapshot
    if job.kill:
        # Like the demo's kill button: the work is done and stored, but not yet recorded.
        engine.faults = KillOnce(job.kill, FaultPoint.AFTER_ARTIFACT)
    runner = LocalRunner(engine, queue, tick=0.1)
    submitted, _ = await engine.submit(
        owner="evals", snapshot_id=case.id, idempotency_key=job.name, workflow=job.workflow
    )
    run = await runner.finish(submitted.id)
    brief = None
    if run.published:
        brief, _, _ = await engine.get_brief(owner="evals", run_id=run.id)
    assert run.finished_at is not None
    return Record(
        job=job,
        snapshot=case.snapshot.sha256,
        model=run.model,
        workflow_version=run.workflow_version,
        limits=run.limits,
        started_at=run.created_at,
        status=run.status,
        error=run.error,
        seconds=round((run.finished_at - run.created_at).total_seconds(), 2),
        killed=runner.killed > 0,
        model_calls=run.model_calls,
        usage=run.usage,
        failed_attempts=tuple(
            f"{stage.id}: {attempt.error or attempt.outcome}"
            for stage in run.stages.values()
            for attempt in stage.attempts
            if attempt.outcome is not AttemptOutcome.SUCCEEDED
        ),
        approved_first=brief is not None
        and run.stages[StageId.REVIEW].output is not None
        # A final review only happens when the first draft was sent back.
        and run.stages[StageId.FINAL_REVIEW].output is None,
        brief=brief,
    )


async def run_all(
    jobs: Iterable[Job],
    cases: Mapping[str, Case],
    folder: Path,
    meter: Meter,
    limits: Limits,
    call_seconds: float,
    say: Callable[[str], None] = print,
) -> None:
    """Make every run that is not saved yet. Safe to stop and start again."""
    done = load_all(folder, Record)
    for job in jobs:
        case = cases[job.case]
        if (old := done.get(job.name)) is not None:
            if old.snapshot != case.snapshot.sha256 or old.model != meter.name:
                raise StopEarly(f"{job.name} was made with other files or another model")
            continue
        await meter.make_room(USUAL_CALLS, most=MOST_CALLS)
        record = await run_job(job, case, meter, limits, call_seconds)
        meter.check()
        save(folder, job.name, record)
        say(f"{job.name}: {record.status} in {record.seconds:.1f} s, {record.model_calls} calls")
