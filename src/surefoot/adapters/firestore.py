"""Runs and artifacts in Firestore.

A run is one document. It is stored as JSON, next to the few fields that are queried.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, TypeVar

from google.api_core.exceptions import Aborted, AlreadyExists, FailedPrecondition
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from ..demo import Day
from ..ports import IdempotencyConflict, NotFound, TooManyActiveRuns
from ..state import ArtifactRef, Run

T = TypeVar("T")

RUNS = "runs"
KEYS = "idempotency_keys"
ARTIFACTS = "artifacts"
DEMO_DAYS = "demo_days"
DEMO_SETTINGS = "demo_settings"

MAX_ATTEMPTS = 20

# A call that hangs must not hold a worker: past this, fail and let recovery take over.
CALL_SECONDS = 10
CREATE_SECONDS = 30


class Contention(Exception):
    """Other writers kept winning. Whoever called can safely try again."""


async def _check_and_set(
    client: firestore.AsyncClient,
    ref: Any,
    parse: Callable[[Any], T],
    fields: Callable[[T], dict[str, Any]],
    change: Callable[[T], T],
) -> T:
    # Not a transaction, so that tests on the emulator mean something. Real Firestore handles
    # both about equally fast, but on the emulator transactions on one document block each
    # other for seconds, which is long enough to lose a lease.
    for attempt in range(MAX_ATTEMPTS):
        snap = await ref.get(timeout=CALL_SECONDS)
        before = parse(snap)
        after = change(before)
        if after == before:
            return before
        try:
            if snap.exists:
                unchanged = client.write_option(last_update_time=snap.update_time)
                await ref.update(fields(after), option=unchanged, timeout=CALL_SECONDS)
            else:
                await ref.create(fields(after), timeout=CALL_SECONDS)
            return after
        except (AlreadyExists, FailedPrecondition, Aborted):
            await asyncio.sleep(random.uniform(0, 0.02 * 2 ** min(attempt, 5)))
    raise Contention(ref.id)


def _fields(run: Run) -> dict[str, Any]:
    return {
        "owner": run.owner,
        "active": not run.status.terminal,
        "status": run.status.value,
        "created_at": run.created_at,
        "document": run.model_dump_json(),
    }


class FirestoreStore:
    def __init__(self, client: firestore.AsyncClient) -> None:
        self.client = client
        self._runs = client.collection(RUNS)
        self._keys = client.collection(KEYS)

    async def create(
        self, run: Run, *, idempotency_key: str, request_hash: str, max_active: int
    ) -> tuple[Run, bool]:
        # Hashed because a document id cannot hold every character a key can.
        digest = hashlib.sha256(f"{run.owner}\0{idempotency_key}".encode()).hexdigest()
        key_ref = self._keys.document(digest)
        active_runs = (
            self._runs.where(filter=FieldFilter("owner", "==", run.owner))
            .where(filter=FieldFilter("active", "==", True))
            .limit(max_active)
        )

        @firestore.async_transactional  # type: ignore[untyped-decorator]
        async def attempt(transaction: firestore.AsyncTransaction) -> tuple[Run, bool]:
            key = await key_ref.get(transaction=transaction)
            if key.exists:
                if key.get("request_hash") != request_hash:
                    raise IdempotencyConflict(idempotency_key)
                existing = await self._runs.document(key.get("run_id")).get(transaction=transaction)
                return _parse(existing), False
            active = [snap async for snap in active_runs.stream(transaction=transaction)]
            if len(active) >= max_active:
                raise TooManyActiveRuns(run.owner)
            transaction.create(
                key_ref,
                {"run_id": run.id, "request_hash": request_hash, "created_at": run.created_at},
            )
            transaction.create(self._runs.document(run.id), _fields(run))
            return run, True

        async with asyncio.timeout(CREATE_SECONDS):
            result: tuple[Run, bool] = await attempt(
                self.client.transaction(max_attempts=MAX_ATTEMPTS)
            )
        return result

    async def get(self, run_id: str) -> Run:
        return _parse(await self._runs.document(run_id).get(timeout=CALL_SECONDS))

    async def mutate(self, run_id: str, change: Callable[[Run], Run]) -> Run:
        return await _check_and_set(
            self.client, self._runs.document(run_id), _parse, _fields, change
        )

    async def list_active(self) -> list[str]:
        query = self._runs.where(filter=FieldFilter("active", "==", True)).select([])
        return [snap.id async for snap in query.stream(timeout=CALL_SECONDS)]


class FirestoreArtifacts:
    """Write-once documents. Briefs are a few kilobytes and the limit is 1 MiB."""

    def __init__(self, client: firestore.AsyncClient) -> None:
        self._artifacts = client.collection(ARTIFACTS)

    async def put(self, key: str, data: bytes) -> ArtifactRef:
        ref = ArtifactRef(key=key, sha256=hashlib.sha256(data).hexdigest())
        document = self._artifacts.document(_document_id(key))
        try:
            await document.create(
                {"data": data, "sha256": ref.sha256, "created_at": firestore.SERVER_TIMESTAMP},
                timeout=CALL_SECONDS,
            )
        except AlreadyExists:
            # The client may retry a write whose reply was lost. Same bytes means it worked.
            if (await document.get(timeout=CALL_SECONDS)).get("sha256") != ref.sha256:
                raise FileExistsError(key) from None
        return ref

    async def get(self, ref: ArtifactRef) -> bytes:
        snap = await self._artifacts.document(_document_id(ref.key)).get(timeout=CALL_SECONDS)
        if not snap.exists:
            raise NotFound(ref.key)
        return bytes(snap.get("data"))


class FirestoreDemo:
    """Demo counters, one document per day, and the off switch."""

    def __init__(self, client: firestore.AsyncClient) -> None:
        self._client = client
        self._days = client.collection(DEMO_DAYS)
        self._switch = client.collection(DEMO_SETTINGS).document("switch")

    async def change_day(self, day: date, change: Callable[[Day], Day]) -> Day:
        # Firestore deletes the document after this, so visitor hashes do not pile up.
        expires = datetime.combine(day, time(), UTC) + timedelta(days=2)

        def parse(snap: Any) -> Day:
            return Day.model_validate_json(snap.get("document")) if snap.exists else Day()

        def fields(value: Day) -> dict[str, Any]:
            return {"document": value.model_dump_json(), "expires_at": expires}

        ref = self._days.document(day.isoformat())
        return await _check_and_set(self._client, ref, parse, fields, change)

    async def is_open(self) -> bool:
        snap = await self._switch.get(timeout=CALL_SECONDS)
        return bool(snap.get("open")) if snap.exists else True

    async def set_open(self, value: bool) -> None:
        await self._switch.set({"open": value}, timeout=CALL_SECONDS)


def _document_id(key: str) -> str:
    return key.replace("/", "~")


def _parse(snap: Any) -> Run:
    if not snap.exists:
        raise NotFound(snap.id)
    return Run.model_validate_json(snap.get("document"))
