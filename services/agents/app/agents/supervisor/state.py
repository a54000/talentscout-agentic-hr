"""Run state for the supervisor graph (TS-E3-01; LLD section 4, FR-AGT-1/2/4a).

The hiring constraints are frozen at run start (BR-2): every node gets them read-only, and the
graph checks after each node that they are unchanged.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

Agent = Literal["requirement", "sourcing", "screening", "quality"]
RunStatus = Literal["running", "awaiting_approval", "escalated", "completed", "failed", "stopped_limit"]
Decision = Literal["approve", "reject"]
MAX_REPLANS = 3  # UC-001 step 6: at most 3 replans, then escalate (FR-AGT-5)
# FR-AGT-5 hard limits (TS-E5-04). A breach ends the run as `stopped_limit` with a partial result.
# 13 = a 4-step pass plus 3 replans of 3 steps, so an unmet objective escalates to a recruiter
# before the limit (PO decision 2026-12-03; FR-AGT-5 said 12).
MAX_ITERATIONS = 13  # agent steps in one run
MAX_TOOL_CALLS_PER_STEP = 5
MAX_RUN_SECONDS = 600  # wall clock while the run is working (time paused or waiting for a person excluded)
TOKEN_BUDGET = 200_000  # model tokens per run; AGENTS_RUN_TOKEN_BUDGET overrides


class LimitExceeded(RuntimeError):
    """Raised inside a step (e.g. too many tool calls); the graph stops the run with the reason."""


def default_limits() -> dict[str, int]:
    import os

    return {
        "maxIterations": MAX_ITERATIONS,
        "maxToolCallsPerStep": MAX_TOOL_CALLS_PER_STEP,
        "maxSeconds": MAX_RUN_SECONDS,
        "tokenBudget": int(os.getenv("AGENTS_RUN_TOKEN_BUDGET", str(TOKEN_BUDGET))),
    }


class FrozenConstraints(BaseModel):
    """What the recruiter entered (TS-E1-01). Immutable for the whole run (BR-2, FR-AGT-4a)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    min_experience_years: float | None = None
    max_experience_years: float | None = None
    locations: tuple[str, ...] = ()
    work_mode: str | None = None
    budget_max_lpa: float | None = None
    notice_max_days: int | None = None
    mandatory_skills: tuple[str, ...] = ()

    @classmethod
    def from_requirement(cls, req: dict[str, Any]) -> FrozenConstraints:
        c = req.get("constraints") or {}
        return cls(
            min_experience_years=c.get("minExperienceYears"),
            max_experience_years=c.get("maxExperienceYears"),
            locations=tuple(c.get("locations") or ()),
            work_mode=c.get("workMode"),
            budget_max_lpa=c.get("budgetMaxLpa"),
            notice_max_days=c.get("noticeMaxDays"),
            mandatory_skills=tuple(c.get("mandatorySkills") or ()),
        )

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()[:16]


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: int = Field(ge=1)
    agent: Agent
    goal: str
    success_criterion: str


class RunState(TypedDict, total=False):
    run_id: str
    requirement_ref: str
    constraints: dict[str, Any]  # FrozenConstraints.model_dump(); checked by fingerprint after every node
    constraints_fingerprint: str
    target_shortlist: int
    plan: list[dict[str, Any]]
    step_index: int
    observations: list[dict[str, Any]]  # what each worker reported (counts and verdicts, never CV text)
    qualified: int  # candidates that meet every mandatory constraint so far
    bottleneck: str | None
    replans: int
    iterations: int
    status: RunStatus
    escalation: str | None
    decision: dict[str, Any]  # the recruiter's decisions at the approval gate (TS-E3-06)
    # TS-E5-04 (FR-AGT-5)
    limits: dict[str, int]  # default_limits(), or smaller in tests
    deadline: float  # epoch seconds; reset when a paused run is retried
    tokens: int  # model tokens used so far (workers report `tokens`)
    usage: dict[str, dict[str, int]]  # TS-E6-03: per model route {calls, tokensIn, tokensOut}
    evidence: dict[str, int]  # TS-E6-03 (KPI-2): {claims, supported} skill claims checked against CVs
    limit: str | None  # why the run was stopped
    partial: dict[str, Any]
    candidates: list[dict[str, Any]]  # TS-E2-05: found by sourcing, with masked CV evidence (state only)
    screening: list[dict[str, Any]]  # TS-E6-02: must-have verdicts per candidate, with quotes (state only)
    remembered: dict[str, int]  # TS-E4-05: rejection reasons saved to feedback memory after the gate
    # TS-E3-02 (FR-AGT-4/4b): search strategies added by replans (never a constraint), the latest
    # diagnosis, why the plan changed, and what an escalation puts in front of the recruiter
    strategies: list[str]
    diagnosis: dict[str, Any] | None
    replan_reason: str
    escalation_detail: dict[str, Any]
