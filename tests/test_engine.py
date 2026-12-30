"""The whole harness in memory: crashes, duplicates, provider errors and access."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

import pytest
from conftest import OWNER, Harness, MakeHarness

from surefoot.adapters.memory import MemoryQueue, SystemClock
from surefoot.local import KillOnce, LocalRunner
from surefoot.ports import (
    FaultPoint,
    IdempotencyConflict,
    ModelError,
    ModelRequest,
    ModelResponse,
    NotFound,
    RecoverTask,
    Task,
    TooManyActiveRuns,
)
from surefoot.state import (
    AttemptOutcome,
    ErrorCode,
    Limits,
    Run,
    RunStatus,
    StageId,
    StageStatus,
    WorkflowId,
)
from surefoot.workflow.schemas import Assignment, Plan, Verdict

HAPPY_PATH = (
    StageId.PLAN,
    StageId.REQUIREMENTS,
    StageId.REPOSITORY,
    StageId.DRAFT,
    StageId.REVIEW,
)


async def test_happy_path_publishes_a_cited_brief(make: MakeHarness) -> None:
    harness = make()
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert [r.stage for r in harness.model.requests].count(StageId.PLAN) == 1
    assert run.model_calls == run.usage.reported_calls == 5
    brief = await harness.engine.get_markdown(owner=OWNER, run_id=run.id)
    assert "`src/invoices/routes.py:11`" in brief
    assert "Draft" not in brief


async def test_specialists_run_at_the_same_time(make: MakeHarness) -> None:
    harness = make()
    both_started = asyncio.Barrier(2)
    generate = harness.model.generate

    async def generate_together(request: ModelRequest) -> ModelResponse:
        if request.stage in (StageId.REQUIREMENTS, StageId.REPOSITORY):
            await both_started.wait()  # Passes only if both are in flight together.
        return await generate(request)

    harness.model.generate = generate_together  # type: ignore[method-assign]
    run = await asyncio.wait_for(harness.run(), timeout=5)
    assert run.status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("point", list(FaultPoint))
@pytest.mark.parametrize("stage", HAPPY_PATH)
async def test_losing_a_worker_anywhere_is_recovered(
    make: MakeHarness, stage: StageId, point: FaultPoint
) -> None:
    harness = make(faults=KillOnce(stage, point))
    run = await harness.run()
    assert harness.runner.killed == 1
    assert run.status is RunStatus.SUCCEEDED
    # Work that was committed before the crash is reused. Everything else runs once more.
    retried = set() if point is FaultPoint.AFTER_COMMIT else {stage}
    assert {s.id for s in run.stages.values() if len(s.attempts) > 1} == retried


async def test_repeated_loss_of_one_stage_fails_the_run(make: MakeHarness) -> None:
    class AlwaysKill(KillOnce):
        def check(self, point: FaultPoint, stage: StageId, attempt: int) -> None:
            self.fired = False
            super().check(point, stage, attempt)

    run = await make(faults=AlwaysKill(StageId.REPOSITORY)).run()
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.WORKER_LOST)
    assert run.published is None


async def test_duplicate_delivery_does_the_work_once(make: MakeHarness) -> None:
    harness = make(duplicate=True)
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert len(harness.model.requests) == 5
    assert len(harness.artifacts.objects) == 5


async def test_rate_limit_is_retried_and_only_for_that_stage(make: MakeHarness) -> None:
    harness = make()
    good = harness.script[StageId.REPOSITORY][0]
    harness = make({StageId.REPOSITORY: [ModelError("429", retryable=True), good]})
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert [a.outcome for a in run.stages[StageId.REPOSITORY].attempts] == [
        AttemptOutcome.ERROR,
        AttemptOutcome.SUCCEEDED,
    ]
    assert harness.calls(StageId.REQUIREMENTS) == 1


async def test_permanent_provider_error_is_not_retried(make: MakeHarness) -> None:
    harness = make({StageId.PLAN: [ModelError("bad key", retryable=False)]})
    run = await harness.run()
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.MODEL_PERMANENT)
    assert harness.calls(StageId.PLAN) == 1


async def test_slow_model_call_times_out_and_is_retried(make: MakeHarness) -> None:
    harness = make()
    harness.engine.model_timeout_seconds = 0.02
    generate = harness.model.generate
    slow = [True]

    async def slow_once(request: ModelRequest) -> ModelResponse:
        if slow.pop() if slow else False:
            await asyncio.sleep(30)
        return await generate(request)

    harness.model.generate = slow_once  # type: ignore[method-assign]
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert run.stages[StageId.PLAN].attempts[0].error is ErrorCode.MODEL_TRANSIENT


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        '{"requirements": {}}',
        Plan(
            requirements=Assignment(questions=("q",), source_ids=("S99",)),
            repository=Assignment(questions=("q",), source_ids=("S2",)),
        ),
    ],
    ids=["not-json", "wrong-shape", "unknown-source"],
)
async def test_invalid_plan_is_retried_then_fails(make: MakeHarness, bad: str | Plan) -> None:
    harness = make()
    good = harness.script[StageId.PLAN][0]
    recovered = await make({StageId.PLAN: [bad, good]}).run()
    assert recovered.status is RunStatus.SUCCEEDED
    failed = await make({StageId.PLAN: [bad]}).run()
    assert (failed.status, failed.error) == (RunStatus.FAILED, ErrorCode.INVALID_OUTPUT)


async def test_specialist_cannot_cite_a_source_it_was_not_given(make: MakeHarness) -> None:
    harness = make()
    other_report = harness.script[StageId.REPOSITORY][0]  # Cites S2 and S3.
    run = await make({StageId.REQUIREMENTS: [other_report]}).run()
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.INVALID_OUTPUT)


async def test_unexpected_exception_is_retried_with_a_sanitised_code(
    make: MakeHarness, caplog: pytest.LogCaptureFixture
) -> None:
    harness = make({StageId.PLAN: [RuntimeError("secret prompt text")]})
    run = await harness.run()
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.INTERNAL)
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text
    assert "secret" not in run.model_dump_json()


async def test_model_budget_stops_the_run(make: MakeHarness) -> None:
    harness = make(limits=Limits(max_model_calls=3))
    run = await harness.run()
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.BUDGET_EXHAUSTED)
    assert len(harness.model.requests) == 3


async def test_revision_can_rescue_a_brief(make: MakeHarness) -> None:
    rejected = Verdict(approved=False, issues=("Say how large exports behave.",))
    harness = make({StageId.REVIEW: [rejected]})
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert run.published == run.stages[StageId.REVISE].output
    revise = next(r for r in harness.model.requests if r.stage is StageId.REVISE)
    assert "Say how large exports behave." in revise.prompt


async def test_brief_that_fails_twice_is_a_labelled_draft(make: MakeHarness) -> None:
    rejected = Verdict(approved=False, issues=("Unsupported.",))
    harness = make({StageId.REVIEW: [rejected], StageId.FINAL_REVIEW: [rejected]})
    run = await harness.run()
    assert run.status is RunStatus.NEEDS_REVIEW
    assert "**Draft.**" in await harness.engine.get_markdown(owner=OWNER, run_id=run.id)


async def test_cancel_during_a_model_call_discards_the_result(make: MakeHarness) -> None:
    harness = make()
    run = await harness.submit()
    generate = harness.model.generate

    async def cancel_then_answer(request: ModelRequest) -> ModelResponse:
        await harness.engine.cancel(owner=OWNER, run_id=run.id)
        return await generate(request)

    harness.model.generate = cancel_then_answer  # type: ignore[method-assign]
    run = await harness.runner.finish(run.id)
    assert run.status is RunStatus.CANCELED
    assert run.published is None
    assert run.stages[StageId.PLAN].status is StageStatus.SKIPPED
    assert len(harness.model.requests) == 1


async def test_cancel_after_the_end_keeps_the_outcome(make: MakeHarness) -> None:
    harness = make()
    run = await harness.run()
    assert await harness.engine.cancel(owner=OWNER, run_id=run.id) == run


async def test_dispatch_outage_is_repaired_from_the_outbox(make: MakeHarness) -> None:
    class DownAtFirst(MemoryQueue):
        failures = 2

        async def enqueue(self, task: Task, *, not_before: datetime) -> None:
            if self.failures:
                self.failures -= 1
                raise ConnectionError
            await super().enqueue(task, not_before=not_before)

    harness = make()
    harness.engine.queue = harness.runner._queue = DownAtFirst()
    run = await harness.submit()
    assert len(run.outbox) == 1
    run = await harness.runner.finish(run.id)
    assert run.status is RunStatus.SUCCEEDED


async def test_task_lost_by_the_queue_is_sent_again(make: MakeHarness) -> None:
    harness = make()
    run = await harness.submit()
    assert len(harness.queue.take_due(harness.clock.now())) == 1  # Taken, never delivered.
    run = await harness.runner.finish(run.id)
    assert run.status is RunStatus.SUCCEEDED


async def test_delivery_after_the_deadline_times_the_run_out(make: MakeHarness) -> None:
    harness = make()
    run = await harness.submit()
    harness.clock.advance(301)
    [task] = harness.queue.take_due(harness.clock.now())
    assert await harness.engine.handle(task) == "deadline_passed"
    assert (await harness.store.get(run.id)).status is RunStatus.TIMED_OUT
    assert harness.model.requests == []


async def test_same_request_returns_the_same_run(make: MakeHarness) -> None:
    harness = make()
    first = await harness.submit("key")
    assert (await harness.submit("key")).id == first.id
    with pytest.raises(IdempotencyConflict):
        await harness.engine.submit(
            owner=OWNER, snapshot_id="invoice-export", idempotency_key="key", issue="Different"
        )
    assert (await harness.submit("key", owner="bob")).id != first.id


async def test_active_runs_are_limited_per_owner(make: MakeHarness) -> None:
    harness = make()
    first = await harness.submit("1")
    await harness.submit("2")
    with pytest.raises(TooManyActiveRuns):
        await harness.submit("3")
    await harness.submit("1")  # A repeat is not a new run.
    await harness.submit("3", owner="bob")
    await harness.engine.cancel(owner=OWNER, run_id=first.id)
    await harness.submit("3")


async def test_other_owners_cannot_see_or_cancel_a_run(make: MakeHarness) -> None:
    harness = make()
    run = await harness.submit()
    for attempt in (
        harness.engine.get_run(owner="mallory", run_id=run.id),
        harness.engine.cancel(owner="mallory", run_id=run.id),
        harness.engine.get_markdown(owner="mallory", run_id=run.id),
        harness.engine.get_run(owner=OWNER, run_id="missing"),
    ):
        with pytest.raises(NotFound):
            await attempt
    assert not (await harness.store.get(run.id)).status.terminal


async def test_unfinished_run_has_no_brief(make: MakeHarness) -> None:
    harness = make()
    run = await harness.submit()
    with pytest.raises(NotFound):
        await harness.engine.get_markdown(owner=OWNER, run_id=run.id)


@pytest.mark.parametrize("issue", ["", "  \n", "x" * 20_001])
async def test_issue_size_is_checked(make: MakeHarness, issue: str) -> None:
    with pytest.raises(ValueError, match="characters"):
        await make().engine.submit(
            owner=OWNER, snapshot_id="invoice-export", idempotency_key="k", issue=issue
        )


async def test_solo_agent_reads_every_source_and_faces_the_same_review(make: MakeHarness) -> None:
    team, solo = make(), make(workflow=WorkflowId.SOLO)
    await team.run()
    run = await solo.run()
    assert run.status is RunStatus.SUCCEEDED
    assert [r.stage for r in solo.model.requests] == [StageId.DRAFT, StageId.REVIEW]
    assert all(f'id="S{n}"' in solo.model.requests[0].prompt for n in range(1, 6))
    assert solo.model.requests[-1] == team.model.requests[-1]


@pytest.mark.parametrize("point", list(FaultPoint))
async def test_solo_workflow_recovers_and_can_revise(make: MakeHarness, point: FaultPoint) -> None:
    rejected = Verdict(approved=False, issues=("Too vague.",))
    harness = make(
        {StageId.REVIEW: [rejected]},
        workflow=WorkflowId.SOLO,
        faults=KillOnce(StageId.REVISE, point),
    )
    run = await harness.run()
    assert harness.runner.killed == 1
    assert run.status is RunStatus.SUCCEEDED
    assert run.published == run.stages[StageId.REVISE].output


async def test_changing_the_workflow_is_a_different_request(make: MakeHarness) -> None:
    harness = make()
    await harness.submit("key")
    harness.workflow = WorkflowId.SOLO
    with pytest.raises(IdempotencyConflict):
        await harness.submit("key")


async def test_a_wait_the_provider_asked_for_is_respected(make: MakeHarness) -> None:
    harness = make()
    good = harness.script[StageId.PLAN][0]
    harness = make({StageId.PLAN: [ModelError("429", retryable=True, retry_after=25), good]})
    run = await harness.run()
    first, second = run.stages[StageId.PLAN].attempts
    assert first.ended_at is not None
    assert (second.started_at - first.ended_at).total_seconds() >= 25


async def test_a_lost_worker_is_noticed_without_waiting_for_the_sweep(make: MakeHarness) -> None:
    harness = make(faults=KillOnce(StageId.REQUIREMENTS))
    harness.runner = LocalRunner(harness.engine, harness.queue, sweep=False)
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    lost, retry = run.stages[StageId.REQUIREMENTS].attempts
    assert (retry.started_at - lost.started_at).total_seconds() <= 17  # Lease, grace, tick.


def real_time(harness: Harness) -> Harness:
    harness.engine.clock = SystemClock()
    harness.runner = LocalRunner(harness.engine, harness.queue, tick=0.02)
    return harness


async def test_a_slow_worker_keeps_its_lease(make: MakeHarness) -> None:
    harness = real_time(make(limits=Limits(lease_seconds=0.3)))
    harness.model._latency = 0.8  # Far longer than the lease, but the worker is alive.
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert all(len(s.attempts) <= 1 for s in run.stages.values())


async def test_renewal_survives_a_store_outage(make: MakeHarness) -> None:
    harness = real_time(make(limits=Limits(lease_seconds=0.6), workflow=WorkflowId.SOLO))
    harness.model._latency = 0.9
    run = await harness.submit()
    mutate, outages = harness.store.mutate, 0

    async def flaky(run_id: str, change: Callable[[Run], Run]) -> Run:
        nonlocal outages
        if harness.model.requests and not outages:
            outages += 1
            raise ConnectionError
        return await mutate(run_id, change)

    harness.store.mutate = flaky  # type: ignore[method-assign]
    harness.runner = LocalRunner(harness.engine, harness.queue, tick=0.02, sweep=False)
    run = await harness.runner.finish(run.id)
    assert outages == 1
    assert run.status is RunStatus.SUCCEEDED
    assert len(run.stages[StageId.DRAFT].attempts) == 1


async def test_cancelling_stops_a_model_call_that_is_under_way(make: MakeHarness) -> None:
    harness = real_time(make(limits=Limits(lease_seconds=0.3)))
    run = await harness.submit()
    stopped = asyncio.Event()

    async def endless(request: ModelRequest) -> ModelResponse:
        await harness.engine.cancel(owner=OWNER, run_id=run.id)
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()
        raise AssertionError

    harness.model.generate = endless  # type: ignore[method-assign]
    [task] = harness.queue.take_due(harness.engine.clock.now())
    assert await asyncio.wait_for(harness.engine.handle(task), timeout=3) == "run_finished"
    assert stopped.is_set()


async def test_repeating_a_submit_finishes_one_that_never_dispatched(make: MakeHarness) -> None:
    harness = make()
    enqueue = harness.queue.enqueue

    async def down(task: Task, *, not_before: datetime) -> None:
        raise ConnectionError

    harness.queue.enqueue = down  # type: ignore[method-assign]
    await harness.submit("key")
    harness.queue.enqueue = enqueue  # type: ignore[method-assign]
    await harness.submit("key")
    assert len(harness.queue.take_due(harness.clock.now())) == 1


async def test_the_sweep_recovers_a_lost_worker_when_no_check_could_be_queued(
    make: MakeHarness,
) -> None:
    harness = make(faults=KillOnce(StageId.PLAN))
    enqueue = harness.queue.enqueue

    async def refuse_checks(task: Task, *, not_before: datetime) -> None:
        if isinstance(task, RecoverTask):
            raise ConnectionError
        await enqueue(task, not_before=not_before)

    harness.queue.enqueue = refuse_checks  # type: ignore[method-assign]
    run = await harness.run()
    assert run.status is RunStatus.SUCCEEDED
    assert len(run.stages[StageId.PLAN].attempts) == 2
