"""The public demo: what a stranger can do, how often, and what a kill really does."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from conftest import Harness, MakeHarness
from hypothesis import given
from hypothesis import strategies as st
from test_web import TOKENS, calling, engine_of

from surefoot.adapters.memory import MemoryDemo
from surefoot.demo import OWNER, Day, Demo, DemoLimits, Refused, admit, visitor_address
from surefoot.ports import ModelError, StageTask, WorkerKilled
from surefoot.state import AttemptOutcome, RunStatus, StageId
from surefoot.transitions import Rejection, TransitionRejected
from surefoot.web import create_api

FIXTURE = "invoice-export"


def make_demo(harness: Harness, **limits: int) -> Demo:
    limits = {"runs_per_minute": 99, **limits}  # Only its own test cares about this one.
    return Demo(harness.engine, MemoryDemo(), FIXTURE, DemoLimits(**limits))


def page(harness: Harness, demo: Demo, token: str | None = None) -> Any:
    return calling(create_api(engine_of(harness), TOKENS, lambda engine: demo), token)


async def start(client: httpx.AsyncClient, key: str, address: str = "1.1.1.1") -> httpx.Response:
    headers = {"Idempotency-Key": key.ljust(16, "-"), "X-Forwarded-For": address}
    return await client.post("/demo/runs", headers=headers)


# --- limits ------------------------------------------------------------------------------


@given(
    st.lists(st.tuples(st.sampled_from("abcd"), st.integers(0, 12), st.integers(0, 40))),
    st.integers(0, 8),
    st.integers(0, 4),
    st.integers(0, 3),
)
def test_no_order_of_requests_gets_past_the_limits(
    requests: Sequence[tuple[str, int, int]], per_day: int, per_visitor: int, per_minute: int
) -> None:
    limits = DemoLimits(
        runs_per_day=per_day, runs_per_visitor=per_visitor, runs_per_minute=per_minute
    )
    day, now = Day(), datetime(2026, 1, 1, tzinfo=UTC)
    for address, key, pause in requests:
        now += timedelta(seconds=pause)
        try:
            day = admit(day, address=address, key=str(key), limits=limits, now=now)
        except Refused:
            continue
        # A repeat never counts twice.
        assert admit(day, address=address, key=str(key), limits=limits, now=now) == day
    assert len(day.starts) <= per_day
    assert all(day.used_by(address) <= per_visitor for address in "abcd")
    times = [start.at for start in day.starts.values()]
    for end in times:
        assert sum(end - timedelta(minutes=1) < t <= end for t in times) <= per_minute


@pytest.mark.parametrize(
    ("forwarded", "expected"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("1.1.1.1, 203.0.113.9", "203.0.113.9"),  # The first one was made up by the caller.
        ("2001:db8:1:2:aaaa::1", "2001:0db8:0001:0002"),
        ("2001:db8:1:2:bbbb::9", "2001:0db8:0001:0002"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("", "10.0.0.1"),
        ("nonsense", "unknown"),
    ],
)
def test_visitors_are_told_apart_by_the_address_google_adds(forwarded: str, expected: str) -> None:
    assert visitor_address(forwarded, "10.0.0.1") == expected


async def test_visitor_and_daily_limits_over_http(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness, runs_per_day=3, runs_per_visitor=2)
    async with page(harness, demo) as client:
        for key in ("a", "b"):
            reply = await start(client, key)
            assert reply.status_code == 202
            await harness.runner.finish(reply.json()["id"])
        assert (await start(client, "a")).status_code == 202  # A repeat is not a new run.

        refused = await start(client, "c")
        assert (refused.status_code, refused.json()["reason"]) == (429, "visitor_full")
        spoofed = await start(client, "c", "9.9.9.9, 1.1.1.1")
        assert spoofed.json()["reason"] == "visitor_full"

        assert (await start(client, "d", "2.2.2.2")).status_code == 202
        assert (await start(client, "e", "3.3.3.3")).json()["reason"] == "day_full"
        status = (await client.get("/demo", headers={"X-Forwarded-For": "3.3.3.3"})).json()
        assert status == {"open": True, "runs_left_today": 0, "runs_left_for_you": 0}

        harness.clock.advance(timedelta(days=1).total_seconds())
        assert (await client.get("/demo")).json()["runs_left_today"] == 3


async def test_a_busy_refusal_does_not_use_up_a_run(make: MakeHarness) -> None:
    harness = make()
    async with page(harness, make_demo(harness, runs_per_visitor=5)) as client:
        assert [(await start(client, k)).status_code for k in "ab"] == [202, 202]
        assert (await start(client, "c")).json()["reason"] == "busy"
        left = (await client.get("/demo", headers={"X-Forwarded-For": "1.1.1.1"})).json()
        assert left["runs_left_for_you"] == 3


async def test_new_runs_are_spread_out_to_stay_inside_the_model_quota(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness, runs_per_minute=2)
    async with page(harness, demo) as client:
        for key in "ab":
            run_id = (await start(client, key)).json()["id"]
            await harness.runner.finish(run_id)
        refused = await start(client, "c", "2.2.2.2")
        assert (refused.status_code, refused.json()["reason"]) == (429, "busy")
        harness.clock.advance(60)
        assert (await start(client, "c", "2.2.2.2")).status_code == 202


async def test_only_the_owner_can_use_the_off_switch(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness)
    async with page(harness, demo) as stranger:
        assert (await stranger.put("/demo", json={"open": False})).status_code == 401
    async with page(harness, demo, "alice-token") as client:
        assert (await client.put("/demo", json={"open": False})).status_code == 200
        refused = await start(client, "a")
        assert (refused.status_code, refused.json()["reason"]) == (503, "closed")
        assert not harness.model.requests
        await client.put("/demo", json={"open": True})
        assert (await start(client, "a")).status_code == 202


async def test_visitors_see_demo_runs_only_and_no_secrets(make: MakeHarness) -> None:
    harness = make()
    private = await harness.submit()
    async with page(harness, make_demo(harness)) as client:
        for path in ("", "/brief"):
            assert (await client.get(f"/demo/runs/{private.id}{path}")).status_code == 404
        kill = await client.post(f"/demo/runs/{private.id}/kill", json={"stage": "draft"})
        assert kill.status_code == 404

        run_id = (await start(client, "a")).json()["id"]
        assert (await client.get(f"/demo/runs/{run_id}/brief")).status_code == 404
        run = await harness.runner.finish(run_id)
        text = (await client.get(f"/demo/runs/{run_id}")).text
        assert not any(a.token in text for s in run.stages.values() for a in s.attempts)


async def test_the_brief_shows_the_exact_lines_it_cites(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness)
    async with page(harness, demo) as client:
        run_id = (await start(client, "a")).json()["id"]
        await harness.runner.finish(run_id)
        brief = (await client.get(f"/demo/runs/{run_id}/brief")).json()
        cited = [c for claim in brief["requirements"] for c in claim["citations"]]
        assert cited
        for c in cited:
            source = next(s for s in demo.snapshot.sources if s.path == c["path"])
            assert c["lines"] == list(source.lines[c["start"] - 1 : c["end"]])
        issue = (await client.get("/demo/issue")).json()
        assert issue["title"] == brief["title"]


async def test_a_shared_link_works_for_others_and_when_live_runs_are_off(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness, runs_per_visitor=1)
    async with page(harness, demo) as client:
        run_id = (await start(client, "mine", "1.1.1.1")).json()["id"]
        await harness.runner.finish(run_id)
        await demo.store.set_open(False)
        other = {"X-Forwarded-For": "2.2.2.2"}
        run = await client.get(f"/demo/runs/{run_id}", headers=other)
        brief = await client.get(f"/demo/runs/{run_id}/brief", headers=other)
        opened = await client.get(f"/?run={run_id}", headers=other)
    assert run.json()["status"] == RunStatus.SUCCEEDED
    assert brief.json()["requirements"]
    assert opened.status_code == 200
    assert "1.1.1.1" not in run.text


async def test_the_page_is_served_with_a_strict_policy(make: MakeHarness) -> None:
    harness = make()
    async with page(harness, make_demo(harness)) as client:
        reply = await client.get("/")
        assert reply.headers["content-type"].startswith("text/html")
        assert "default-src 'self'" in reply.headers["content-security-policy"]
        assert "unsafe" not in reply.headers["content-security-policy"]
        assert (await client.get("/docs")).status_code == 200
        assert (await client.get("/../config.py")).status_code == 404


# --- kills -------------------------------------------------------------------------------

ROUTE = (StageId.PLAN, StageId.REQUIREMENTS, StageId.REPOSITORY, StageId.DRAFT, StageId.REVIEW)


@pytest.mark.parametrize("stage", ROUTE)
async def test_a_kill_costs_one_attempt_of_one_stage(make: MakeHarness, stage: StageId) -> None:
    harness = make()
    demo = make_demo(harness)
    run = await demo.start(address="a", key="k")
    await demo.kill(run.id, stage)
    run = await harness.runner.finish(run.id)

    assert run.status is RunStatus.SUCCEEDED
    assert harness.runner.killed == 1
    assert run.kill and run.kill.landed_at
    lost, retried = run.stages[stage].attempts
    assert (lost.outcome, retried.outcome) == (
        AttemptOutcome.LEASE_EXPIRED,
        AttemptOutcome.SUCCEEDED,
    )
    assert all(len(run.stages[s].attempts) == 1 for s in ROUTE if s is not stage)
    assert [harness.calls(s) for s in ROUTE] == [2 if s is stage else 1 for s in ROUTE]
    # Noticed when the lease ran out, not because anyone reported it.
    assert lost.ended_at and lost.ended_at >= run.kill.landed_at + timedelta(seconds=4)


async def test_a_kill_during_the_model_call_loses_the_answer(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness)
    run = await demo.start(address="a", key="k")
    started, answer = asyncio.Event(), asyncio.Event()
    generate = harness.model.generate

    async def slow(request: Any) -> Any:
        started.set()
        await answer.wait()
        return await generate(request)

    harness.model.generate = slow  # type: ignore[method-assign]
    working = asyncio.create_task(harness.runner.finish(run.id))
    await started.wait()
    await demo.kill(run.id, StageId.PLAN)
    answer.set()
    run = await working
    assert run.status is RunStatus.SUCCEEDED
    assert len(run.stages[StageId.PLAN].attempts) == 2


async def test_a_kill_also_lands_when_the_model_fails(make: MakeHarness) -> None:
    harness = make({StageId.PLAN: [ModelError("busy", retryable=True)]})
    demo = make_demo(harness)
    run = await demo.start(address="a", key="k")
    await demo.kill(run.id, StageId.PLAN)
    with pytest.raises(WorkerKilled):
        await harness.engine.handle(StageTask(run_id=run.id, stage=StageId.PLAN, generation=1))
    run = await demo.get(run.id)
    assert run.kill and run.kill.landed_at
    assert run.stages[StageId.PLAN].attempts[0].outcome is None  # Nothing was recorded.


async def test_one_kill_per_run_and_none_after_a_stage_is_done(make: MakeHarness) -> None:
    harness = make()
    demo = make_demo(harness)
    first = await demo.start(address="a", key="k1")
    await demo.kill(first.id, StageId.DRAFT)
    with pytest.raises(TransitionRejected) as again:
        await demo.kill(first.id, StageId.REVIEW)
    assert again.value.reason is Rejection.ALREADY_KILLED

    second = await demo.start(address="a", key="k2")
    await harness.runner.finish(second.id)
    async with page(harness, demo) as client:
        reply = await client.post(f"/demo/runs/{second.id}/kill", json={"stage": "plan"})
        assert (reply.status_code, reply.json()["reason"]) == (409, "run_finished")


async def test_a_kill_and_a_result_cannot_both_win(make: MakeHarness) -> None:
    """Whichever is written first decides. Tried at every moment of a stage's life."""
    outcomes = set()
    for pause in range(40):
        harness = make()
        demo = make_demo(harness)
        run = await demo.start(address="a", key="k")
        working = asyncio.create_task(harness.runner.finish(run.id))
        for _ in range(pause):
            await asyncio.sleep(0)
        try:
            await demo.kill(run.id, StageId.PLAN)
            ordered = True
        except TransitionRejected as late:
            assert late.reason in (Rejection.STAGE_FINISHED, Rejection.RUN_FINISHED)
            ordered = False
        run = await working
        assert run.status is RunStatus.SUCCEEDED
        assert harness.runner.killed == ordered
        assert len(run.stages[StageId.PLAN].attempts) == 1 + ordered
        outcomes.add(ordered)
    assert outcomes == {True, False}


async def test_owner_runs_belong_to_someone_else(make: MakeHarness) -> None:
    harness = make()
    run = await make_demo(harness).start(address="a", key="k")
    assert run.owner == OWNER
    assert run.limits.lease_seconds == 6
    assert harness.engine.limits.lease_seconds == 15  # Other runs keep the usual limits.
