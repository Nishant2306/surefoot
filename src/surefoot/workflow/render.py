"""Turn snapshots and briefs into text."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ..snapshot import Snapshot, Source
from .schemas import Brief, Claim, ClaimKind

_TAG = re.compile(r"<(?=\s*/?\s*(?:source|issue)\b)", re.IGNORECASE)


def untrusted(text: str) -> str:
    """Stop repository text from closing the tag that marks it as untrusted."""
    return _TAG.sub("&lt;", text)


def render_source(source: Source) -> str:
    body = "\n".join(f"{n}| {untrusted(line)}" for n, line in enumerate(source.lines, start=1))
    return f'<source id="{source.id}" path="{source.path}">\n{body}\n</source>'


def render_issue(issue: str) -> str:
    return f"<issue>\n{untrusted(issue)}\n</issue>"


def render_brief(brief: Brief, snapshot: Snapshot, *, draft: bool = False) -> str:
    def section(title: str, claims: Iterable[Claim]) -> list[str]:
        return [f"## {title}", "", *(f"- {_claim(c, snapshot)}" for c in claims), ""]

    out = [f"# {snapshot.title}", ""]
    if draft:
        out += ["> **Draft.** Review found problems that one revision did not fix.", ""]
    out += [brief.summary, ""]
    out += section("Requirements", brief.requirements)
    out += section("Affected components", brief.affected_components)
    out += section("Test plan", brief.test_plan)
    if brief.open_questions:
        out += ["## Open questions", "", *(f"- {q}" for q in brief.open_questions), ""]
    return "\n".join(out)


def _claim(claim: Claim, snapshot: Snapshot) -> str:
    text = f"**Proposal:** {claim.text}" if claim.kind is ClaimKind.PROPOSAL else claim.text
    cited = []
    for c in claim.citations:
        source = snapshot.source(c.source_id)
        path = source.path if source else c.source_id
        span = f"{c.start_line}" if c.start_line == c.end_line else f"{c.start_line}-{c.end_line}"
        cited.append(f"`{path}:{span}`")
    return f"{text} ({', '.join(cited)})" if cited else text
