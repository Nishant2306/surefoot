"""One set of rules for every store. The in-memory and Firestore versions must both pass."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio

from surefoot.adapters.memory import MemoryArtifacts, MemoryStore
from surefoot.ports import (
    ArtifactStore,
    IdempotencyConflict,
    NotFound,
    StateStore,
    TooManyActiveRuns,
)
from surefoot.state import ArtifactRef, Limits, Run, StageId
from surefoot.transitions import TransitionRejected, cancel, claim, new_run

NOW = datetime(2026, 1, 1, 12, 30, 15, 123456, tzinfo=UTC)

Stores = tuple[StateStore, ArtifactStore]

# One event loop for the whole file, as in a real server. Google's gRPC client can hang when
# a process keeps starting new loops, which is what a loop per test does.
pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest_asyncio.fixture(
    loop_scope="module",
    params=["memory", pytest.param("firestore", marks=pytest.mark.emulator)],
)
async def stores(request: pytest.FixtureRequest) -> AsyncIterator[Stores]:
    if request.param == "memory":
        yield MemoryStore(), MemoryArtifacts()
        return
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        # CI sets this, so that a broken emulator cannot turn into a silent skip.
        assert not os.environ.get("REQUIRE_EMULATOR"), "the Firestore emulator is not running"
        pytest.skip("FIRESTORE_EMULATOR_HOST is not set")
    from google.cloud import firestore

    from surefoot.adapters.firestore import FirestoreArtifacts, FirestoreStore

    # The emulator keeps projects apart, so each test starts empty.
    client = firestore.AsyncClient(project=f"test-{uuid.uuid4().hex[:12]}")
    yield FirestoreStore(client), FirestoreArtifacts(client)
    client.close()


def make_run(run_id: str, owner: str = "alice") -> Run:
    return new_run(
        run_id=run_id,
        owner=owner,
        snapshot_id="s",
        issue="Ünïcode ✓",
        model="m",
        limits=Limits(max_model_calls=100),
        now=NOW,
    )


async def create(store: StateStore, run: Run, **options: Any) -> tuple[Run, bool]:
    return await store.create(
        run, **{"idempotency_key": run.id, "request_hash": "h", "max_active": 2, **options}
    )


async def test_run_round_trips_exactly(stores: Stores) -> None:
    store, _ = stores
    run = make_run("r1")
    assert await create(store, run) == (run, True)
    assert await store.get("r1") == run


async def test_missing_run_is_not_found(stores: Stores) -> None:
    store, _ = stores
    with pytest.raises(NotFound):
        await store.get("nope")
    with pytest.raises(NotFound):
        await store.mutate("nope", lambda run: run)


async def test_key_returns_the_first_run_even_when_the_owner_is_at_the_limit(
    stores: Stores,
) -> None:
    store, _ = stores
    first, _ = await create(store, make_run("r1"), idempotency_key="k/1 ?", max_active=1)
    again = await create(store, make_run("r2"), idempotency_key="k/1 ?", max_active=1)
    assert again == (first, False)
    with pytest.raises(NotFound):
        await store.get("r2")


async def test_key_reuse_with_another_request_conflicts(stores: Stores) -> None:
    store, _ = stores
    await create(store, make_run("r1"), idempotency_key="k")
    with pytest.raises(IdempotencyConflict):
        await create(store, make_run("r2"), idempotency_key="k", request_hash="other")
    _, created = await create(store, make_run("r3", owner="bob"), idempotency_key="k")
    assert created


async def test_active_limit_is_per_owner_and_frees_up(stores: Stores) -> None:
    store, _ = stores
    await create(store, make_run("r1"))
    await create(store, make_run("r2"))
    with pytest.raises(TooManyActiveRuns):
        await create(store, make_run("r3"))
    await create(store, make_run("r4", owner="bob"))
    await store.mutate("r1", lambda run: cancel(run, now=NOW))
    assert (await create(store, make_run("r3")))[1]
    assert sorted(await store.list_active()) == ["r2", "r3", "r4"]


async def test_simultaneous_repeats_create_one_run(stores: Stores) -> None:
    store, _ = stores
    results = await asyncio.gather(
        *(create(store, make_run(f"r{n}"), idempotency_key="same") for n in range(5))
    )
    assert len({run.id for run, _ in results}) == 1
    assert [created for _, created in results].count(True) == 1


async def test_simultaneous_submits_cannot_pass_the_limit(stores: Stores) -> None:
    store, _ = stores
    results = await asyncio.gather(
        *(create(store, make_run(f"r{n}")) for n in range(5)), return_exceptions=True
    )
    refused = [r for r in results if isinstance(r, TooManyActiveRuns)]
    assert len(refused) == 3, results
    assert len(await store.list_active()) == 2


async def test_simultaneous_changes_are_never_lost(stores: Stores) -> None:
    store, _ = stores
    await create(store, make_run("r1"))

    def count(run: Run) -> Run:
        return run.model_copy(update={"model_calls": run.model_calls + 1})

    await asyncio.gather(*(store.mutate("r1", count) for _ in range(6)))
    assert (await store.get("r1")).model_calls == 6


async def test_only_one_of_many_workers_wins_a_claim(stores: Stores) -> None:
    store, _ = stores
    await create(store, make_run("r1"))
    results = await asyncio.gather(
        *(
            store.mutate(
                "r1",
                lambda run, token=f"t{n}": claim(  # type: ignore[misc]
                    run, StageId.PLAN, generation=1, token=token, now=NOW
                ),
            )
            for n in range(5)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(r, TransitionRejected) for r in results) == 4, results
    assert len((await store.get("r1")).stages[StageId.PLAN].attempts) == 1


async def test_rejected_change_writes_nothing(stores: Stores) -> None:
    store, _ = stores
    run, _ = await create(store, make_run("r1"))
    with pytest.raises(TransitionRejected):
        await store.mutate("r1", lambda r: claim(r, StageId.PLAN, generation=9, token="t", now=NOW))
    assert await store.get("r1") == run


async def test_artifacts_are_written_once(stores: Stores) -> None:
    _, artifacts = stores
    ref = await artifacts.put("runs/r1/plan/t.json", b"\x00one")
    assert await artifacts.get(ref) == b"\x00one"
    with pytest.raises(FileExistsError):
        await artifacts.put("runs/r1/plan/t.json", b"two")
    assert await artifacts.get(ref) == b"\x00one"
    with pytest.raises(NotFound):
        await artifacts.get(ArtifactRef(key="runs/r1/plan/other.json", sha256=""))
