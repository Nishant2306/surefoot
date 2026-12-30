"""Data that describes a run. Everything here is immutable and JSON-serialisable.

One run is one document, so every transition is a single atomic write.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    CANCELED = "canceled"
    TIMED_OUT = "timed_out"

    @property
    def terminal(self) -> bool:
        return self not in (RunStatus.QUEUED, RunStatus.RUNNING)


class WorkflowId(StrEnum):
    """Two ways to do the same job, run by the same engine so they can be compared."""

    TEAM = "team"  # A planner and two parallel specialists feed the writer.
    SOLO = "solo"  # One agent reads everything and writes. The review is identical.


class StageId(StrEnum):
    PLAN = "plan"
    REQUIREMENTS = "requirements"
    REPOSITORY = "repository"
    DRAFT = "draft"
    REVIEW = "review"
    REVISE = "revise"
    FINAL_REVIEW = "final_review"


class StageStatus(StrEnum):
    BLOCKED = "blocked"
    READY = "ready"
    LEASED = "leased"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class AttemptOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    ERROR = "error"
    LEASE_EXPIRED = "lease_expired"
    ABANDONED = "abandoned"


class ErrorCode(StrEnum):
    """Sanitised codes. These are safe to return from the API and to log."""

    MODEL_TRANSIENT = "model_transient"
    MODEL_PERMANENT = "model_permanent"
    INVALID_OUTPUT = "invalid_output"
    BUDGET_EXHAUSTED = "budget_exhausted"
    WORKER_LOST = "worker_lost"
    INTERNAL = "internal"


class Limits(Frozen):
    """Pinned to each run, so changing defaults never alters a run in flight."""

    max_stage_attempts: int = Field(default=3, ge=1)
    max_model_calls: int = Field(default=12, ge=1)
    lease_seconds: float = Field(default=15, gt=0)  # Renewed while the worker is alive.
    run_deadline_seconds: float = Field(default=300, gt=0)
    redispatch_after_seconds: float = Field(default=30, gt=0)
    backoff_base_seconds: float = Field(default=1, ge=0)
    backoff_max_seconds: float = Field(default=20, ge=0)


class Usage(Frozen):
    """Token usage reported by the provider.

    `reported_calls` can be lower than the run's `model_calls`: a worker that dies
    after a call never reports it. The difference is a known gap, not zero cost.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    reported_calls: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            reported_calls=self.reported_calls + other.reported_calls,
        )


class ArtifactRef(Frozen):
    key: str
    sha256: str


class Lease(Frozen):
    token: str
    expires_at: datetime


class Attempt(Frozen):
    token: str
    generation: int
    started_at: datetime
    ended_at: datetime | None = None
    outcome: AttemptOutcome | None = None
    error: ErrorCode | None = None


class Stage(Frozen):
    id: StageId
    status: StageStatus = StageStatus.BLOCKED
    generation: int = 0
    dispatched_at: datetime | None = None
    lease: Lease | None = None
    attempts: tuple[Attempt, ...] = ()
    output: ArtifactRef | None = None


class DispatchIntent(Frozen):
    """Outbox row: a task that must reach the queue. Committed with the transition."""

    stage: StageId
    generation: int
    not_before: datetime


class Kill(Frozen):
    """An order to lose the worker on one attempt of one stage, for the public demo.

    `landed_at` is only for display. Recovery never reads it: a dead worker is noticed the
    same way as in a real crash, when its lease runs out.
    """

    stage: StageId
    attempt: int
    landed_at: datetime | None = None


class Run(Frozen):
    id: str
    owner: str
    snapshot_id: str
    issue: str
    model: str
    workflow: WorkflowId
    workflow_version: str
    limits: Limits
    created_at: datetime
    deadline: datetime
    finished_at: datetime | None = None
    status: RunStatus = RunStatus.QUEUED
    error: ErrorCode | None = None
    stages: dict[StageId, Stage]
    outbox: tuple[DispatchIntent, ...] = ()
    model_calls: int = 0
    usage: Usage = Usage()
    published: ArtifactRef | None = None
    kill: Kill | None = None
