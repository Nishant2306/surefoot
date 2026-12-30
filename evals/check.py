"""A person marks a sample of the briefs, to see how far the model judge can be trusted."""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from pathlib import Path

from surefoot.state import Frozen
from surefoot.workflow.render import render_brief

from .cases import Case, PointKind
from .records import Made, Record, load_all, save


class HumanMarks(Frozen):
    made: tuple[Made, ...]


# The judge's instructions were corrected on these, so agreement on them proves little.
TRIAL = frozenset({"admin-audit-log", "archive-projects"})


def sample(records: Mapping[str, Record], size: int) -> list[str]:
    """The same number of briefs from each workflow, each for another request, mixed up."""
    chooser = random.Random("surefoot")
    ready = {n: r for n, r in records.items() if r.brief is not None and r.job.kill is None}
    cases = sorted({r.job.case for r in ready.values()} - TRIAL)
    chooser.shuffle(cases)
    chosen: list[str] = []
    for number, case in enumerate(cases):
        names = sorted(n for n, r in ready.items() if r.job.case == case)
        chosen.append(names[number % len(names)])
    return chosen[:size]


def check(
    runs: Path,
    folder: Path,
    cases: Mapping[str, Case],
    size: int,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> None:
    """Show each brief without its workflow and ask about each point. Saves after each brief."""
    records = load_all(runs, Record)
    done = load_all(folder, HumanMarks)
    names = sample(records, size)
    for number, name in enumerate(names, start=1):
        if name in done:
            continue
        record = records[name]
        case = cases[record.job.case]
        assert record.brief is not None
        say(f"\n{'=' * 80}\nBrief {number} of {len(names)}\n")
        say(render_brief(record.brief, case.snapshot))
        say("Does the brief make each point?")
        say("y: fully, in any words. p: the main idea, but an important part is missing. n: no.\n")
        made = []
        for point in case.points:
            note = "Says it is unknown, or asks: " if point.kind is PointKind.UNKNOWN else ""
            made.append(_answer(f"{note}{point.text} [y/p/n] ", ask))
        save(folder, name, HumanMarks(made=tuple(made)))
    say("All done. Thank you.")


def _answer(question: str, ask: Callable[[str], str]) -> Made:
    answers = {"y": Made.FULLY, "p": Made.PARTLY, "n": Made.NO}
    while (answer := ask(question).strip().lower()) not in answers:
        pass
    return answers[answer]
