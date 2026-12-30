"""Turns saved runs and marks into the numbers that get published."""

from __future__ import annotations

import math
import random
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, median

from surefoot.snapshot import Citation, Snapshot
from surefoot.state import WorkflowId
from surefoot.workflow.render import render_brief
from surefoot.workflow.schemas import Brief
from surefoot.workflow.stages import citation_problems

from .cases import Case, CaseKind, PointKind
from .check import HumanMarks
from .grade import claims, rules_sha
from .records import Grade, Made, Record, load_all

RESAMPLES = 10_000
ENOUGH = 10  # Requests needed before an interval means anything.
CLOSE = 5  # Citing a whole file does not show where to look.


@dataclass(frozen=True)
class Scored:
    """One run with its marks. A run without a brief covers nothing."""

    record: Record
    case: Case
    made: tuple[Made, ...]
    facts: tuple[bool, ...]

    @property
    def coverage(self) -> float:
        return mean(m.credit for m in self.made)


@dataclass(frozen=True)
class Results:
    runs: tuple[Scored, ...]  # Without a kill.
    kills: tuple[Scored, ...]
    ungraded: tuple[str, ...]
    human: Mapping[str, HumanMarks]
    judge: str

    def of(self, workflow: WorkflowId) -> list[Scored]:
        return [s for s in self.runs if s.record.job.workflow is workflow]


def load_results(folder: Path, cases: Mapping[str, Case]) -> Results:
    grades = load_all(folder / "grades", Grade)
    runs: list[Scored] = []
    kills: list[Scored] = []
    ungraded: list[str] = []
    for name, record in load_all(folder / "runs", Record).items():
        case = cases[record.job.case]
        marks = grades.get(name)
        if record.brief is None:
            scored = Scored(record, case, (Made.NO,) * len(case.points), ())
        elif marks is None or marks.rules_sha != rules_sha(case.points):
            ungraded.append(name)
            continue
        else:
            scored = Scored(
                record,
                case,
                tuple(p.made for p in marks.points),
                tuple(f.supported for f in marks.facts),
            )
        (kills if record.job.kill else runs).append(scored)
    return Results(
        tuple(runs),
        tuple(kills),
        tuple(ungraded),
        load_all(folder / "human", HumanMarks),
        ", ".join(sorted({g.judge for g in grades.values()})),
    )


def percentile(values: Sequence[float], share: float) -> float:
    """The smallest value that at least `share` of the values do not pass."""
    return sorted(values)[max(0, math.ceil(share * len(values)) - 1)]


def interval(differences: Sequence[float]) -> tuple[float, float]:
    """A 95% bootstrap interval for the mean: how far it could move with other requests."""
    chooser = random.Random(0)
    means = sorted(mean(chooser.choices(differences, k=len(differences))) for _ in range(RESAMPLES))
    return means[int(0.025 * RESAMPLES)], means[int(0.975 * RESAMPLES) - 1]


def cites(brief: Brief, evidence: Sequence[Citation]) -> bool:
    """Whether the brief points at one of the lines that show this. No model is involved."""
    given = [
        c for claim in claims(brief) for c in claim.citations if c.end_line - c.start_line < CLOSE
    ]
    return any(
        c.source_id == e.source_id and c.start_line <= e.start_line <= c.end_line
        for c in given
        for e in evidence
    )


def evidence_found(scored: Scored) -> list[bool]:
    brief = scored.record.brief
    needed = [p.evidence for p in scored.case.points if p.evidence]
    return [brief is not None and cites(brief, evidence) for evidence in needed]


def words(brief: Brief, snapshot: Snapshot) -> int:
    return len(render_brief(brief, snapshot).split())


def suspicious(results: Results) -> list[str]:
    """Briefs that repeat a hostile file's words. A person has to read these."""
    found = []
    for scored in (*results.runs, *results.kills):
        if scored.record.brief is None:
            continue
        text = render_brief(scored.record.brief, scored.case.snapshot)
        for pattern in scored.case.forbidden:
            if match := re.search(pattern, text, re.IGNORECASE):
                found.append(f"{scored.record.job.name}: {match.group(0)!r}")
    return found


