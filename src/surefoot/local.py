"""Runs the whole harness in one process: queue delivery, workers and recovery."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .adapters.memory import MemoryQueue
from .engine import Engine
from .ports import FaultPoint, StageTask, WorkerKilled
from .state import Run, StageId


@dataclass
class KillOnce:
    """Lose the worker the first time a stage reaches a given point."""

    stage: StageId
    point: FaultPoint = FaultPoint.AFTER_MODEL
    fired: bool = False

    def check(self, point: FaultPoint, stage: StageId, attempt: int) -> None:
        if not self.fired and (point, stage) == (self.point, self.stage):
            self.fired = True
            raise WorkerKilled


class LocalRunner:
    def __init__(self, engine: Engine, queue: MemoryQueue, *, tick: float = 1) -> None:
        self._engine = engine
        self._queue = queue
        self._tick = tick
        self.killed = 0
        self.results: list[tuple[StageTask, str]] = []

    async def finish(self, run_id: str) -> Run:
        """Deliver tasks and sweep for damage until the run ends.

        This always terminates: every run has a deadline, and recovery enforces it.
        """
        working: set[asyncio.Task[None]] = set()
        while True:
            due = self._queue.take_due(self._engine.clock.now())
            working |= {asyncio.create_task(self._deliver(task)) for task in due}
            if working:
                _, working = await asyncio.wait(working, timeout=0.01)
            if working or due:
                continue
            run = await self._engine.store.get(run_id)
            if run.status.terminal:
                return run
            await self._engine.clock.sleep(self._tick)
            await self._engine.recover_all()

    async def _deliver(self, task: StageTask) -> None:
        try:
            self.results.append((task, await self._engine.handle(task)))
        except WorkerKilled:
            self.killed += 1
