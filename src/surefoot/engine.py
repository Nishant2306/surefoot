"""The harness. Accepts runs, executes one stage per delivered task, and repairs damage."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from . import transitions
from .ports import (
    ArtifactStore,
    Clock,
    FaultInjector,
    FaultPoint,
    ModelClient,
    ModelError,
    ModelRequest,
    NotFound,
    RecoverTask,
    StageTask,
    StateStore,
    Task,
    TaskQueue,
    WorkerKilled,
)
from .snapshot import Snapshot, load_snapshot
from .state import ErrorCode, Limits, Run, RunStatus, StageId, Usage, WorkflowId
from .transitions import Rejection, TransitionRejected
from .workflow.render import render_brief
from .workflow.schemas import Brief
from .workflow.stages import InvalidOutput, StageContext, run_stage

log = logging.getLogger("surefoot")

T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")

MAX_ISSUE_CHARS = 20_000

# Check a lease a moment after it ends, so small clock differences do not matter.
RECOVERY_GRACE = timedelta(seconds=1)


class NoFaults:
    def check(self, point: FaultPoint, stage: StageId, attempt: int) -> None:
        return None


def _lose_worker() -> None:
    raise WorkerKilled


def _new_id() -> str:
    return uuid.uuid4().hex


@dataclass
class Engine:
    store: StateStore
    queue: TaskQueue
    artifacts: ArtifactStore
    model: ModelClient
    clock: Clock
    limits: Limits = field(default_factory=Limits)
    max_active_runs: int = 2
    model_timeout_seconds: float = 30
    faults: FaultInjector = field(default_factory=NoFaults)
    die: Callable[[], None] = _lose_worker  # In the cloud, this ends the process.
    load_snapshot: Callable[[str], Snapshot] = load_snapshot
    new_id: Callable[[], str] = _new_id
    jitter: Callable[[], float] = random.random

    # --- caller-facing operations ---

    async def submit(
        self,
        *,
        owner: str,
        snapshot_id: str,
        idempotency_key: str,
        issue: str | None = None,
        workflow: WorkflowId = WorkflowId.TEAM,
    ) -> tuple[Run, bool]:
        """Start a run. Returns the run, and whether this call created it."""
        snapshot = self.load_snapshot(snapshot_id)
        text = snapshot.issue if issue is None else issue
        if not text.strip() or len(text) > MAX_ISSUE_CHARS:
            raise ValueError(f"issue must be 1 to {MAX_ISSUE_CHARS} characters")
        run = transitions.new_run(
            run_id=self.new_id(),
            owner=owner,
            snapshot_id=snapshot.id,
            issue=text,
            model=self.model.name,
            limits=self.limits,
            workflow=workflow,
            now=self.clock.now(),
        )
        run, created = await self.store.create(
            run,
            idempotency_key=idempotency_key,
            request_hash=hashlib.sha256(f"{snapshot.id}\0{workflow}\0{text}".encode()).hexdigest(),
            max_active=self.max_active_runs,
        )
        # Also for a repeat: if the first request died before dispatching, this finishes the job.
        await self._dispatch(run)
        return run, created

    async def get_run(self, *, owner: str, run_id: str) -> Run:
        run = await self.store.get(run_id)
        if run.owner != owner:
            raise NotFound(run_id)
        return run

    async def cancel(self, *, owner: str, run_id: str) -> Run:
        """Cancel a run. If it already finished, that outcome stands."""
        await self.get_run(owner=owner, run_id=run_id)
        try:
            return await self.store.mutate(
                run_id, lambda r: transitions.cancel(r, now=self.clock.now())
            )
        except TransitionRejected:
            return await self.store.get(run_id)

    async def request_kill(self, *, owner: str, run_id: str, stage: StageId) -> Run:
        """Lose the worker on this stage, once, just before it records its result."""
        await self.get_run(owner=owner, run_id=run_id)
        return await self.store.mutate(
            run_id, lambda r: transitions.request_kill(r, stage, now=self.clock.now())
        )

    async def get_brief(self, *, owner: str, run_id: str) -> tuple[Brief, Snapshot, bool]:
        """The published brief, the files it cites, and whether it is still a draft."""
        run = await self.get_run(owner=owner, run_id=run_id)
        if run.published is None:
            raise NotFound(run_id)
        brief = Brief.model_validate_json(await self.artifacts.get(run.published))
        return brief, self.load_snapshot(run.snapshot_id), run.status is RunStatus.NEEDS_REVIEW

    async def get_markdown(self, *, owner: str, run_id: str) -> str:
        brief, snapshot, draft = await self.get_brief(owner=owner, run_id=run_id)
        return render_brief(brief, snapshot, draft=draft)

    # --- worker operations ---

    async def handle(self, task: Task) -> str:
        """Act on one delivered task. Returns what happened, for logs and tests.

        Duplicate and late deliveries are normal and return without doing any work.
        """
        if isinstance(task, RecoverTask):
            run = await self.recover_run(task.run_id)
            await self._watch(run)
            return "recovered"
        return await self._run_stage(task)

    async def _run_stage(self, task: StageTask) -> str:
        token = self.new_id()
        try:
            run = await self.store.mutate(
                task.run_id,
                lambda r: transitions.claim(
                    r, task.stage, generation=task.generation, token=token, now=self.clock.now()
                ),
            )
        except TransitionRejected as rejected:
            if rejected.reason is Rejection.DEADLINE_PASSED:
                await self.recover_run(task.run_id)
            return rejected.reason.value

        await self._watch(run)
        attempt = len(run.stages[task.stage].attempts)
        self.faults.check(FaultPoint.AFTER_CLAIM, task.stage, attempt)
        usage = Usage()

        async def call_model(system: str, prompt: str, schema: type[T]) -> T:
            nonlocal usage
            # Also re-checks that the run is live, so a cancelled run makes no new calls.
            await self.store.mutate(
                task.run_id,
                lambda r: transitions.reserve_model_call(
                    r, task.stage, token=token, now=self.clock.now()
                ),
            )
            request = ModelRequest(
                stage=task.stage, system=system, prompt=prompt, output_schema=schema
            )
            try:
                async with asyncio.timeout(self.model_timeout_seconds):
                    response = await self.model.generate(request)
            except TimeoutError as exc:
                raise ModelError("model call timed out", retryable=True) from exc
            usage += response.usage
            self.faults.check(FaultPoint.AFTER_MODEL, task.stage, attempt)
            return schema.model_validate_json(response.text)

        async def load(stage: StageId, schema: type[T]) -> T:
            ref = run.stages[stage].output
            if ref is None:
                raise RuntimeError(f"{task.stage} started before {stage} finished")
            return schema.model_validate_json(await self.artifacts.get(ref))

        fail = partial(self._fail, task, token, attempt)
        try:
            work = run_stage(
                StageContext(
                    stage=task.stage,
                    workflow=run.workflow,
                    issue=run.issue,
                    snapshot=self.load_snapshot(run.snapshot_id),
                    call_model=call_model,
                    load=load,
                )
            )
            result = await self._while_renewing(task, token, run.limits.lease_seconds, work)
            ref = await self.artifacts.put(
                f"runs/{task.run_id}/{task.stage}/{token}.json",
                result.output.model_dump_json().encode(),
            )
            self.faults.check(FaultPoint.AFTER_ARTIFACT, task.stage, attempt)
            run = await self._record(
                task,
                attempt,
                lambda r: transitions.complete(
                    r,
                    task.stage,
                    token=token,
                    output=ref,
                    approved=result.approved,
                    usage=usage,
                    now=self.clock.now(),
                ),
            )
        except TransitionRejected as rejected:
            if rejected.reason is Rejection.BUDGET_EXHAUSTED:
                return await fail(ErrorCode.BUDGET_EXHAUSTED, False, usage)
            return rejected.reason.value
        except ModelError as error:
            code = ErrorCode.MODEL_TRANSIENT if error.retryable else ErrorCode.MODEL_PERMANENT
            log.warning("model error: %s %s", task.name, error)
            return await fail(code, error.retryable, usage, error.retry_after)
        except (ValidationError, InvalidOutput):
            return await fail(ErrorCode.INVALID_OUTPUT, True, usage)
        except Exception as error:
            # Log the type only: messages can contain source text or prompts.
            log.error("stage crashed: %s %s", task.name, type(error).__name__)
            return await fail(ErrorCode.INTERNAL, True, usage)

        self.faults.check(FaultPoint.AFTER_COMMIT, task.stage, attempt)
        await self._dispatch(run)
        return "completed"

    async def recover_all(self) -> None:
        """Sweep every unfinished run. Called on a schedule."""
        for run_id in await self.store.list_active():
            await self.recover_run(run_id)

    async def recover_run(self, run_id: str) -> Run:
        run = await self.store.mutate(
            run_id, lambda r: transitions.recover(r, now=self.clock.now())
        )
        await self._dispatch(run)
        return run

    # --- internals ---

    async def _while_renewing(
        self, task: StageTask, token: str, lease_seconds: float, work: Coroutine[Any, Any, R]
    ) -> R:
        """Do the work while renewing the lease. Stop early if the lease is lost.

        The lease is lost when the run is cancelled, times out, or gives the stage to
        another worker. Stopping then avoids paying for an answer nobody can use.
        """

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(lease_seconds / 3)
                try:
                    await self.store.mutate(
                        task.run_id,
                        lambda r: transitions.renew(
                            r, task.stage, token=token, now=self.clock.now()
                        ),
                    )
                except TransitionRejected:
                    raise
                except Exception as error:
                    # The lease still has time left, so try again on the next beat.
                    log.warning("renewal failed: %s %s", task.name, type(error).__name__)

        working, beating = asyncio.create_task(work), asyncio.create_task(heartbeat())
        try:
            await asyncio.wait({working, beating}, return_when=asyncio.FIRST_COMPLETED)
            if working.done():
                return working.result()
            beating.result()  # Raises the rejection that ended the heartbeat.
            raise AssertionError("the heartbeat only ends by raising")
        finally:
            working.cancel()
            beating.cancel()
            await asyncio.gather(working, beating, return_exceptions=True)

    async def _watch(self, run: Run) -> None:
        """Schedule a check for when the next lease ends. The sweep covers any failure here."""
        expiries = [s.lease.expires_at for s in run.stages.values() if s.lease is not None]
        if not expiries:
            return
        due = min(expiries) + RECOVERY_GRACE
        task = RecoverTask(run_id=run.id, due=due)
        try:
            await self.queue.enqueue(task, not_before=due)
        except Exception as error:
            log.warning("watch failed: %s %s", task.name, type(error).__name__)

    async def _fail(
        self,
        task: StageTask,
        token: str,
        attempt: int,
        code: ErrorCode,
        retryable: bool,
        usage: Usage,
        retry_after: float = 0,
    ) -> str:
        jitter = self.jitter()
        try:
            run = await self._record(
                task,
                attempt,
                lambda r: transitions.fail_attempt(
                    r,
                    task.stage,
                    token=token,
                    error=code,
                    retryable=retryable,
                    usage=usage,
                    jitter=jitter,
                    retry_after=retry_after,
                    now=self.clock.now(),
                ),
            )
        except TransitionRejected as rejected:
            return rejected.reason.value
        await self._dispatch(run)
        return code.value

    async def _record(self, task: StageTask, attempt: int, change: Callable[[Run], Run]) -> Run:
        """Write an attempt's outcome, unless this worker has been ordered to die first.

        One atomic write decides which it is, so a kill either lands with the result still
        unrecorded, or arrives after the stage has finished and is refused.
        """

        def apply(run: Run) -> Run:
            if transitions.kill_is_due(run, task.stage, attempt):
                return transitions.land_kill(run, now=self.clock.now())
            return change(run)

        run = await self.store.mutate(task.run_id, apply)
        if transitions.kill_is_due(run, task.stage, attempt):
            log.warning("worker killed on request: %s", task.name)
            self.die()
        return run

    async def _dispatch(self, run: Run) -> None:
        """Send the run's outbox to the queue. Anything that fails stays for recovery."""
        for intent in run.outbox:
            task = StageTask(run_id=run.id, stage=intent.stage, generation=intent.generation)
            try:
                await self.queue.enqueue(task, not_before=intent.not_before)
            except Exception as error:
                log.warning("dispatch failed: %s %s", task.name, type(error).__name__)
                continue
            await self.store.mutate(
                run.id,
                partial(transitions.mark_dispatched, intent=intent, now=self.clock.now()),
            )
