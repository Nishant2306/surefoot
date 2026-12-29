"""Random interleavings. Hypothesis looks for an order of events that breaks a promise."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from conftest import Harness
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from surefoot import transitions
from surefoot.adapters.fake_model import invoice_export_script
from surefoot.ports import FaultPoint, WorkerKilled
from surefoot.snapshot import load_snapshot
from surefoot.state import (
    ArtifactRef,
    ErrorCode,
    Limits,
    Run,
    RunStatus,
    StageId,
    StageStatus,
    WorkflowId,
)
from surefoot.transitions import REVIEWS, TransitionRejected

LIMITS = Limits(lease_seconds=60, max_model_calls=6, run_deadline_seconds=400)


class RunMachine(RuleBasedStateMachine):
    """Workers, a flaky queue, a clock and a user, all acting in any order."""

    def __init__(self) -> None:
        super().__init__()
        self.now = datetime(2026, 1, 1, tzinfo=UTC)
        self.run = transitions.new_run(
            run_id="r",
            owner="o",
            snapshot_id="s",
            issue="i",
            model="m",
            limits=LIMITS,
            now=self.now,
        )
        self.sent = {(StageId.PLAN, 1)}  # Every task ever sent. Any may arrive again.
        self.workers: list[tuple[StageId, str]] = []  # Every token ever granted.
        self.previous = self.run

    def apply(self, after: Run) -> None:
        self.previous, self.run = self.run, after
        self.sent |= {(i.stage, i.generation) for i in after.outbox}

    @rule(data=st.data())
    def deliver(self, data: st.DataObject) -> None:
        stage, generation = data.draw(st.sampled_from(sorted(self.sent)))
        token = f"t{len(self.workers)}"
        try:
            self.apply(
                transitions.claim(self.run, stage, generation=generation, token=token, now=self.now)
            )
        except TransitionRejected:
            return
        self.workers.append((stage, token))

    @precondition(lambda self: self.workers)
    @rule(data=st.data(), action=st.sampled_from(["call", "renew", "complete", "retry", "fail"]))
    def worker_acts(self, data: st.DataObject, action: str) -> None:
        stage, token = data.draw(st.sampled_from(self.workers))
        live = self.run.stages[stage].lease
        try:
            if action == "call":
                after = transitions.reserve_model_call(self.run, stage, token=token, now=self.now)
            elif action == "renew":
                after = transitions.renew(self.run, stage, token=token, now=self.now)
            elif action == "complete":
                after = transitions.complete(
                    self.run,
                    stage,
                    token=token,
                    output=ArtifactRef(key=token, sha256=""),
                    approved=data.draw(st.booleans()) if stage in REVIEWS else None,
                    now=self.now,
                )
            else:
                after = transitions.fail_attempt(
                    self.run,
                    stage,
                    token=token,
                    error=ErrorCode.INTERNAL,
                    retryable=action == "retry",
                    now=self.now,
                )
        except TransitionRejected:
            return
        assert live is not None, "a worker without a lease changed the run"
        assert live.token == token
        assert self.now < live.expires_at
        self.apply(after)

    @rule(seconds=st.sampled_from([1, 20, 45, 61]))
    def time_passes(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)

    @rule()
    def recovery_sweeps(self) -> None:
        self.apply(transitions.recover(self.run, now=self.now))

    @precondition(lambda self: self.run.outbox)
    @rule()
    def queue_accepts(self) -> None:
        self.apply(transitions.mark_dispatched(self.run, self.run.outbox[0], now=self.now))

    @rule()
    def user_cancels(self) -> None:
        try:
            self.apply(transitions.cancel(self.run, now=self.now))
        except TransitionRejected:
            assert self.run.status.terminal

    @invariant()
    def finished_runs_never_change(self) -> None:
        if self.previous.status.terminal:
            assert self.run == self.previous

    @invariant()
    def finished_stages_never_change(self) -> None:
        for stage_id, before in self.previous.stages.items():
            if before.status is StageStatus.SUCCEEDED:
                assert self.run.stages[stage_id] == before

    @invariant()
    def limits_hold(self) -> None:
        assert self.run.model_calls <= LIMITS.max_model_calls
        for stage in self.run.stages.values():
            assert len(stage.attempts) <= LIMITS.max_stage_attempts

    @invariant()
    def leases_match_status(self) -> None:
        for stage in self.run.stages.values():
            assert (stage.lease is not None) == (stage.status is StageStatus.LEASED)

    @invariant()
    def only_reviewed_runs_publish(self) -> None:
        reviewed = self.run.status in (RunStatus.SUCCEEDED, RunStatus.NEEDS_REVIEW)
        assert (self.run.published is not None) == reviewed

    @invariant()
    def live_runs_can_always_progress(self) -> None:
        """Nothing gets stuck: some stage is leased, dispatched, or waiting to be."""
        if not self.run.status.terminal:
            pending = {i.stage for i in self.run.outbox}
            assert any(
                s.lease or s.id in pending or (s.status is StageStatus.READY and s.dispatched_at)
                for s in self.run.stages.values()
            )

    def teardown(self) -> None:
        self.now = max(self.now, self.run.deadline)
        assert transitions.recover(self.run, now=self.now).status.terminal


TestRunMachine = RunMachine.TestCase
TestRunMachine.settings = settings(max_examples=300, stateful_step_count=60, deadline=None)


class KillPlan:
    """Lose the worker at each chosen (stage, attempt, point)."""

    def __init__(self, kills: set[tuple[StageId, int, FaultPoint]]) -> None:
        self.kills = kills

    def check(self, point: FaultPoint, stage: StageId, attempt: int) -> None:
        if (stage, attempt, point) in self.kills:
            raise WorkerKilled


@settings(max_examples=150, deadline=None)
@given(
    # Attempts 1 and 2 only, so attempt 3 always survives and the run must succeed.
    kills=st.sets(
        st.tuples(st.sampled_from(StageId), st.integers(1, 2), st.sampled_from(FaultPoint)),
        max_size=12,
    ),
    duplicate=st.booleans(),
    workflow=st.sampled_from(WorkflowId),
)
def test_any_survivable_set_of_crashes_still_publishes_once(
    kills: set[tuple[StageId, int, FaultPoint]], duplicate: bool, workflow: WorkflowId
) -> None:
    async def scenario() -> None:
        harness = Harness(
            script=invoice_export_script(load_snapshot("invoice-export")),
            faults=KillPlan(kills),
            limits=Limits(max_model_calls=50, run_deadline_seconds=5000),
            duplicate=duplicate,
            workflow=workflow,
        )
        run = await harness.run()
        assert run.status is RunStatus.SUCCEEDED
        assert run.published == run.stages[StageId.DRAFT].output
        for stage in run.stages.values():
            successes = [a for a in stage.attempts if a.outcome == "succeeded"]
            assert len(successes) == (stage.status is StageStatus.SUCCEEDED)
        assert run.model_calls == len(harness.model.requests)

    asyncio.run(scenario())
