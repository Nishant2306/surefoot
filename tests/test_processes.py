"""The deployed shape on one machine: an API process, two worker processes, Firestore, and
a stand-in for Cloud Tasks. Here a killed worker is a real process that really dies."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response

from surefoot.cli import new_token

pytestmark = pytest.mark.emulator

QUEUE = "projects/p/locations/l/queues/q"
LEASE_SECONDS = 3


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@dataclass
class CloudTasksStub:
    """Unique names, scheduled delivery, and retries until a worker answers with success."""

    workers: list[int]
    duplicate: bool = False
    delivered: list[tuple[str, int]] = field(default_factory=list)
    refused_names: int = 0

    def __post_init__(self) -> None:
        self._names: set[str] = set()
        self._running: set[asyncio.Task[None]] = set()
        # Stages alternate between workers, so parallel stages land on different ones.
        self._for_stages = itertools.cycle(self.workers)
        self._for_checks = itertools.cycle(self.workers)

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.post("/v2/{queue:path}/tasks")
        async def create(queue: str, request: Request, response: Response) -> dict[str, Any]:
            task: dict[str, Any] = (await request.json())["task"]
            if task["name"] in self._names:
                self.refused_names += 1
                response.status_code = 409
                return {"error": {"status": "ALREADY_EXISTS"}}
            self._names.add(task["name"])
            for _ in range(2 if self.duplicate else 1):
                delivery = asyncio.create_task(self._deliver(task))
                self._running.add(delivery)
                delivery.add_done_callback(self._running.discard)
            return task

        return app

    async def _deliver(self, task: dict[str, Any]) -> None:
        due = datetime.fromisoformat(task["scheduleTime"])
        await asyncio.sleep(max(0.0, (due - datetime.now(UTC)).total_seconds()))
        name = task["name"].rsplit("/", 1)[-1]
        ports = self._for_checks if "-recover-" in name else self._for_stages
        call = task["httpRequest"]
        async with httpx.AsyncClient(timeout=60) as client:
            for _ in range(20):
                port = next(ports)
                self.delivered.append((name, port))
                with contextlib.suppress(httpx.TransportError):
                    reply = await client.post(
                        f"http://127.0.0.1:{port}/tasks",
                        content=base64.b64decode(call["body"]),
                        headers=call["headers"],
                    )
                    if reply.is_success:
                        return
                await asyncio.sleep(0.2)

    def stop(self) -> None:
        for delivery in self._running:
            delivery.cancel()


@dataclass
class Cloud:
    client: httpx.AsyncClient
    queue: CloudTasksStub
    workers: dict[int, subprocess.Popen[bytes]]

    async def submit(self) -> str:
        reply = await self.client.post(
            "/runs", json={"snapshot_id": "invoice-export"}, headers={"Idempotency-Key": "k"}
        )
        assert reply.status_code == 202, reply.text
        run_id: str = reply.json()["id"]
        return run_id

    async def wait_for(self, run_id: str, ready: Callable[[dict[str, Any]], bool]) -> Any:
        async with asyncio.timeout(45):
            while True:
                run = (await self.client.get(f"/runs/{run_id}")).json()
                if ready(run):
                    return run
                await asyncio.sleep(0.1)


def stage(run: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(s for s in run["stages"] if s["id"] == name)
    return found


def finished(run: dict[str, Any]) -> bool:
    return run["finished_at"] is not None


@contextlib.asynccontextmanager
async def cloud(*, duplicate: bool = False) -> AsyncIterator[Cloud]:
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        assert not os.environ.get("REQUIRE_EMULATOR"), "the Firestore emulator is not running"
        pytest.skip("FIRESTORE_EMULATOR_HOST is not set")

    queue_port, api_port, *worker_ports = (free_port() for _ in range(4))
    token, entry = new_token("alice")
    shared = {
        **{k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"},
        "GOOGLE_CLOUD_PROJECT": f"test-{uuid.uuid4().hex[:12]}",
        "SUREFOOT_MODEL": "fake:1.5",
        "SUREFOOT_LIMITS": json.dumps({"lease_seconds": LEASE_SECONDS}),
        "SUREFOOT_QUEUE": QUEUE,
        "SUREFOOT_WORKER_URL": "http://worker.invalid",
        "SUREFOOT_TASK_ACCOUNT": "tasks@p",
        "SUREFOOT_TASKS_ENDPOINT": f"http://127.0.0.1:{queue_port}",
    }

    def start(role: str, port: int, **extra: str) -> subprocess.Popen[bytes]:
        command = [sys.executable, "-m", "uvicorn", "--factory", f"surefoot.web:{role}"]
        options = ["--port", str(port), "--log-level", "warning"]
        return subprocess.Popen([*command, *options], env={**shared, **extra})

    queue = CloudTasksStub(worker_ports, duplicate=duplicate)
    server = uvicorn.Server(uvicorn.Config(queue.app(), port=queue_port, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    workers = {port: start("worker", port) for port in worker_ports}
    processes = [start("api", api_port, SUREFOOT_API_TOKENS=entry), *workers.values()]
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{api_port}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        ) as client:
            async with asyncio.timeout(40):
                for port in (api_port, *worker_ports):
                    while True:
                        with contextlib.suppress(httpx.TransportError):
                            if (await client.get(f"http://127.0.0.1:{port}/health")).is_success:
                                break
                        await asyncio.sleep(0.1)
            yield Cloud(client, queue, workers)
    finally:
        queue.stop()
        for process in processes:
            process.kill()
        for process in processes:
            process.wait(timeout=10)
        server.should_exit = True
        await serving


async def test_run_finishes_across_processes_with_every_task_delivered_twice() -> None:
    async with cloud(duplicate=True) as system:
        run = await system.wait_for(await system.submit(), finished)
        assert run["status"] == "succeeded", run
        assert run["model_calls"] == 5
        assert all(len(s["attempts"]) <= 1 for s in run["stages"])  # No healthy worker is lost.
        assert {port for _, port in system.queue.delivered} == set(system.workers)
        brief = await system.client.get(f"/runs/{run['id']}/artifact")
        assert brief.text.startswith("# Let users export")


async def test_killing_a_worker_process_loses_only_its_own_stage() -> None:
    async with cloud() as system:
        run_id = await system.submit()
        await system.wait_for(
            run_id,
            lambda run: all(stage(run, s)["attempts"] for s in ("requirements", "repository")),
        )
        [victim] = [p for name, p in system.queue.delivered if name.endswith("requirements-1")]
        system.workers[victim].kill()
        system.workers[victim].wait(timeout=10)
        killed_at = time.time()

        run = await system.wait_for(run_id, finished)
        assert run["status"] == "succeeded", run
        lost, retried = stage(run, "requirements")["attempts"]
        assert (lost["outcome"], retried["outcome"]) == ("lease_expired", "succeeded")
        assert len(stage(run, "repository")["attempts"]) == 1  # The survivor's work is kept.

        noticed = datetime.fromisoformat(lost["ended_at"]).timestamp() - killed_at
        print(f"dead worker noticed after {noticed:.1f}s with a {LEASE_SECONDS}s lease")
        assert noticed < LEASE_SECONDS + 5
        assert (await system.client.get(f"/runs/{run_id}/artifact")).is_success


async def test_the_kill_button_ends_a_real_process() -> None:
    async with cloud() as system:
        reply = await system.client.post("/demo/runs", headers={"Idempotency-Key": "k" * 16})
        assert reply.status_code == 202, reply.text
        address = f"/demo/runs/{reply.json()['id']}"
        ordered = await system.client.post(f"{address}/kill", json={"stage": "draft"})
        assert ordered.status_code == 200, ordered.text

        run = reply.json()
        async with asyncio.timeout(45):
            while not finished(run):
                await asyncio.sleep(0.2)
                run = (await system.client.get(address)).json()
        exits = [process.poll() for process in system.workers.values()]
        assert sorted(exits, key=str) == [1, None]  # One died of the kill. One is still up.
        assert run["status"] == "succeeded", run
        assert [a["outcome"] for a in stage(run, "draft")["attempts"]] == [
            "lease_expired",
            "succeeded",
        ]
        assert run["kill"]["landed_at"]
        assert (await system.client.get(f"{address}/brief")).is_success
