"""What is kept from each run and each grading, one JSON file apiece."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from surefoot.state import ErrorCode, Frozen, Limits, RunStatus, StageId, Usage, WorkflowId
from surefoot.workflow.schemas import Brief

T = TypeVar("T", bound=Frozen)

RESULTS = Path(__file__).parent / "results"


class Job(Frozen):
    """One run to make: a request, a workflow and perhaps a worker to lose."""

    case: str
    workflow: WorkflowId
    kill: StageId | None = None

    @property
    def name(self) -> str:
        return f"{self.case}.{self.workflow}" + (f".kill-{self.kill}" if self.kill else "")


class Record(Frozen):
    job: Job
    snapshot: str  # Fingerprint of what the agents read.
    model: str
    workflow_version: str
    limits: Limits
    started_at: datetime
    status: RunStatus
    error: ErrorCode | None
    seconds: float
    killed: bool
    model_calls: int
    usage: Usage
    failed_attempts: tuple[str, ...]  # Such as "draft: model_transient".
    approved_first: bool  # The reviewer accepted the first draft.
    brief: Brief | None


class Made(StrEnum):
    FULLY = "fully"
    PARTLY = "partly"
    NO = "no"

    @property
    def credit(self) -> float:
        return {Made.FULLY: 1.0, Made.PARTLY: 0.5, Made.NO: 0.0}[self]


class PointGrade(Frozen):
    made: Made
    quotes: tuple[str, ...] = ()


class FactGrade(Frozen):
    text: str
    supported: bool


class Grade(Frozen):
    """Marks for one brief. `points` follows the order of the request's points."""

    job: Job
    judge: str
    rules_sha: str  # Fingerprint of the points and of the judge's instructions.
    points: tuple[PointGrade, ...]
    facts: tuple[FactGrade, ...]


def save(folder: Path, name: str, record: Frozen) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    partial = path.with_suffix(".partial")
    partial.write_text(record.model_dump_json(indent=2) + "\n", "utf-8", newline="\n")
    partial.replace(path)  # A stopped run never leaves half a file.


def load_all(folder: Path, kind: type[T]) -> dict[str, T]:
    return {
        path.stem: kind.model_validate_json(path.read_text("utf-8"))
        for path in sorted(folder.glob("*.json"))
    }
