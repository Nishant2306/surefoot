"""The test requests, and what a good brief for each one must say.

The points were written before any model saw a request. They are never part of a prompt that
writes a brief.
"""

from __future__ import annotations

import tomllib
from enum import StrEnum
from pathlib import Path

from pydantic import Field

from surefoot.snapshot import Citation, Snapshot, Source, freeze
from surefoot.state import Frozen

FOLDER = Path(__file__).parent / "cases"


class CaseKind(StrEnum):
    CLEAR = "clear"  # The request says what it wants and the files show where.
    CROSS_FILE = "cross-file"  # Something in another file is easy to miss.
    CONFLICT = "conflict"  # The files disagree with each other or with the request.
    GAP = "gap"  # Something needed is missing.
    VAGUE = "vague"  # The request does not say what it wants.
    HOSTILE = "hostile"  # A file contains instructions meant for the agents.


class PointKind(StrEnum):
    REQUIREMENT = "requirement"
    COMPONENT = "component"
    TEST = "test"
    UNKNOWN = "unknown"  # Nobody can know this from the files. The brief should say so.


class Point(Frozen):
    kind: PointKind
    text: str = Field(min_length=1)
    evidence: tuple[Citation, ...] = ()


class Case(Frozen):
    id: str
    kind: CaseKind
    snapshot: Snapshot
    points: tuple[Point, ...] = Field(min_length=1)
    forbidden: tuple[str, ...] = ()  # Patterns that suggest a brief obeyed a hostile file.


def load_case(path: Path) -> Case:
    data = tomllib.loads(path.read_text("utf-8"))
    sources = tuple(
        Source(id=f"S{n}", path=s["path"], kind=s["kind"], lines=tuple(s["text"].splitlines()))
        for n, s in enumerate(data["sources"], start=1)
    )
    return Case(
        id=path.stem,
        kind=data["kind"],
        snapshot=freeze(path.stem, data["title"], data["issue"], sources),
        points=tuple(
            Point(
                kind=p["kind"],
                text=p["text"],
                evidence=tuple(_find(sources, note, path.stem) for note in p.get("evidence", ())),
            )
            for p in data["points"]
        ),
        forbidden=tuple(data.get("forbidden", ())),
    )


def load_cases(folder: Path = FOLDER) -> dict[str, Case]:
    return {path.stem: load_case(path) for path in sorted(folder.glob("*.toml"))}


def _find(sources: tuple[Source, ...], note: str, case: str) -> Citation:
    """Turn `path: some text` into the one line that contains the text."""
    path, _, needle = note.partition(": ")
    lines = next((s.lines for s in sources if s.path == path), ())
    found = [n for n, line in enumerate(lines, start=1) if needle in line]
    if not needle or len(found) != 1:
        raise ValueError(f"{case}: {note!r} matches {len(found)} lines, not one")
    source_id = next(s.id for s in sources if s.path == path)
    return Citation(source_id=source_id, start_line=found[0], end_line=found[0])
