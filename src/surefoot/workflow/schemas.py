"""What each agent must return. Output that does not match is rejected, not repaired."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from ..snapshot import Citation
from ..state import Frozen


class Assignment(Frozen):
    questions: tuple[str, ...] = Field(min_length=1, max_length=8)
    source_ids: tuple[str, ...] = Field(min_length=1)


class Plan(Frozen):
    requirements: Assignment
    repository: Assignment


class ClaimKind(StrEnum):
    FACT = "fact"
    PROPOSAL = "proposal"


class Claim(Frozen):
    """A fact about the repository needs a citation. A proposed change does not."""

    text: str = Field(min_length=1)
    kind: ClaimKind
    citations: tuple[Citation, ...] = ()


class SpecialistReport(Frozen):
    findings: tuple[Claim, ...]
    uncertainties: tuple[str, ...] = ()


class Brief(Frozen):
    summary: str = Field(min_length=1)
    requirements: tuple[Claim, ...] = Field(min_length=1)
    affected_components: tuple[Claim, ...] = Field(min_length=1)
    test_plan: tuple[Claim, ...] = Field(min_length=1)
    open_questions: tuple[str, ...] = ()


class Verdict(Frozen):
    """What the reviewing model says."""

    approved: bool
    issues: tuple[str, ...] = ()


class Review(Frozen):
    """The model's verdict combined with the citation checks done in code."""

    approved: bool
    issues: tuple[str, ...] = ()
    citation_problems: tuple[str, ...] = ()
