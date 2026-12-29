"""Each rule of the run state machine, one at a time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from surefoot.state import (
    ArtifactRef,
    AttemptOutcome,
    DispatchIntent,
    ErrorCode,
    Limits,
    Run,
    RunStatus,
    StageId,
    StageStatus,
    Usage,
)
from surefoot.transitions import (
    Rejection,
    TransitionRejected,
    cancel,
    claim,
    complete,
    fail_attempt,
    mark_dispatched,
    new_run,
    recover,
    renew,
    reserve_model_call,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PLAN = StageId.PLAN


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def ref(key: str) -> ArtifactRef:
    return ArtifactRef(key=key, sha256="0" * 64)


def make_run(**limits: float) -> Run:
    return new_run(
        run_id="r1",
        owner="alice",
        snapshot_id="s",
        issue="i",
        model="m",
        limits=Limits.model_validate(limits),
        now=T0,
    )


def finish_stage(run: Run, stage: StageId, approved: bool | None = None) -> Run:
    token = f"{stage}-token"
    run = claim(run, stage, generation=run.stages[stage].generation, token=token, now=T0)
    return complete(run, stage, token=token, output=ref(stage), approved=approved, now=T0)


def through(run: Run, *stages: StageId) -> Run:
    for stage in stages:
        run = finish_stage(run, stage)
    return run


TO_REVIEW = (StageId.PLAN, StageId.REQUIREMENTS, StageId.REPOSITORY, StageId.DRAFT)


def outbox(run: Run) -> set[StageId]:
    return {intent.stage for intent in run.outbox}


def test_new_run_commits_the_first_dispatch_intent_with_the_run() -> None:
    run = make_run()
    assert run.status is RunStatus.QUEUED
    assert run.outbox == (DispatchIntent(stage=PLAN, generation=1, not_before=T0),)


def test_claim_grants_a_lease_and_starts_the_run() -> None:
    run = claim(make_run(lease_seconds=60), PLAN, generation=1, token="a", now=T0)
    assert run.status is RunStatus.RUNNING
    lease = run.stages[PLAN].lease
    assert lease is not None
    assert (lease.token, lease.expires_at) == ("a", at(60))
    assert run.outbox == ()


def test_duplicate_delivery_cannot_claim_twice() -> None:
    run = claim(make_run(), PLAN, generation=1, token="a", now=T0)
    with pytest.raises(TransitionRejected, match=Rejection.NOT_READY):
        claim(run, PLAN, generation=1, token="b", now=T0)


@pytest.mark.parametrize("generation", [0, 2])
def test_claim_rejects_another_generation(generation: int) -> None:
    with pytest.raises(TransitionRejected, match=Rejection.STALE_GENERATION):
        claim(make_run(), PLAN, generation=generation, token="a", now=T0)


def test_specialists_unblock_together_and_draft_waits_for_both() -> None:
    run = through(make_run(), PLAN)
    assert outbox(run) == {StageId.REQUIREMENTS, StageId.REPOSITORY}
    run = through(run, StageId.REPOSITORY)
    assert run.stages[StageId.DRAFT].status is StageStatus.BLOCKED
    run = through(run, StageId.REQUIREMENTS)
    assert outbox(run) == {StageId.DRAFT}


def test_approved_review_publishes_the_draft_and_skips_revision() -> None:
    run = finish_stage(through(make_run(), *TO_REVIEW), StageId.REVIEW, approved=True)
    assert run.status is RunStatus.SUCCEEDED
    assert run.published == ref(StageId.DRAFT)
    assert run.stages[StageId.REVISE].status is StageStatus.SKIPPED


@pytest.mark.parametrize(
    ("approved", "status"), [(True, RunStatus.SUCCEEDED), (False, RunStatus.NEEDS_REVIEW)]
)
def test_only_one_revision_is_allowed(approved: bool, status: RunStatus) -> None:
    run = finish_stage(through(make_run(), *TO_REVIEW), StageId.REVIEW, approved=False)
    assert outbox(run) == {StageId.REVISE}
    run = finish_stage(through(run, StageId.REVISE), StageId.FINAL_REVIEW, approved=approved)
    assert run.status is status
    assert run.published == ref(StageId.REVISE)


def test_a_verdict_is_required_exactly_for_review_stages() -> None:
    run = claim(make_run(), PLAN, generation=1, token="a", now=T0)
    with pytest.raises(ValueError, match="verdict"):
        complete(run, PLAN, token="a", output=ref("x"), approved=True, now=T0)
    with pytest.raises(ValueError, match="verdict"):
        finish_stage(through(make_run(), *TO_REVIEW), StageId.REVIEW)


@pytest.mark.parametrize(("token", "seconds"), [("other", 0), ("a", 60), ("a", 61)])
def test_result_needs_the_current_token_and_an_unexpired_lease(token: str, seconds: float) -> None:
    run = claim(make_run(lease_seconds=60), PLAN, generation=1, token="a", now=T0)
    with pytest.raises(TransitionRejected, match=Rejection.STALE_ATTEMPT):
        complete(run, PLAN, token=token, output=ref("x"), now=at(seconds))


def test_result_is_accepted_just_before_the_lease_expires() -> None:
    run = claim(make_run(lease_seconds=60), PLAN, generation=1, token="a", now=T0)
    run = complete(run, PLAN, token="a", output=ref("x"), now=at(59.999))
    assert run.stages[PLAN].status is StageStatus.SUCCEEDED


def test_late_result_from_a_replaced_worker_is_rejected() -> None:
    run = claim(make_run(lease_seconds=60), PLAN, generation=1, token="old", now=T0)
    run = recover(run, now=at(60))
    run = claim(run, PLAN, generation=2, token="new", now=at(61))
    with pytest.raises(TransitionRejected, match=Rejection.STALE_ATTEMPT):
        complete(run, PLAN, token="old", output=ref("late"), now=at(62))
    run = complete(run, PLAN, token="new", output=ref("good"), now=at(63))
    assert run.stages[PLAN].output == ref("good")


def test_renewal_extends_a_live_lease_but_never_revives_a_dead_one() -> None:
    run = claim(make_run(lease_seconds=60), PLAN, generation=1, token="a", now=T0)
    renewed = renew(run, PLAN, token="a", now=at(50))
    assert recover(renewed, now=at(109)) == renewed
    for token, seconds in (("a", 110), ("b", 60)):
        with pytest.raises(TransitionRejected, match=Rejection.STALE_ATTEMPT):
            renew(renewed, PLAN, token=token, now=at(seconds))
    with pytest.raises(TransitionRejected, match=Rejection.RUN_FINISHED):
        renew(cancel(renewed, now=at(51)), PLAN, token="a", now=at(52))


def test_recovery_requeues_only_the_lost_stage() -> None:
    run = through(make_run(lease_seconds=60), PLAN, StageId.REPOSITORY)
    run = claim(run, StageId.REQUIREMENTS, generation=1, token="a", now=T0)
    assert recover(run, now=at(59)) == run
    recovered = recover(run, now=at(60))
    assert outbox(recovered) == {StageId.REQUIREMENTS}
    lost = recovered.stages[StageId.REQUIREMENTS]
    assert lost.generation == 2
    assert lost.attempts[0].outcome is AttemptOutcome.LEASE_EXPIRED
    assert recovered.stages[StageId.REPOSITORY] == run.stages[StageId.REPOSITORY]


def test_recovery_stops_after_the_last_attempt() -> None:
    run = claim(make_run(max_stage_attempts=1), PLAN, generation=1, token="a", now=T0)
    run = recover(run, now=at(60))
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.WORKER_LOST)


def test_recovery_redispatches_a_task_the_queue_lost() -> None:
    run = make_run(redispatch_after_seconds=30)
    run = mark_dispatched(run, run.outbox[0], now=T0)
    assert recover(run, now=at(29)) == run
    run = recover(run, now=at(30))
    assert run.outbox == (DispatchIntent(stage=PLAN, generation=2, not_before=at(30)),)
    assert run.stages[PLAN].attempts == ()


def test_recovery_does_not_mistake_backoff_for_a_lost_task() -> None:
    run = make_run(redispatch_after_seconds=5, backoff_base_seconds=20)
    run = claim(run, PLAN, generation=1, token="a", now=T0)
    run = fail_attempt(
        run, PLAN, token="a", error=ErrorCode.MODEL_TRANSIENT, retryable=True, now=T0
    )
    run = mark_dispatched(run, run.outbox[0], now=T0)
    assert recover(run, now=at(24)) == run
    assert outbox(recover(run, now=at(25))) == {PLAN}


def test_mark_dispatched_ignores_an_intent_that_moved_on() -> None:
    run = make_run()
    intent = run.outbox[0]
    claimed = claim(run, PLAN, generation=1, token="a", now=T0)
    assert mark_dispatched(claimed, intent, now=T0) == claimed


def test_backoff_doubles_is_capped_and_jitter_halves_it() -> None:
    limits = {"backoff_base_seconds": 4, "backoff_max_seconds": 10, "max_stage_attempts": 5}

    def delays(jitter: float) -> list[float]:
        run, seen = make_run(**limits), []
        for generation in range(1, 5):
            run = claim(run, PLAN, generation=generation, token="a", now=T0)
            run = fail_attempt(
                run,
                PLAN,
                token="a",
                error=ErrorCode.MODEL_TRANSIENT,
                retryable=True,
                jitter=jitter,
                now=T0,
            )
            seen.append((run.outbox[0].not_before - T0).total_seconds())
        return seen

    assert delays(1) == [4, 8, 10, 10]
    assert delays(0) == [2, 4, 5, 5]


def test_permanent_error_fails_the_run_and_closes_the_sibling() -> None:
    run = through(make_run(), PLAN)
    for stage in (StageId.REQUIREMENTS, StageId.REPOSITORY):
        run = claim(run, stage, generation=1, token=stage, now=T0)
    run = fail_attempt(
        run,
        StageId.REQUIREMENTS,
        token=StageId.REQUIREMENTS,
        error=ErrorCode.MODEL_PERMANENT,
        retryable=False,
        now=T0,
    )
    assert (run.status, run.error) == (RunStatus.FAILED, ErrorCode.MODEL_PERMANENT)
    sibling = run.stages[StageId.REPOSITORY]
    assert sibling.lease is None
    assert sibling.attempts[0].outcome is AttemptOutcome.ABANDONED


def test_model_calls_are_capped_across_attempts() -> None:
    run = claim(
        make_run(max_model_calls=1, lease_seconds=60), PLAN, generation=1, token="a", now=T0
    )
    run = reserve_model_call(run, PLAN, token="a", now=T0)
    run = claim(recover(run, now=at(60)), PLAN, generation=2, token="b", now=at(60))
    with pytest.raises(TransitionRejected, match=Rejection.BUDGET_EXHAUSTED):
        reserve_model_call(run, PLAN, token="b", now=at(60))


def test_deadline_blocks_work_and_recovery_times_the_run_out() -> None:
    run = make_run(run_deadline_seconds=300)
    with pytest.raises(TransitionRejected, match=Rejection.DEADLINE_PASSED):
        claim(run, PLAN, generation=1, token="a", now=at(300))
    run = recover(run, now=at(300))
    assert (run.status, run.finished_at) == (RunStatus.TIMED_OUT, at(300))


def test_first_terminal_outcome_wins() -> None:
    canceled = cancel(make_run(), now=T0)
    assert recover(canceled, now=at(999)) == canceled
    with pytest.raises(TransitionRejected, match=Rejection.RUN_FINISHED):
        cancel(canceled, now=T0)
    with pytest.raises(TransitionRejected, match=Rejection.RUN_FINISHED):
        claim(canceled, PLAN, generation=1, token="a", now=T0)

    done = finish_stage(through(make_run(), *TO_REVIEW), StageId.REVIEW, approved=True)
    with pytest.raises(TransitionRejected, match=Rejection.RUN_FINISHED):
        cancel(done, now=T0)


def test_usage_adds_up_from_successes_and_failures() -> None:
    spent = Usage(input_tokens=10, output_tokens=5, reported_calls=1)
    run = claim(make_run(), PLAN, generation=1, token="a", now=T0)
    run = fail_attempt(
        run, PLAN, token="a", error=ErrorCode.INVALID_OUTPUT, retryable=True, usage=spent, now=T0
    )
    run = claim(run, PLAN, generation=2, token="b", now=T0)
    run = complete(run, PLAN, token="b", output=ref("x"), usage=spent, now=T0)
    assert run.usage == Usage(input_tokens=20, output_tokens=10, reported_calls=2)


def test_run_survives_a_json_round_trip() -> None:
    run = claim(make_run(), PLAN, generation=1, token="a", now=T0)
    assert Run.model_validate_json(run.model_dump_json()) == run
