"""The run state machine. Pure functions: `Run` in, new `Run` out, no I/O.

A store applies one of these inside a transaction. A transition that is not allowed
raises `TransitionRejected` and nothing is written, which is what makes duplicate
deliveries, dead workers and late results safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum

from .state import (
    ArtifactRef,
    Attempt,
    AttemptOutcome,
    DispatchIntent,
    ErrorCode,
    Kill,
    Lease,
    Limits,
    Run,
    RunStatus,
    Stage,
    StageId,
    StageStatus,
    Usage,
    WorkflowId,
)

WORKFLOW_VERSION = "brief-2"

Graph = dict[StageId, tuple[StageId, ...]]

_REVIEW_LOOP: Graph = {
    StageId.REVIEW: (StageId.DRAFT,),
    StageId.REVISE: (StageId.REVIEW,),
    StageId.FINAL_REVIEW: (StageId.REVISE,),
}

# Each stage and the stages it waits for.
WORKFLOWS: dict[WorkflowId, Graph] = {
    WorkflowId.TEAM: {
        StageId.PLAN: (),
        StageId.REQUIREMENTS: (StageId.PLAN,),
        StageId.REPOSITORY: (StageId.PLAN,),
        StageId.DRAFT: (StageId.REQUIREMENTS, StageId.REPOSITORY),
        **_REVIEW_LOOP,
    },
    WorkflowId.SOLO: {StageId.DRAFT: (), **_REVIEW_LOOP},
}

# The review stages decide the run's outcome. Each one judges the stage named here.
REVIEWS: dict[StageId, StageId] = {
    StageId.REVIEW: StageId.DRAFT,
    StageId.FINAL_REVIEW: StageId.REVISE,
}


class Rejection(StrEnum):
    RUN_FINISHED = "run_finished"
    DEADLINE_PASSED = "deadline_passed"
    STALE_GENERATION = "stale_generation"
    NOT_READY = "not_ready"
    STALE_ATTEMPT = "stale_attempt"
    BUDGET_EXHAUSTED = "budget_exhausted"
    STAGE_FINISHED = "stage_finished"
    ALREADY_KILLED = "already_killed"


class TransitionRejected(Exception):
    def __init__(self, reason: Rejection) -> None:
        super().__init__(reason.value)
        self.reason = reason


def new_run(
    *,
    run_id: str,
    owner: str,
    snapshot_id: str,
    issue: str,
    model: str,
    limits: Limits,
    now: datetime,
    workflow: WorkflowId = WorkflowId.TEAM,
) -> Run:
    graph = WORKFLOWS[workflow]
    run = Run(
        id=run_id,
        owner=owner,
        snapshot_id=snapshot_id,
        issue=issue,
        model=model,
        workflow=workflow,
        workflow_version=WORKFLOW_VERSION,
        limits=limits,
        created_at=now,
        deadline=now + timedelta(seconds=limits.run_deadline_seconds),
        stages={stage: Stage(id=stage) for stage in graph},
    )
    for stage, needs in graph.items():
        if not needs:
            run = _enqueue(run, stage, now)
    return run


def claim(run: Run, stage_id: StageId, *, generation: int, token: str, now: datetime) -> Run:
    """Give one worker an expiring lease on a ready stage."""
    _require_live(run, now)
    stage = run.stages[stage_id]
    if stage.generation != generation:
        raise TransitionRejected(Rejection.STALE_GENERATION)
    if stage.status is not StageStatus.READY:
        raise TransitionRejected(Rejection.NOT_READY)
    leased = stage.model_copy(
        update={
            "status": StageStatus.LEASED,
            "lease": Lease(
                token=token, expires_at=now + timedelta(seconds=run.limits.lease_seconds)
            ),
            "attempts": (
                *stage.attempts,
                Attempt(token=token, generation=generation, started_at=now),
            ),
        }
    )
    run = _with_stage(run, leased)
    # The delivery proves the task was dispatched, even if nobody recorded it.
    return _drop_intent(run, stage_id, generation).model_copy(update={"status": RunStatus.RUNNING})


def renew(run: Run, stage_id: StageId, *, token: str, now: datetime) -> Run:
    """Extend a lease. A worker does this for as long as it is alive and still wanted."""
    stage = _require_attempt(run, stage_id, token, now)
    lease = Lease(token=token, expires_at=now + timedelta(seconds=run.limits.lease_seconds))
    return _with_stage(run, stage.model_copy(update={"lease": lease}))


def reserve_model_call(run: Run, stage_id: StageId, *, token: str, now: datetime) -> Run:
    """Count a model call before making it, so a crash can never hide one."""
    _require_attempt(run, stage_id, token, now)
    if run.model_calls >= run.limits.max_model_calls:
        raise TransitionRejected(Rejection.BUDGET_EXHAUSTED)
    return run.model_copy(update={"model_calls": run.model_calls + 1})


def complete(
    run: Run,
    stage_id: StageId,
    *,
    token: str,
    output: ArtifactRef,
    now: datetime,
    approved: bool | None = None,
    usage: Usage | None = None,
) -> Run:
    """Commit a stage's result and unblock whatever depends on it."""
    stage = _require_attempt(run, stage_id, token, now)
    if (stage_id in REVIEWS) != (approved is not None):
        raise ValueError(f"{stage_id}: a verdict is required for review stages only")

    stage = _end_attempt(stage, AttemptOutcome.SUCCEEDED, now)
    stage = stage.model_copy(update={"status": StageStatus.SUCCEEDED, "output": output})
    run = _add_usage(_with_stage(run, stage), usage)

    if stage_id in REVIEWS:
        reviewed = run.stages[REVIEWS[stage_id]].output
        if approved:
            return _finish(run, RunStatus.SUCCEEDED, now, published=reviewed)
        if stage_id is StageId.FINAL_REVIEW:
            return _finish(run, RunStatus.NEEDS_REVIEW, now, published=reviewed)

    for candidate, needs in WORKFLOWS[run.workflow].items():
        if run.stages[candidate].status is StageStatus.BLOCKED and all(
            run.stages[need].status is StageStatus.SUCCEEDED for need in needs
        ):
            run = _enqueue(run, candidate, now)
    return run