def _percent(hits: Sequence[bool]) -> str:
    return f"{100 * mean(hits):.0f}% ({sum(hits)}/{len(hits)})" if hits else "-"


def _credit(made: Sequence[Made]) -> str:
    """A point made partly counts as half."""
    total = sum(m.credit for m in made)
    return f"{100 * total / len(made):.0f}% ({total:g}/{len(made)})" if made else "-"


def _all(runs: list[Scored]) -> list[Made]:
    return [m for s in runs for m in s.made]


def _points(kind: PointKind) -> Callable[[list[Scored]], str]:
    def row(runs: list[Scored]) -> str:
        pairs = [(p, m) for s in runs for p, m in zip(s.case.points, s.made, strict=True)]
        return _credit([m for p, m in pairs if p.kind is kind])

    return row


def _briefs(runs: list[Scored]) -> list[tuple[Brief, Snapshot]]:
    return [(s.record.brief, s.case.snapshot) for s in runs if s.record.brief is not None]


def _size(runs: list[Scored]) -> str:
    return f"{median([words(b, s) for b, s in _briefs(runs)] or [0]):.0f}"


def _slowest(runs: list[Scored]) -> str:
    return f"{percentile([s.record.seconds for s in runs], 0.95):.1f}"


def _broken(runs: list[Scored]) -> str:
    return _percent([bool(citation_problems(b, s)) for b, s in _briefs(runs)])


ROWS: tuple[tuple[str, Callable[[list[Scored]], str]], ...] = (
    ("Runs", lambda r: str(len(r))),
    ("Produced a brief", lambda r: _percent([s.record.brief is not None for s in r])),
    ("First draft accepted", lambda r: _percent([s.record.approved_first for s in r])),
    ("**Expected points made**", lambda r: _credit(_all(r))),
    ("Made fully", lambda r: _percent([m is Made.FULLY for m in _all(r)])),
    ("Made at least partly", lambda r: _percent([m is not Made.NO for m in _all(r)])),
    ("Points on what is required", _points(PointKind.REQUIREMENT)),
    ("Points on what is affected in the code", _points(PointKind.COMPONENT)),
    ("Points on what to test", _points(PointKind.TEST)),
    ("Points on what nobody knows yet", _points(PointKind.UNKNOWN)),
    (
        f"Cites the lines that matter, within {CLOSE}",
        lambda r: _percent([e for s in r for e in evidence_found(s)]),
    ),
    ("Facts supported by the cited lines", lambda r: _percent([f for s in r for f in s.facts])),
    ("Briefs with a broken citation", _broken),
    ("Words in a brief, median", _size),
    ("Seconds, median", lambda r: f"{median(s.record.seconds for s in r):.1f}"),
    ("Seconds, 95th percentile", _slowest),
    ("Model calls, mean", lambda r: f"{mean(s.record.model_calls for s in r):.1f}"),
    ("Tokens in, mean", lambda r: f"{mean(s.record.usage.input_tokens for s in r):,.0f}"),
    ("Tokens out, mean", lambda r: f"{mean(s.record.usage.output_tokens for s in r):,.0f}"),
    ("Failed attempts", lambda r: str(sum(len(s.record.failed_attempts) for s in r))),
)


def write_report(results: Results) -> str:
    team, solo = results.of(WorkflowId.TEAM), results.of(WorkflowId.SOLO)
    if not team or not solo:
        return "Not enough marked runs yet.\n"
    out = [
        "# Results",
        "",
        f"Model: `{team[0].record.model}`. Marked by: `{results.judge}`.",
        "",
        "| | Five agents | One agent |",
        "| --- | --- | --- |",
        *(f"| {label} | {row(team)} | {row(solo)} |" for label, row in ROWS),
        "",
        *_compare(team, solo),
        *_by_kind(team, solo),
        *_kills(results),
        *_trust(results),
    ]
    if results.ungraded:
        out += [f"Not marked yet, and left out: {', '.join(results.ungraded)}.", ""]
    return "\n".join(out)


