"""RequirementAnalysis (LLD section 5, FR-REQ-2): the only shape the Requirement agent may return."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Seniority = Literal["junior", "mid", "senior", "lead", "architect", "manager"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Skill(Strict):
    name: str = Field(min_length=1, max_length=60)
    evidence: str = Field(default="", max_length=200, description="Short quote from the JD that requires it")


class Constraints(Strict):
    min_experience_years: float | None = Field(default=None, ge=0, le=50)
    max_experience_years: float | None = Field(default=None, ge=0, le=50)
    locations: list[str] = Field(default_factory=list, max_length=10)
    work_mode: Literal["onsite", "hybrid", "remote"] | None = None
    budget_max_lpa: float | None = Field(default=None, gt=0, le=1000)
    notice_max_days: int | None = Field(default=None, ge=0, le=180)


class Question(Strict):
    id: str = Field(pattern=r"^q[1-5]$")
    text: str = Field(min_length=5, max_length=300)


class RequirementAnalysis(Strict):
    role_title: str = Field(default="", max_length=120)
    must_have: list[Skill] = Field(min_length=1, max_length=15)
    nice_to_have: list[Skill] = Field(default_factory=list, max_length=15)
    seniority: Seniority
    constraints: Constraints = Field(default_factory=Constraints)
    ambiguities: list[str] = Field(default_factory=list, max_length=10)
    questions: list[Question] = Field(default_factory=list, max_length=5)
    confidence: float = Field(ge=0, le=1)


class RecruiterConstraints(Strict):
    """What the recruiter entered in TalentScout (TS-E1-01). These always win over the JD (BR-2)."""

    min_experience_years: float | None = Field(default=None, ge=0, le=50)
    max_experience_years: float | None = Field(default=None, ge=0, le=50)
    locations: list[str] | None = None
    work_mode: Literal["onsite", "hybrid", "remote"] | None = None
    budget_max_lpa: float | None = Field(default=None, gt=0, le=1000)
    notice_max_days: int | None = Field(default=None, ge=0, le=180)


class Clarification(Strict):
    """A client question the recruiter answered (TS-E1-05). Answers refine the next analysis."""

    question: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=1000)