def fail_attempt(
    run: Run,
    stage_id: StageId,
    *,
    token: str,
    error: ErrorCode,
    retryable: bool,
    now: datetime,
    jitter: float = 1.0,
    retry_after: float = 0,
    usage: Usage | None = None,
) -> Run:
    """Record a failed attempt, then retry with backoff or fail the run.

    `jitter` in [0, 1] scales the delay between half and all of the backoff.
    `retry_after` is a wait the provider asked for. It can only lengthen the delay.
    """
    stage = _require_attempt(run, stage_id, token, now)
    stage = _end_attempt(stage, AttemptOutcome.ERROR, now, error)
    run = _add_usage(_with_stage(run, stage), usage)
    limits = run.limits
    backoff = min(
        limits.backoff_base_seconds * 2 ** (len(stage.attempts) - 1), limits.backoff_max_seconds
    )
    delay = max(backoff * (0.5 + 0.5 * jitter), retry_after)
    return _retry_or_fail(run, stage_id, error, now, retryable=retryable, delay=delay)


def cancel(run: Run, *, now: datetime) -> Run:
    if run.status.terminal:
        raise TransitionRejected(Rejection.RUN_FINISHED)
    return _finish(run, RunStatus.CANCELED, now)


def request_kill(run: Run, stage_id: StageId, *, now: datetime) -> Run:
    """Order the loss of the worker on a stage's current attempt, or its next one."""
    _require_live(run, now)
    if run.kill is not None:
        raise TransitionRejected(Rejection.ALREADY_KILLED)
    stage = run.stages.get(stage_id)
    if stage is None or stage.status not in (
        StageStatus.BLOCKED,
        StageStatus.READY,
        StageStatus.LEASED,
    ):
        raise TransitionRejected(Rejection.STAGE_FINISHED)
    attempt = len(stage.attempts) + (stage.status is not StageStatus.LEASED)
    return run.model_copy(update={"kill": Kill(stage=stage_id, attempt=attempt)})


def kill_is_due(run: Run, stage_id: StageId, attempt: int) -> bool:
    return run.kill is not None and (run.kill.stage, run.kill.attempt) == (stage_id, attempt)


def land_kill(run: Run, *, now: datetime) -> Run:
    assert run.kill is not None
    return run.model_copy(update={"kill": run.kill.model_copy(update={"landed_at": now})})


def mark_dispatched(run: Run, intent: DispatchIntent, *, now: datetime) -> Run:
    """Clear an outbox row once the queue has accepted the task."""
    if intent not in run.outbox:
        return run
    run = _drop_intent(run, intent.stage, intent.generation)
    stage = run.stages[intent.stage]
    return _with_stage(run, stage.model_copy(update={"dispatched_at": max(now, intent.not_before)}))


