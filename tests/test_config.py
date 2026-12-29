"""How the services are put together: the local server, cloud settings and credentials."""

from __future__ import annotations

import asyncio
from typing import Any

import google.auth
import httpx
import pytest
from fastapi import FastAPI
from test_web import calling

from surefoot import cli
from surefoot.adapters.cloud_tasks import CloudTasksQueue, default_credentials
from surefoot.adapters.firestore import FirestoreStore
from surefoot.config import ConfigError, cloud_engine
from surefoot.ports import ModelRequest
from surefoot.state import StageId
from surefoot.web import api, worker
from surefoot.workflow.schemas import Verdict


async def test_serve_runs_submitted_work_in_the_background(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[FastAPI] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: served.append(app))
    assert cli.serve("fake:0", 8000) == 0
    token = capsys.readouterr().out.split("session: ")[1].strip()

    async with calling(served[0], token) as client:
        reply = await client.post(
            "/runs", json={"snapshot_id": "invoice-export"}, headers={"Idempotency-Key": "k"}
        )
        for _ in range(500):
            run = (await client.get(reply.headers["location"])).json()
            if run["finished_at"] is not None:
                break
            await asyncio.sleep(0.02)
    assert run["status"] == "succeeded"


@pytest.fixture
def cloud_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> pytest.MonkeyPatch:
    monkeypatch.chdir(tmp_path)  # Away from any real .env file.
    for name, value in {
        "FIRESTORE_EMULATOR_HOST": "127.0.0.1:1",  # Never contacted, avoids real credentials.
        "GOOGLE_CLOUD_PROJECT": "p",
        "SUREFOOT_MODEL": "gemini",
        "SUREFOOT_LIMITS": '{"lease_seconds": 7}',
        "SUREFOOT_QUEUE": "projects/p/locations/l/queues/q",
        "SUREFOOT_WORKER_URL": "https://worker",
        "SUREFOOT_TASK_ACCOUNT": "tasks@p",
        "SUREFOOT_TASKS_ENDPOINT": "http://127.0.0.1:1",
        "SUREFOOT_API_TOKENS": "alice:" + "0" * 64,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    return monkeypatch


async def test_the_api_starts_without_the_model_key_but_a_worker_does_not(
    cloud_settings: pytest.MonkeyPatch,
) -> None:
    async with cloud_engine(runs_stages=False) as engine:
        assert engine.model.name == "gemini:gemini-3.5-flash-lite"
        assert engine.limits.lease_seconds == 7
        assert isinstance(engine.store, FirestoreStore)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        async with cloud_engine(runs_stages=True):
            pass
    cloud_settings.setenv("GEMINI_API_KEY", "k")
    async with cloud_engine(runs_stages=True) as engine:
        assert engine.model.name == "gemini:gemini-3.5-flash-lite"


async def test_real_credentials_are_never_sent_to_a_stand_in_queue(
    cloud_settings: pytest.MonkeyPatch,
) -> None:
    def refuse(**options: Any) -> None:
        raise AssertionError("asked for real credentials")

    cloud_settings.setattr(google.auth, "default", refuse)
    async with cloud_engine(runs_stages=False) as engine:
        assert isinstance(engine.queue, CloudTasksQueue)
        assert await engine.queue._get_token() == "local"
    cloud_settings.delenv("SUREFOOT_TASKS_ENDPOINT")
    with pytest.raises(AssertionError, match="real credentials"):
        async with cloud_engine(runs_stages=False):
            pass


async def test_entry_points_build_the_two_services(cloud_settings: pytest.MonkeyPatch) -> None:
    cloud_settings.setenv("GEMINI_API_KEY", "k")
    for app, has_docs in ((api(), 200), (worker(), 404)):
        async with calling(app) as client:
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/docs")).status_code == has_docs


async def test_an_access_token_is_shared_and_refreshed_only_when_it_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Credentials:
        valid, token, refreshes = False, "", 0

        def refresh(self, transport: object) -> None:
            self.refreshes += 1
            self.valid, self.token = True, f"token-{self.refreshes}"

    credentials = Credentials()
    monkeypatch.setattr(google.auth, "default", lambda **options: (credentials, "p"))
    get_token = default_credentials()
    assert set(await asyncio.gather(*(get_token() for _ in range(5)))) == {"token-1"}
    credentials.valid = False
    assert await get_token() == "token-2"


async def test_the_model_client_has_no_timeout_of_its_own(
    cloud_settings: pytest.MonkeyPatch,
) -> None:
    """The engine owns the time limit. A shorter one here would cut long answers off."""
    cloud_settings.setenv("GEMINI_API_KEY", "k")
    seen: list[Any] = []

    async def capture(self: httpx.AsyncClient, url: str, **options: Any) -> httpx.Response:
        seen.append(self.timeout)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

    cloud_settings.setattr(httpx.AsyncClient, "post", capture)
    async with cloud_engine(runs_stages=True) as engine:
        await engine.model.generate(
            ModelRequest(stage=StageId.REVIEW, system="s", prompt="p", output_schema=Verdict)
        )
    assert seen == [httpx.Timeout(None)]
