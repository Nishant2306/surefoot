"""What visitors to the public demo may do, and how often.

Anyone can start a run, so the limits live here in code. A cloud budget only reacts later.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import StrEnum
from ipaddress import IPv6Address, ip_address
from typing import Protocol

from pydantic import Field

from .engine import Engine
from .ports import TooManyActiveRuns
from .snapshot import Snapshot
from .state import Frozen, Run, StageId
from .workflow.schemas import Brief

OWNER = "public-demo"

# Short enough that a visitor sees a dead worker replaced within seconds.
LEASE_SECONDS = 6
RUN_DEADLINE_SECONDS = 120


class DemoLimits(Frozen):
    runs_per_day: int = Field(default=40, ge=0)
    runs_per_visitor: int = Field(default=5, ge=0)
    # Gemini's free tier allows 15 calls a minute, and a run usually makes 5 or 6.
    runs_per_minute: int = Field(default=2, ge=0)


class Refusal(StrEnum):
    CLOSED = "closed"
    DAY_FULL = "day_full"
    VISITOR_FULL = "visitor_full"
    BUSY = "busy"


class Refused(Exception):
    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


class Start(Frozen):
    visitor: str
    at: datetime


class Day(Frozen):
    """One day of demo use. Visitors are kept as salted hashes, never as addresses."""

    salt: str = Field(default_factory=lambda: secrets.token_hex(16))
    starts: dict[str, Start] = Field(default_factory=dict)  # By hash of the request's key.

    def visitor(self, address: str) -> str:
        return _hash(self.salt, address)

    def used_by(self, address: str) -> int:
        visitor = self.visitor(address)
        return sum(start.visitor == visitor for start in self.starts.values())


class DemoStore(Protocol):
    async def change_day(self, day: date, change: Callable[[Day], Day]) -> Day:
        """Apply `change` atomically to a day, which starts out empty."""
        ...

    async def is_open(self) -> bool: ...

    async def set_open(self, value: bool) -> None: ...


def admit(day: Day, *, address: str, key: str, limits: DemoLimits, now: datetime) -> Day:
    """Count one start, or raise `Refused`. Repeating a request never counts twice."""
    if _hash(key) in day.starts:
        return day
    if len(day.starts) >= limits.runs_per_day:
        raise Refused(Refusal.DAY_FULL)
    if day.used_by(address) >= limits.runs_per_visitor:
        raise Refused(Refusal.VISITOR_FULL)
    recent = [s for s in day.starts.values() if s.at > now - timedelta(minutes=1)]
    if len(recent) >= limits.runs_per_minute:
        raise Refused(Refusal.BUSY)
    start = Start(visitor=day.visitor(address), at=now)
    return day.model_copy(update={"starts": {**day.starts, _hash(key): start}})


def give_back(day: Day, *, key: str) -> Day:
    kept = {k: v for k, v in day.starts.items() if k != _hash(key)}
    return day.model_copy(update={"starts": kept})


def visitor_address(forwarded_for: str, peer: str) -> str:
    """Who to count a request against.

    Only the last forwarded address counts: Google adds that one, and a caller can invent
    the rest. One IPv6 customer owns a whole /64 block, so the block is what we count.
    """
    text = forwarded_for.rsplit(",", 1)[-1].strip() or peer
    try:
        address = ip_address(text)
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address):
        return str(address.ipv4_mapped or address.exploded[:19])
    return str(address)


class DemoStatus(Frozen):
    open: bool
    runs_left_today: int
    runs_left_for_you: int


@dataclass
class Demo:
    engine: Engine
    store: DemoStore
    snapshot_id: str
    limits: DemoLimits = field(default_factory=DemoLimits)

    def __post_init__(self) -> None:
        usual = self.engine.limits
        shorter = {
            "lease_seconds": min(usual.lease_seconds, LEASE_SECONDS),
            "run_deadline_seconds": min(usual.run_deadline_seconds, RUN_DEADLINE_SECONDS),
        }
        self.engine = replace(self.engine, limits=usual.model_copy(update=shorter))

    @property
    def snapshot(self) -> Snapshot:
        return self.engine.load_snapshot(self.snapshot_id)

    async def status(self, address: str) -> DemoStatus:
        day = await self.store.change_day(self._today(), lambda d: d)
        left = max(0, self.limits.runs_per_day - len(day.starts))
        return DemoStatus(
            open=await self.store.is_open(),
            runs_left_today=left,
            runs_left_for_you=max(
                0, min(left, self.limits.runs_per_visitor - day.used_by(address))
            ),
        )

    async def start(self, *, address: str, key: str) -> Run:
        if not await self.store.is_open():
            raise Refused(Refusal.CLOSED)
        now = self.engine.clock.now()
        today = now.date()
        await self.store.change_day(
            today, lambda d: admit(d, address=address, key=key, limits=self.limits, now=now)
        )
        try:
            run, _ = await self.engine.submit(
                owner=OWNER, snapshot_id=self.snapshot_id, idempotency_key=key
            )
        except TooManyActiveRuns:
            await self.store.change_day(today, lambda d: give_back(d, key=key))
            raise Refused(Refusal.BUSY) from None
        return run

    async def get(self, run_id: str) -> Run:
        return await self.engine.get_run(owner=OWNER, run_id=run_id)

    async def kill(self, run_id: str, stage: StageId) -> Run:
        return await self.engine.request_kill(owner=OWNER, run_id=run_id, stage=stage)

    async def brief(self, run_id: str) -> tuple[Brief, Snapshot, bool]:
        return await self.engine.get_brief(owner=OWNER, run_id=run_id)

    def _today(self) -> date:
        return self.engine.clock.now().date()


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()
