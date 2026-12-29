"""The HTTP surface: what callers can do, see, and not do."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from conftest import Harness, MakeHarness
from fastapi import FastAPI

from surefoot.adapters.cloud_tasks import CloudTasksQueue, QueueUnavailable
from surefoot.engine import Engine
from surefoot.ports import RecoverTask, StageTask
from surefoot.state import RunStatus, StageId
from surefoot.web import create_api, create_worker

TOKENS = {hashlib.sha256(f"{name}-token".encode()).hexdigest(): name for name in ("alice", "bob")}
BODY = {"snapshot_id": "invoice-export"}


@asynccontextmanager
async def calling(app: FastAPI, token: str | None = None) -> AsyncIterator[httpx.AsyncClient]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test", headers=headers
        ) as client,
    ):
        yield client


def engine_of(harness: Harness) -> Any:
    @asynccontextmanager
    async def engine() -> AsyncIterator[Engine]:
        yield harness.engine

    return engine


def api(harness: Harness, token: str | None = "alice-token") -> Any:
    return calling(create_api(engine_of(harness), TOKENS), token)


async def submit(client: httpx.AsyncClient, key: str = "k", **body: Any) -> httpx.Response:
    return await client.post("/runs", json={**BODY, **body}, headers={"Idempotency-Key": key})


async def test_submit_poll_and_download(make: MakeHarness) -> None:
    harness = make()
    async with api(harness) as client:
        response = await submit(client)
        assert response.status_code == 202
        assert response.json()["status"] == "queued"
        url = response.headers["location"]
        assert (await client.get(f"{url}/artifact")).status_code == 404

        await harness.runner.finish(response.json()["id"])
        run = (await client.get(url)).json()
        assert (run["status"], run["has_brief"], run["model_calls"]) == ("succeeded", True, 5)
        assert [s["id"] for s in run["stages"]][:3] == ["plan", "requirements", "repository"]
        brief = await client.get(f"{url}/artifact")
        assert brief.headers["content-type"].startswith("text/markdown")
        assert brief.text.startswith("# Let users export")


async def test_responses_never_contain_lease_tokens(make: MakeHarness) -> None:
    harness = make()
    async with api(harness) as client:
        run_id = (await submit(client)).json()["id"]
        run = await harness.runner.finish(run_id)
        tokens = [a.token for s in run.stages.values() for a in s.attempts]
        text = (await client.get(f"/runs/{run_id}")).text
        assert len(tokens) == 5
        assert not any(token in text for token in tokens)
        assert "token" not in text.replace("input_tokens", "").replace("output_tokens", "")


async def test_repeating_and_reusing_a_key(make: MakeHarness) -> None:
    async with api(make()) as client:
        first = await submit(client)
        again = await submit(client)
        assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
        assert (await submit(client, issue="Something else")).status_code == 409


async def test_too_many_runs_is_429(make: MakeHarness) -> None:
    async with api(make()) as client:
        codes = [(await submit(client, key=str(n))).status_code for n in range(3)]
    assert codes == [202, 202, 429]


async def test_cancel(make: MakeHarness) -> None:
    harness = make()
    async with api(harness) as client:
        url = (await submit(client)).headers["location"]
        for _ in range(2):  # The second is a repeat, and changes nothing.
            response = await client.post(f"{url}/cancel")
            assert (response.status_code, response.json()["status"]) == (200, "canceled")


@pytest.mark.parametrize("token", [None, "wrong", "", next(iter(TOKENS))])
async def test_every_run_route_needs_a_valid_token(make: MakeHarness, token: str | None) -> None:
    harness = make()
    run = await harness.submit()
    async with api(harness, token) as client:
        assert (await submit(client)).status_code == 401
        assert (await client.get(f"/runs/{run.id}")).status_code == 401
        assert (await client.post(f"/runs/{run.id}/cancel")).status_code == 401
        assert (await client.get(f"/runs/{run.id}/artifact")).status_code == 401
        assert (await client.get("/health")).status_code == 200


async def test_another_owner_gets_the_same_404_as_for_a_missing_run(make: MakeHarness) -> None:
    harness = make()
    run = await harness.run()  # Owned by alice.
    async with api(harness, "bob-token") as client:
        for path in ("", "/artifact"):
            other = await client.get(f"/runs/{run.id}{path}")
            missing = await client.get(f"/runs/nope{path}")
            assert (other.status_code, other.text) == (missing.status_code, missing.text)
            assert other.status_code == 404
        assert (await client.post(f"/runs/{run.id}/cancel")).status_code == 404


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"snapshot_id": "nope"}, 404),
        ({"snapshot_id": "../secrets"}, 404),
        ({"issue": " \n "}, 422),
        ({"issue": "x" * 20_001}, 422),
        ({"workflow": "swarm"}, 422),
        ({"limits": {"max_model_calls": 9999}}, 422),
    ],
)
async def test_bad_requests_are_refused(make: MakeHarness, body: dict[str, Any], code: int) -> None:
    harness = make()
    async with api(harness) as client:
        assert (await submit(client, **body)).status_code == code
        assert (await client.post("/runs", json=BODY)).status_code == 422  # No key.
    assert await harness.store.list_active() == []


async def test_public_service_has_no_worker_routes(make: MakeHarness) -> None:
    async with api(make()) as client:
        assert (await client.post("/tasks", json={})).status_code == 404
        assert (await client.post("/sweep")).status_code == 404


async def test_worker_runs_tasks_and_sweeps(make: MakeHarness) -> None:
    harness = make()
    run = await harness.submit()
    [task] = harness.queue.take_due(harness.clock.now())
    async with calling(create_worker(engine_of(harness))) as client:

        async def deliver(content: str) -> httpx.Response:
            return await client.post(
                "/tasks", content=content, headers={"Content-Type": "application/json"}
            )

        assert (await deliver(task.model_dump_json())).json() == {"result": "completed"}
        assert (await deliver(task.model_dump_json())).json() == {"result": "not_ready"}
        check = RecoverTask(run_id=run.id, due=harness.clock.now())
        assert (await deliver(check.model_dump_json())).json() == {"result": "recovered"}
        gone = StageTask(run_id="gone", stage=StageId.PLAN, generation=1)
        assert (await deliver(gone.model_dump_json())).json() == {"result": "unknown_run"}
        assert (await deliver("{}")).status_code == 422
        assert (await client.get("/openapi.json")).status_code == 404

        harness.clock.advance(1000)
        assert (await client.post("/sweep")).status_code == 200
    assert (await harness.store.get(run.id)).status is RunStatus.TIMED_OUT


# --- Cloud Tasks ---

QUEUE = "projects/p/locations/us-central1/queues/q"


async def enqueue(handler: Any) -> None:
    async def token() -> str:
        return "access"

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        queue = CloudTasksQueue(
            client, token, queue=QUEUE, worker_url="https://worker/", service_account="sa@p"
        )
        task = StageTask(run_id="r1", stage=StageId.FINAL_REVIEW, generation=2)
        await queue.enqueue(task, not_before=datetime(2026, 1, 1, tzinfo=UTC))


async def test_cloud_tasks_request_is_named_scheduled_and_signed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    await enqueue(handler)
    [request] = seen
    task = json.loads(request.content)["task"]
    assert str(request.url) == f"https://cloudtasks.googleapis.com/v2/{QUEUE}/tasks"
    assert request.headers["authorization"] == "Bearer access"
    assert task["name"] == f"{QUEUE}/tasks/r1-final_review-2"
    assert task["scheduleTime"] == "2026-01-01T00:00:00Z"
    http = task["httpRequest"]
    assert http["url"] == "https://worker/tasks"
    assert http["oidcToken"] == {"serviceAccountEmail": "sa@p", "audience": "https://worker"}
    body = StageTask.model_validate_json(base64.b64decode(http["body"]))
    assert (body.run_id, body.generation) == ("r1", 2)


async def test_cloud_tasks_treats_a_known_name_as_success() -> None:
    await enqueue(lambda request: httpx.Response(409, json={}))
    with pytest.raises(QueueUnavailable, match="503"):
        await enqueue(lambda request: httpx.Response(503))