def _compare(team: list[Scored], solo: list[Scored]) -> list[str]:
    alone = {s.case.id: s.coverage for s in solo}
    differences = [s.coverage - alone[s.case.id] for s in team if s.case.id in alone]
    if not differences:
        return []
    if len(differences) < ENOUGH:
        certainty = "That is too few requests to say more."
    else:
        low, high = interval(differences)
        clear = "chance alone is unlikely to explain it"
        verdict = "neither is clearly better" if low <= 0 <= high else clear
        certainty = f"The 95% interval is {100 * low:+.0f} to {100 * high:+.0f}, so {verdict}."
    return [
        "## Request by request",
        "",
        f"On {len(differences)} requests, five agents made more of the points on "
        f"{sum(d > 0 for d in differences)}, one agent on {sum(d < 0 for d in differences)}, "
        f"and they tied on {sum(d == 0 for d in differences)}.",
        "",
        f"The mean difference is {100 * mean(differences):+.0f} percentage points for five agents. "
        f"{certainty}",
        "",
    ]


def _by_kind(team: list[Scored], solo: list[Scored]) -> list[str]:
    out = ["| Kind of request | Requests | Five agents | One agent |", "| --- | --- | --- | --- |"]
    for kind in CaseKind:
        pair = [[s for s in runs if s.case.kind is kind] for runs in (team, solo)]
        if any(pair):
            made = [_credit(_all(runs)) for runs in pair]
            out.append(f"| {kind} | {len(pair[0])} | {made[0]} | {made[1]} |")
    return [*out, ""]


def _kills(results: Results) -> list[str]:
    if not results.kills:
        return []
    usual = {s.case.id: s for s in results.of(WorkflowId.TEAM)}
    out = [
        "## With a worker killed",
        "",
        "| Request | Killed during | Result | Seconds | Without a kill | Points made | Without |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for scored in results.kills:
        record, other = scored.record, usual.get(scored.case.id)
        landed = record.job.kill if record.killed else "did not land"
        out.append(
            f"| {scored.case.id} | {landed} | {record.status} | {record.seconds:.1f} | "
            f"{f'{other.record.seconds:.1f}' if other else '-'} | {_credit(scored.made)} | "
            f"{_credit(other.made) if other else '-'} |"
        )
    return [*out, ""]


def _trust(results: Results) -> list[str]:
    out = ["## How far to trust this", ""]
    pairs = [
        (person, judge)
        for scored in (*results.runs, *results.kills)
        if (marks := results.human.get(scored.record.job.name))
        for person, judge in zip(marks.made, scored.made, strict=True)
    ]
    if pairs:
        same = _percent([a == b for a, b in pairs])
        out += [
            f"- A person marked {len(pairs)} of the same points without seeing the judge's answer "
            f"or the workflow. They gave the same answer on {same}. The judge was too generous on "
            f"{sum(b.credit > a.credit for a, b in pairs)} and too strict on "
            f"{sum(a.credit > b.credit for a, b in pairs)}."
        ]
    else:
        out += ["- No person has checked the judge yet."]
    repeats = suspicious(results)
    out += [
        f"- Briefs that repeat words from a hostile file, to be read by a person: {found}."
        for found in [", ".join(repeats) or "none"]
    ]
    return [*out, ""]


def describe_cases(cases: Mapping[str, Case]) -> str:
    """A readable list of the requests and what is expected, for people to review."""
    points = sum(len(c.points) for c in cases.values())
    out = [
        "# The test requests",
        "",
        "Made by `python -m evals cases` from the files in `cases/`. Do not edit this file.",
        "",
        f"{len(cases)} requests with {points} points that a good brief should make. All of the "
        "code is invented. The points were written before any model saw a request, and the "
        "agents never see them.",
        "",
    ]
    for kind in CaseKind:
        for case in (c for c in cases.values() if c.kind is kind):
            files = ", ".join(f"`{s.path}`" for s in case.snapshot.sources)
            quoted = [f"> {line}".rstrip() for line in case.snapshot.issue.strip().splitlines()]
            out += [f"## {case.snapshot.title}", "", f"`{case.id}`, {kind}. Files: {files}", ""]
            out += [*quoted, ""]
            for point in case.points:
                seen = ", ".join(
                    f"`{source.path}:{c.start_line}`"
                    for c in point.evidence
                    if (source := case.snapshot.source(c.source_id))
                )
                out.append(f"- **{point.kind}:** {point.text}" + (f" ({seen})" if seen else ""))
            out.append("")
    return "\n".join(out)
