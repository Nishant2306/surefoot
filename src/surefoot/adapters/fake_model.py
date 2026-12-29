"""A scripted model. Free, instant and repeatable, with failures on demand."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence

from pydantic import BaseModel

from ..ports import ModelRequest, ModelResponse
from ..snapshot import Citation, Snapshot
from ..state import StageId
from ..workflow.schemas import (
    Assignment,
    Brief,
    Claim,
    ClaimKind,
    Plan,
    SpecialistReport,
    Verdict,
)

Reply = BaseModel | str | Exception


class FakeModel:
    """Replies per stage, in order. The last reply repeats once the script runs out."""

    name = "fake"

    def __init__(self, script: Mapping[StageId, Sequence[Reply]], *, latency: float = 0) -> None:
        self._script = script
        self._latency = latency
        self._used: defaultdict[StageId, int] = defaultdict(int)
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        replies = self._script[request.stage]
        reply = replies[min(self._used[request.stage], len(replies) - 1)]
        self._used[request.stage] += 1
        await asyncio.sleep(self._latency)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else reply.model_dump_json()
        return ModelResponse(
            text=text,
            input_tokens=(len(request.system) + len(request.prompt)) // 4,
            output_tokens=len(text) // 4,
        )


def cite(snapshot: Snapshot, source_id: str, needle: str) -> Citation:
    """Cite the first line containing `needle`, so scripts survive fixture edits."""
    source = snapshot.source(source_id)
    if source is not None:
        for number, line in enumerate(source.lines, start=1):
            if needle in line:
                return Citation(source_id=source_id, start_line=number, end_line=number)
    raise ValueError(f"{needle!r} not found in {source_id}")


def invoice_export_script(snapshot: Snapshot) -> dict[StageId, list[Reply]]:
    """A good answer for every stage of the invoice-export fixture."""

    def fact(text: str, source_id: str, needle: str) -> Claim:
        return Claim(text=text, kind=ClaimKind.FACT, citations=(cite(snapshot, source_id, needle),))

    def proposal(text: str) -> Claim:
        return Claim(text=text, kind=ClaimKind.PROPOSAL)

    paginated = fact("List responses are paginated, 50 per page.", "S1", "fixed page size of 50")
    cents = fact("Amounts are stored in minor units, such as cents.", "S1", "minor unit")
    scoped = fact("Queries are already scoped to one customer.", "S3", "customer_id == customer_id")
    route = fact("The list endpoint accepts the filters to reuse.", "S2", "InvoiceFilter = Depends")
    isolation = fact("A test already covers customer isolation.", "S4", "def test_only_returns_own")
    question = "Should amounts be exported in cents or as decimals?"
    brief = Brief(
        summary="Add a CSV download that applies the active invoice filters to every page.",
        requirements=(paginated, cents, proposal("Export every matching invoice in one file.")),
        affected_components=(route, scoped, proposal("Add GET /invoices/export.")),
        test_plan=(isolation, proposal("Check that an export spans more than one page.")),
        open_questions=(question,),
    )
    return {
        StageId.PLAN: [
            Plan(
                requirements=Assignment(
                    questions=("What must the export contain?",), source_ids=("S1", "S4")
                ),
                repository=Assignment(
                    questions=("Which code handles listing?",), source_ids=("S2", "S3", "S4", "S5")
                ),
            )
        ],
        StageId.REQUIREMENTS: [
            SpecialistReport(findings=(paginated, cents), uncertainties=(question,))
        ],
        StageId.REPOSITORY: [SpecialistReport(findings=(route, scoped, isolation))],
        StageId.DRAFT: [brief],
        StageId.REVIEW: [Verdict(approved=True)],
        StageId.REVISE: [brief],
        StageId.FINAL_REVIEW: [Verdict(approved=True)],
    }
