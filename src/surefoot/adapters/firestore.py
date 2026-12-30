"""Runs and artifacts in Firestore.

A run is one document. It is stored as JSON, next to the few fields that are queried.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
from collections.abc import Callable
from typing import Any

from google.api_core.exceptions import Aborted, AlreadyExists, FailedPrecondition
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from ..ports import IdempotencyConflict, NotFound, TooManyActiveRuns
from ..state import ArtifactRef, Run

RUNS = "runs"
KEYS = "idempotency_keys"
ARTIFACTS = "artifacts"

MAX_ATTEMPTS = 20

# A call that hangs must not hold a worker: past this, fail and let recovery take over.
CALL_SECONDS = 10
CREATE_SECONDS = 30


class Contention(Exception):
    """Other writers kept winning. Whoever called can safely try again."""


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
        self._client = client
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
                self._client.transaction(max_attempts=MAX_ATTEMPTS)
            )
        return result

    async def get(self, run_id: str) -> Run:
        return _parse(await self._runs.document(run_id).get(timeout=CALL_SECONDS))

    async def mutate(self, run_id: str, change: Callable[[Run], Run]) -> Run:
        # Check-and-set instead of a transaction, so that tests on the emulator mean something.
        # Real Firestore handles both about equally fast, but on the emulator transactions on
        # one document block each other for seconds, which is long enough to lose a lease.
        ref = self._runs.document(run_id)
        for attempt in range(MAX_ATTEMPTS):
            snap = await ref.get(timeout=CALL_SECONDS)
            before = _parse(snap)
            after = change(before)
            if after == before:
                return before
            unchanged = self._client.write_option(last_update_time=snap.update_time)
            try:
                await ref.update(_fields(after), option=unchanged, timeout=CALL_SECONDS)
                return after
            except (FailedPrecondition, Aborted):
                await asyncio.sleep(random.uniform(0, 0.02 * 2 ** min(attempt, 5)))
        raise Contention(run_id)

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


def _document_id(key: str) -> str:
    return key.replace("/", "~")


def _parse(snap: Any) -> Run:
    if not snap.exists:
        raise NotFound(snap.id)
    return Run.model_validate_json(snap.get("document"))
