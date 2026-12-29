from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import pytest

from surefoot.adapters.fake_model import FakeModel, Reply, invoice_export_script
from surefoot.adapters.memory import ManualClock, MemoryArtifacts, MemoryQueue, MemoryStore
from surefoot.engine import Engine, NoFaults
from surefoot.local import LocalRunner
from surefoot.ports import FaultInjector
from surefoot.snapshot import Snapshot, load_snapshot
from surefoot.state import Limits, Run, StageId, WorkflowId

OWNER = "alice"
FIXTURE = "invoice-export"


@dataclass
class Harness:
    """The full system in memory, on a clock that never waits."""

    script: Mapping[StageId, Sequence[Reply]]
    faults: FaultInjector = field(default_factory=NoFaults)
    limits: Limits = field(default_factory=Limits)
    duplicate: bool = False
    workflow: WorkflowId = WorkflowId.TEAM

    def __post_init__(self) -> None:
        self.clock = ManualClock()
        self.store = MemoryStore()
        self.queue = MemoryQueue(duplicate=self.duplicate)
        self.artifacts = MemoryArtifacts()
        self.model = FakeModel(self.script)
        self.engine = Engine(
            store=self.store,
            queue=self.queue,
            artifacts=self.artifacts,
            model=self.model,
            clock=self.clock,
            faults=self.faults,
            limits=self.limits,
            jitter=lambda: 1.0,
        )
        self.runner = LocalRunner(self.engine, self.queue)

    async def submit(self, key: str = "k1", owner: str = OWNER) -> Run:
        run, _ = await self.engine.submit(
            owner=owner, snapshot_id=FIXTURE, idempotency_key=key, workflow=self.workflow
        )
        return run

    async def run(self) -> Run:
        return await self.runner.finish((await self.submit()).id)

    def calls(self, stage: StageId) -> int:
        return sum(1 for request in self.model.requests if request.stage is stage)


MakeHarness = Callable[..., Harness]


@pytest.fixture(scope="session")
def snapshot() -> Snapshot:
    return load_snapshot(FIXTURE)


@pytest.fixture
def make(snapshot: Snapshot) -> MakeHarness:
    def build(
        overrides: Mapping[StageId, Sequence[Reply]] | None = None, **options: object
    ) -> Harness:
        script = {**invoice_export_script(snapshot), **(overrides or {})}
        return Harness(script=script, **options)  # type: ignore[arg-type]

    return build
