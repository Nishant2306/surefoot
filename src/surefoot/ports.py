"""Interfaces between the harness and the outside world.

The engine only sees these. Tests and local runs use the in-memory versions; the
cloud deployment will supply Firestore, Cloud Tasks and Cloud Storage versions.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel

from .state import ArtifactRef, Frozen, Run, StageId, Usage


class NotFound(Exception):
    """The thing does not exist, or the caller may not know that it does."""


class IdempotencyConflict(Exception):
    """An idempotency key was reused with a different request."""


class TooManyActiveRuns(Exception):
    pass


class ModelError(Exception):
    """The provider failed. The message is logged, so it must not contain prompt text."""

    def __init__(self, message: str = "", *, retryable: bool, retry_after: float = 0) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class WorkerKilled(BaseException):
    """Simulated process death. A BaseException, so no handler tidies up after it."""


class Clock(Protocol):
    def now(self) -> datetime: ...
    async def sleep(self, seconds: float) -> None: ...


class StateStore(Protocol):
    async def create(
        self, run: Run, *, idempotency_key: str, request_hash: str, max_active: int
    ) -> tuple[Run, bool]:
        """Create a run, or return the one this key already made. True means created."""
        ...

    async def get(self, run_id: str) -> Run: ...

    async def mutate(self, run_id: str, change: Callable[[Run], Run]) -> Run:
        """Apply `change` atomically. It may be called again if another writer wins."""
        ...

    async def list_active(self) -> list[str]: ...


class StageTask(Frozen):
    run_id: str
    stage: StageId
    generation: int

    @property
    def name(self) -> str:
        """Stable, so sending the same intent twice reaches the queue once."""
        return f"{self.run_id}-{self.stage.value}-{self.generation}"


class RecoverTask(Frozen):
    """A check on a run just after a lease is due to end, so a lost worker is noticed soon."""

    run_id: str
    due: datetime

    @property
    def name(self) -> str:
        return f"{self.run_id}-recover-{int(self.due.timestamp() * 1000)}"


Task = StageTask | RecoverTask


class TaskQueue(Protocol):
    async def enqueue(self, task: Task, *, not_before: datetime) -> None:
        """Accept a task. A repeated task name is success, not an error."""
        ...


class ArtifactStore(Protocol):
    async def put(self, key: str, data: bytes) -> ArtifactRef:
        """Write a new object. Existing objects are never overwritten."""
        ...

    async def get(self, ref: ArtifactRef) -> bytes: ...


class ModelRequest(Frozen):
    stage: StageId
    system: str
    prompt: str
    output_schema: type[BaseModel]


class ModelResponse(Frozen):
    text: str
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def usage(self) -> Usage:
        return Usage(
            input_tokens=self.input_tokens, output_tokens=self.output_tokens, reported_calls=1
        )


class ModelClient(Protocol):
    @property
    def name(self) -> str: ...

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Return JSON text. Raise `ModelError` if the provider fails."""
        ...


class FaultPoint(StrEnum):
    """Moments when losing a worker is most awkward."""

    AFTER_CLAIM = "after_claim"
    AFTER_MODEL = "after_model"
    AFTER_ARTIFACT = "after_artifact"
    AFTER_COMMIT = "after_commit"


class FaultInjector(Protocol):
    def check(self, point: FaultPoint, stage: StageId, attempt: int) -> None:
        """Raise `WorkerKilled` to simulate losing the worker at this point."""
        ...
