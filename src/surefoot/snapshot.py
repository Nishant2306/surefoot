"""Frozen repository snapshots, and checks that citations point at real lines."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from importlib.resources import files
from importlib.resources.abc import Traversable

from pydantic import Field

from .ports import NotFound
from .state import Frozen


class Citation(Frozen):
    source_id: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class Source(Frozen):
    id: str
    path: str
    kind: str
    lines: tuple[str, ...]


class Snapshot(Frozen):
    id: str
    title: str
    issue: str
    sources: tuple[Source, ...]
    sha256: str

    def source(self, source_id: str) -> Source | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def citation_problem(self, citation: Citation) -> str | None:
        """Explain why a citation does not resolve, or return None if it does."""
        source = self.source(citation.source_id)
        if source is None:
            return f"unknown source {citation.source_id}"
        if not citation.start_line <= citation.end_line <= len(source.lines):
            return (
                f"{citation.source_id} has {len(source.lines)} lines, "
                f"not {citation.start_line}-{citation.end_line}"
            )
        return None


def load_snapshot(snapshot_id: str) -> Snapshot:
    root = files("surefoot") / "fixtures"
    # Compare against the directory listing: the id comes from a caller, so it must
    # never be joined onto a path before it is known to be a fixture name.
    folder = next((d for d in root.iterdir() if d.is_dir() and d.name == snapshot_id), None)
    if folder is None:
        raise NotFound(snapshot_id)
    return _read(folder)


def _read(folder: Traversable) -> Snapshot:
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    issue = (folder / "issue.md").read_text("utf-8")
    sources = []
    for entry in manifest["sources"]:
        text = folder.joinpath("files", *entry["path"].split("/")).read_text("utf-8")
        sources.append(Source(**entry, lines=tuple(text.splitlines())))
    return freeze(manifest["id"], manifest["title"], issue, sources)


def freeze(snapshot_id: str, title: str, issue: str, sources: Iterable[Source]) -> Snapshot:
    """Build a snapshot with a fingerprint of everything an agent will read."""
    sources = tuple(sources)
    digest = hashlib.sha256(issue.encode())
    for source in sources:
        text = "\n".join(source.lines)
        digest.update(f"\0{source.id}\0{source.path}\0{text}".encode())
    return Snapshot(
        id=snapshot_id, title=title, issue=issue, sources=sources, sha256=digest.hexdigest()
    )
