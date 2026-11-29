"""Requirement agent (TS-E1-04, LLD section 5, FR-REQ-2).

  JD text --jd.parse--> parser hint --LLM (router, task requirement.analyse, pii=False)--> JSON
        --validate RequirementAnalysis--> repair at most 2 times --> evidence check --> merge

- The JD is untrusted client text: it is wrapped in <jd> tags, any closing tag inside it is
  neutralised, and the schema forbids extra fields, so an injected instruction cannot change the
  shape of the answer.
- A must-have skill is kept only if the JD text mentions it (evidence check), so the model cannot
  add requirements. Parser must-haves the model left out are added back (the parser only reports
  skills it found in the JD).
- Recruiter-entered constraints always win over values read from the JD (BR-2).
- After 3 failed attempts (1 + 2 repairs) the result is `needs_human`, never a guess.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from app.agents.requirement.schema import RecruiterConstraints, RequirementAnalysis, Skill
from app.llm.router import LLMRequest, Router
from app.tools.parsers import jd_parse, mentions

log = logging.getLogger("requirement-agent")
PROMPT_VERSION = "req-analyse@1.0.0"
PROMPT = (Path(__file__).parent / "prompts" / "analyse.v1.md").read_text()
MAX_REPAIRS = 2
TASK = "requirement.analyse"


@dataclass
class AnalysisOutcome:
    status: Literal["analysed", "needs_human"]
    analysis: RequirementAnalysis | None
    parser: dict[str, Any]
    attempts: int
    errors: list[str] = field(default_factory=list)  # validation errors per failed attempt (no JD text)
    removed: list[str] = field(default_factory=list)  # model skills dropped by the evidence check
    added_from_parser: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    prompt_version: str = PROMPT_VERSION


def build_prompt(jd_text: str, parser: dict[str, Any]) -> str:
    safe_jd = jd_text.replace("</jd>", "&lt;/jd&gt;").replace("<jd>", "&lt;jd&gt;")
    hint = json.dumps(
        {
            k: parser.get(k)
            for k in ("roleTitle", "mustHave", "niceToHave", "experience", "location", "seniority")
        },
        ensure_ascii=False,
    )
    return PROMPT.format(parser_hint=hint, jd_text=safe_jd)


def _errors(exc: Exception) -> list[str]:
    if isinstance(exc, ValidationError):
        return [f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()][:10]
    return [f"invalid JSON: {exc}"[:200]]


def _dedupe(skills: list[Skill]) -> list[Skill]:
    seen: dict[str, Skill] = {}
    for s in skills:
        seen.setdefault(s.name.lower(), s)
    return list(seen.values())


def _ground(
    analysis: RequirementAnalysis, jd_text: str, parser: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """Evidence check and parser merge. Returns (removed, added_from_parser)."""
    removed = [s.name for s in analysis.must_have if not mentions(jd_text, s.name)]
    kept = [s for s in analysis.must_have if s.name not in removed]
    have = {s.name.lower() for s in kept}
    added = [n for n in parser.get("mustHave", []) if n.lower() not in have and mentions(jd_text, n)]
    must = _dedupe(kept + [Skill(name=n, evidence="found by the ATS parser") for n in added])[:15]
    if not must:  # nothing survives: keep the model's list but say so loudly
        must = analysis.must_have
        analysis.ambiguities.append("No must-have skill could be matched to the JD text; check manually.")
    analysis.must_have = must
    analysis.nice_to_have = _dedupe([s for s in analysis.nice_to_have if s.name.lower() not in have])
    if removed:
        analysis.ambiguities.append(f"Removed must-haves not found in the JD: {', '.join(removed)}")
    return removed, added


def _apply_recruiter(analysis: RequirementAnalysis, recruiter: RecruiterConstraints | None) -> None:
    if not recruiter:
        return
    for key, value in recruiter.model_dump(exclude_none=True).items():
        setattr(analysis.constraints, key, value)


def analyse(
    jd_text: str,
    router: Router,
    ats_title: str | None = None,
    recruiter: RecruiterConstraints | None = None,
) -> AnalysisOutcome:
    parser = jd_parse(jd_text, ats_title)
    messages = [{"role": "user", "content": build_prompt(jd_text, parser)}]
    errors: list[str] = []
    routes: list[str] = []
    for attempt in range(1, MAX_REPAIRS + 2):
        result = router.complete(LLMRequest(task=TASK, pii=False, messages=messages, json_output=True))
        routes.append(result.route)
        try:
            analysis = RequirementAnalysis.model_validate(json.loads(result.text))
        except (ValueError, ValidationError) as exc:
            problems = _errors(exc)
            errors.append(f"attempt {attempt}: " + "; ".join(problems))
            messages += [
                {"role": "assistant", "content": result.text[:4000]},
                {
                    "role": "user",
                    "content": "Your reply did not match the required JSON schema:\n- "
                    + "\n- ".join(problems)
                    + "\nReturn only the corrected JSON object, with exactly the keys listed before.",
                },
            ]
            continue
        if ats_title and not analysis.role_title:
            analysis.role_title = ats_title
        removed, added = _ground(analysis, jd_text, parser)
        _apply_recruiter(analysis, recruiter)
        log.info(
            "analysed attempts=%d routes=%s removed=%d added=%d", attempt, routes, len(removed), len(added)
        )
        return AnalysisOutcome("analysed", analysis, parser, attempt, errors, removed, added, routes)
    log.warning("needs_human after %d attempts", MAX_REPAIRS + 1)
    return AnalysisOutcome("needs_human", None, parser, MAX_REPAIRS + 1, errors, routes=routes)
