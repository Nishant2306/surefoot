"""In-memory adapters, for tests and local runs.

They copy the awkward parts of the cloud services: transactions that lose a race and
retry, tasks delivered more than once, and objects that can only be written once.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from ..demo import Day
from ..ports import IdempotencyConflict, NotFound, Task, TooManyActiveRuns
from ..state import ArtifactRef, Run


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class ManualClock:
    """Time that moves only when told to, so tests never wait."""

    def __init__(self) -> None:
        self._now = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)
        await asyncio.sleep(0)


class MemoryStore:
    """Optimistic concurrency over serialised documents, like Firestore."""

    def __init__(self) -> None:
        self._runs: dict[str, tuple[int, str]] = {}
        self._keys: dict[tuple[str, str], tuple[str, str]] = {}
        self.conflicts = 0

    async def create(
        self, run: Run, *, idempotency_key: str, request_hash: str, max_active: int
    ) -> tuple[Run, bool]:
        # No await between the checks and the write, so this is one atomic step.
        existing = self._keys.get((run.owner, idempotency_key))
        if existing is not None:
            run_id, seen_hash = existing
            if seen_hash != request_hash:
                raise IdempotencyConflict(idempotency_key)
            return self._read(run_id)[1], False
        active = sum(1 for r in self._all() if r.owner == run.owner and not r.status.terminal)
        if active >= max_active:
            raise TooManyActiveRuns(run.owner)
        self._keys[(run.owner, idempotency_key)] = (run.id, request_hash)
        self._runs[run.id] = (0, run.model_dump_json())
        return run, True

    async def get(self, run_id: str) -> Run:
        return self._read(run_id)[1]

    async def mutate(self, run_id: str, change: Callable[[Run], Run]) -> Run:
        while True:
            version, before = self._read(run_id)
            after = change(before)
            if after == before:
                return before
            await asyncio.sleep(0)  # Let another writer in, as a network round trip would.
            if self._runs[run_id][0] == version:
                self._runs[run_id] = (version + 1, after.model_dump_json())
                return after
            self.conflicts += 1

    async def list_active(self) -> list[str]:
        return [r.id for r in self._all() if not r.status.terminal]

    def _all(self) -> list[Run]:
        return [self._read(run_id)[1] for run_id in self._runs]

    def _read(self, run_id: str) -> tuple[int, Run]:
        if run_id not in self._runs:
            raise NotFound(run_id)
        version, document = self._runs[run_id]
        return version, Run.model_validate_json(document)


class MemoryDemo:
    def __init__(self) -> None:
        self._days: dict[date, Day] = {}
        self._open = True

    async def change_day(self, day: date, change: Callable[[Day], Day]) -> Day:
        # No await in here, so this is one atomic step.
        self._days[day] = change(self._days.get(day) or Day())
        return self._days[day]

    async def is_open(self) -> bool:
        return self._open

    async def set_open(self, value: bool) -> None:
        self._open = value


class MemoryQueue:
    """Named, delayed tasks. `duplicate` delivers every task twice."""

    def __init__(self, *, duplicate: bool = False) -> None:
        self._waiting: list[tuple[datetime, Task]] = []
        self._names: set[str] = set()
        self._copies = 2 if duplicate else 1

    async def enqueue(self, task: Task, *, not_before: datetime) -> None:
        if task.name in self._names:
            return
        self._names.add(task.name)
        self._waiting.extend([(not_before, task)] * self._copies)

    def take_due(self, now: datetime) -> list[Task]:
        due = [task for at, task in self._waiting if at <= now]
        self._waiting = [(at, task) for at, task in self._waiting if at > now]
        return due


class MemoryArtifacts:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes) -> ArtifactRef:
        if key in self.objects:
            raise FileExistsError(key)
        self.objects[key] = data
        return ArtifactRef(key=key, sha256=hashlib.sha256(data).hexdigest())

    async def get(self, ref: ArtifactRef) -> bytes:
        if ref.key not in self.objects:
            raise NotFound(ref.key)
        return self.objects[ref.key]