def recover(run: Run, *, now: datetime) -> Run:
    """Repair a run after lost workers or lost tasks. Safe to call at any time."""
    if run.status.terminal:
        return run
    if now >= run.deadline:
        return _finish(run, RunStatus.TIMED_OUT, now)

    for stage_id in run.stages:
        stage = run.stages[stage_id]
        if stage.lease is not None and now >= stage.lease.expires_at:
            stage = _end_attempt(stage, AttemptOutcome.LEASE_EXPIRED, now, ErrorCode.WORKER_LOST)
            run = _retry_or_fail(
                _with_stage(run, stage), stage_id, ErrorCode.WORKER_LOST, now, retryable=True
            )
            if run.status.terminal:
                return run
        elif (
            stage.status is StageStatus.READY
            and stage.dispatched_at is not None
            and now >= stage.dispatched_at + timedelta(seconds=run.limits.redispatch_after_seconds)
        ):
            run = _enqueue(run, stage_id, now)
    return run


# --- internals ---------------------------------------------------------------


def _require_live(run: Run, now: datetime) -> None:
    if run.status.terminal:
        raise TransitionRejected(Rejection.RUN_FINISHED)
    if now >= run.deadline:
        raise TransitionRejected(Rejection.DEADLINE_PASSED)


def _require_attempt(run: Run, stage_id: StageId, token: str, now: datetime) -> Stage:
    _require_live(run, now)
    stage = run.stages[stage_id]
    if stage.lease is None or stage.lease.token != token or now >= stage.lease.expires_at:
        raise TransitionRejected(Rejection.STALE_ATTEMPT)
    return stage


def _with_stage(run: Run, stage: Stage) -> Run:
    return run.model_copy(update={"stages": {**run.stages, stage.id: stage}})


def _add_usage(run: Run, usage: Usage | None) -> Run:
    return run if usage is None else run.model_copy(update={"usage": run.usage + usage})


def _drop_intent(run: Run, stage_id: StageId, generation: int) -> Run:
    kept = tuple(i for i in run.outbox if (i.stage, i.generation) != (stage_id, generation))
    return run.model_copy(update={"outbox": kept})


def _enqueue(run: Run, stage_id: StageId, now: datetime, delay: float = 0) -> Run:
    """Make a stage ready under a new generation, and record the intent to dispatch it."""
    stage = run.stages[stage_id]
    run = _drop_intent(run, stage_id, stage.generation)
    ready = stage.model_copy(
        update={
            "status": StageStatus.READY,
            "generation": stage.generation + 1,
            "dispatched_at": None,
            "lease": None,
        }
    )
    intent = DispatchIntent(
        stage=stage_id, generation=ready.generation, not_before=now + timedelta(seconds=delay)
    )
    return _with_stage(run, ready).model_copy(update={"outbox": (*run.outbox, intent)})


def _end_attempt(
    stage: Stage, outcome: AttemptOutcome, now: datetime, error: ErrorCode | None = None
) -> Stage:
    last = stage.attempts[-1].model_copy(
        update={"ended_at": now, "outcome": outcome, "error": error}
    )
    return stage.model_copy(update={"lease": None, "attempts": (*stage.attempts[:-1], last)})


def _retry_or_fail(
    run: Run,
    stage_id: StageId,
    error: ErrorCode,
    now: datetime,
    *,
    retryable: bool,
    delay: float = 0,
) -> Run:
    stage = run.stages[stage_id]
    if retryable and len(stage.attempts) < run.limits.max_stage_attempts:
        return _enqueue(run, stage_id, now, delay)
    run = _with_stage(run, stage.model_copy(update={"status": StageStatus.FAILED}))
    return _finish(run, RunStatus.FAILED, now, error=error)


def _finish(
    run: Run,
    status: RunStatus,
    now: datetime,
    *,
    published: ArtifactRef | None = None,
    error: ErrorCode | None = None,
) -> Run:
    """Move to a terminal status exactly once, closing every open attempt."""
    stages = {}
    for stage_id, stage in run.stages.items():
        if stage.lease is not None:
            stage = _end_attempt(stage, AttemptOutcome.ABANDONED, now)
        if stage.status not in (StageStatus.SUCCEEDED, StageStatus.FAILED):
            stage = stage.model_copy(update={"status": StageStatus.SKIPPED})
        stages[stage_id] = stage
    return run.model_copy(
        update={
            "status": status,
            "finished_at": now,
            "stages": stages,
            "outbox": (),
            "published": published,
            "error": error,
        }
    )
