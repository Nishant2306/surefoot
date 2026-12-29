"""Cloud Tasks through its REST API."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import google.auth
import google.auth.transport.requests
import httpx

from ..ports import Task

ENDPOINT = "https://cloudtasks.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"

GetToken = Callable[[], Awaitable[str]]


class QueueUnavailable(Exception):
    pass


class CloudTasksQueue:
    def __init__(
        self,
        client: httpx.AsyncClient,
        get_token: GetToken,
        *,
        queue: str,
        worker_url: str,
        service_account: str,
        endpoint: str = ENDPOINT,
        dispatch_deadline_seconds: int = 600,
    ) -> None:
        """`queue` is `projects/P/locations/L/queues/Q`.

        Tasks carry a signed identity for `service_account`, which Cloud Run checks before
        a request reaches the private worker.
        """
        self._client = client
        self._get_token = get_token
        self._queue = queue
        self._worker_url = worker_url.rstrip("/")
        self._service_account = service_account
        self._endpoint = endpoint.rstrip("/")
        self._deadline = f"{dispatch_deadline_seconds}s"

    async def enqueue(self, task: Task, *, not_before: datetime) -> None:
        body = {
            "task": {
                "name": f"{self._queue}/tasks/{task.name}",
                "scheduleTime": not_before.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "dispatchDeadline": self._deadline,
                "httpRequest": {
                    "url": f"{self._worker_url}/tasks",
                    "httpMethod": "POST",
                    "headers": {"Content-Type": "application/json"},
                    "body": base64.b64encode(task.model_dump_json().encode()).decode(),
                    "oidcToken": {
                        "serviceAccountEmail": self._service_account,
                        "audience": self._worker_url,
                    },
                },
            }
        }
        response = await self._client.post(
            f"{self._endpoint}/v2/{self._queue}/tasks",
            json=body,
            headers={"Authorization": f"Bearer {await self._get_token()}"},
            timeout=10,
        )
        # 409 means a task with this name was already accepted, which is what we want.
        if response.status_code not in (200, 409):
            raise QueueUnavailable(f"HTTP {response.status_code}")


def default_credentials() -> GetToken:
    """Tokens for the service account that this process runs as."""
    credentials, _ = google.auth.default(scopes=[SCOPE])
    transport = google.auth.transport.requests.Request()
    lock = asyncio.Lock()

    async def get_token() -> str:
        async with lock:
            if not credentials.valid:
                await asyncio.to_thread(credentials.refresh, transport)
        return str(credentials.token)

    return get_token
