"""A free stand-in that can answer for any request, to test the evaluation itself."""

from __future__ import annotations

import re

from pydantic import BaseModel

from surefoot.ports import ModelRequest, ModelResponse
from surefoot.snapshot import Citation
from surefoot.workflow.schemas import (
    Assignment,
    Brief,
    Claim,
    ClaimKind,
    Plan,
    SpecialistReport,
    Verdict,
)

from .grade import FactMark, Marks, PointMark
from .records import Made

SUMMARY = "A scripted answer that is the same for every request."
ANSWERS = (Made.NO, Made.FULLY, Made.PARTLY)


class ScriptedModel:
    name = "fake"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        reply = _reply(request)
        return ModelResponse(
            text=reply.model_dump_json(), input_tokens=len(request.prompt) // 4, output_tokens=100
        )


def _reply(request: ModelRequest) -> BaseModel:
    first = Citation(source_id="S1", start_line=1, end_line=1)
    fact = Claim(text="The first file has a first line.", kind=ClaimKind.FACT, citations=(first,))
    if request.output_schema is Plan:
        ids = tuple(re.findall(r"^(S\d+): ", request.prompt, re.MULTILINE))
        assignment = Assignment(questions=("What is there?",), source_ids=ids)
        return Plan(requirements=assignment, repository=assignment)
    if request.output_schema is SpecialistReport:
        return SpecialistReport(findings=(fact,))
    if request.output_schema is Brief:
        return Brief(
            summary=SUMMARY, requirements=(fact,), affected_components=(fact,), test_plan=(fact,)
        )
    if request.output_schema is Verdict:
        return Verdict(approved=True)
    numbers = [int(n) for n in re.findall(r"^(\d+)\. ", request.prompt, re.MULTILINE)]
    if request.output_schema is Marks[FactMark]:
        return Marks[FactMark](marks=tuple(FactMark(number=n, supported=True) for n in numbers))
    return Marks[PointMark](
        marks=tuple(PointMark(number=n, made=ANSWERS[n % 3], quotes=(SUMMARY,)) for n in numbers)
    )
