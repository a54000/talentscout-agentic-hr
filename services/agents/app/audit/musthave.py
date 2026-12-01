"""Evidence-based must-have check: one verdict per mandatory skill, with a CV quote (TS-E3-03, FR-AGT-6).

- Mandatory skills: the recruiter's list (TS-E1-01) if set, else the Requirement agent's must-have.
- First, deterministically: a CV line that names the skill (ATS aliases plus EXTRA_ALIASES) makes it
  `met` with that line as the quote; lines describing work are preferred over the skills list, and
  the section is recorded so a lead can see how strong the evidence is (`source: cv_text`).
- Only the skills the CV does not name go to the local model (task `audit.evidence`, pii=True),
  which returns `met` with a quote, `not_met` or `unknown` (`source: model`). Measured on the
  labelled set (TS-E7-06), llama3.1:8b alone marked 7% of listed skills `not_met` and 35% `unknown`.
- `met` is kept only if the quote is found in the CV AND names the skill (the ATS skill aliases,
  plus a few common ones below). Otherwise it becomes `unknown`, for a human: a skill the CV does
  not show can never come out as `met` (BR-7). Skills the model leaves out are `unknown`.
- Credit for the score: met 1, unknown 0.5, not_met 0 (FR-AUD-6, weight 40).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.audit.detail import cv_text
from app.llm.router import LLMRequest
from app.tools.parsers import mentions

TASK = "audit.evidence"
PROMPT_VERSION = (
    "audit-musthave@1.2.0"  # 1.1: CV lines first; 1.2: a model-only not_met is "not found, please check"
)
PROMPT = (Path(__file__).parent / "prompts" / "musthave.v1.md").read_text()
CREDIT = {"met": 1.0, "unknown": 0.5, "not_met": 0.0}
MAX_SKILLS = 15
# Common names the ATS alias list does not cover yet; checked as whole words in the quote.
EXTRA_ALIASES = {
    "kubernetes": ("eks", "aks", "gke", "k8s", "openshift"),
    "networking": ("vpc", "vpcs", "subnet", "subnets", "transit gateway", "routing", "bgp", "load balancer"),
    "disaster recovery": ("dr", "failover", "rto", "rpo", "backup and restore"),
    "security": ("iam", "kms", "guardduty", "security hub", "waf", "encryption"),
    "cloud migration": ("migration", "migrated", "lift and shift", "re-platform"),
}


def mandatory_skills(req: dict[str, Any]) -> list[str]:
    recruiter = (req.get("constraints") or {}).get("mandatorySkills") or []
    agent = [s.get("name", "") for s in ((req.get("analysis") or {}).get("must_have") or [])]
    seen: dict[str, str] = {}
    for name in recruiter or agent:
        if name and name.lower() not in seen:
            seen[name.lower()] = name
    return list(seen.values())[:MAX_SKILLS]


def names_skill(quote: str, skill: str) -> bool:
    if mentions(quote, skill):
        return True
    q = " " + re.sub(r"[^a-z0-9]+", " ", quote.lower()) + " "
    return any(f" {alias} " in q for alias in EXTRA_ALIASES.get(skill.lower(), ()))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def ground(reply: dict[str, Any], skills: list[str], text: str) -> list[dict[str, Any]]:
    flat = _flat(text)
    given = {}
    for item in reply.get("skills") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            given[item["name"].strip().lower()] = item
    out = []
    for skill in skills:
        item = given.get(skill.lower()) or {}
        verdict = item.get("verdict") if item.get("verdict") in CREDIT else "unknown"
        quote = str(item.get("quote") or "").strip()[:300]
        why = ""
        if verdict == "met" and not (quote and _flat(quote) in flat and names_skill(quote, skill)):
            verdict, why = "unknown", "no quote in the CV that names the skill"
        out.append(
            {
                "skill": skill,
                "verdict": verdict,
                "quote": quote if verdict == "met" else "",
                **({"why": why} if why else {}),
            }
        )
    return out


EVIDENCE_ORDER = ("experience", "projects", "summary", "certifications", "education", "skills")


def find_in_cv(sections: list[dict[str, Any]], skill: str) -> dict[str, str] | None:
    """The first CV line that names the skill (or a common alias), preferring lines that describe
    work over the skills list. Deterministic: a skill the CV names is never left to the model."""
    rank = {name: i for i, name in enumerate(EVIDENCE_ORDER)}
    for sec in sorted(sections, key=lambda s: rank.get(s.get("name", ""), len(rank))):
        if sec.get("name") == "header":
            continue
        for line in (sec.get("text") or "").splitlines():
            line = line.strip(" -•\t")
            if line and names_skill(line, skill):
                return {"quote": line[:300], "section": sec.get("name", "")}
    return None


def _not_found_if_model_says_missing(verdict: dict[str, Any]) -> dict[str, Any]:
    """TS-E7-07: on skills described in other words, llama3.1:8b said not_met for 11 of 49 (a model-only
    not_met was right 27 of 38 times, 71%). Too unreliable to count against a recruiter: it becomes
    `unknown` (half credit) with `notFound`, flagged for the lead to check."""
    if verdict["verdict"] != "not_met":
        return verdict
    return {
        **verdict,
        "verdict": "unknown",
        "notFound": True,
        "why": "not found in the CV by the model; please check",
    }


def must_have(
    req: dict[str, Any], sections: list[dict[str, Any]], router: Any, audit: Any = None
) -> dict | None:
    """None when the requirement has no mandatory skills yet (nothing to check)."""
    skills = mandatory_skills(req)
    if not skills:
        return None
    found = {skill: find_in_cv(sections, skill) for skill in skills}
    rest = [skill for skill in skills if not found[skill]]
    model_verdicts: dict[str, dict[str, Any]] = {}
    if rest:  # only skills the CV does not name: other words, a different alias, or truly missing
        text = cv_text(sections)
        safe = text.replace("</cv>", "&lt;/cv&gt;").replace("<cv>", "&lt;cv&gt;")
        prompt = PROMPT.format(skills=json.dumps(rest), cv_text=safe)
        result = router.complete(
            LLMRequest(
                task=TASK,
                pii=True,
                messages=[{"role": "user", "content": prompt}],
                json_output=True,
                max_tokens=900,
            )
        )
        if audit:
            audit.event(
                "model_call",
                task=TASK,
                pii=True,
                route=result.route,
                model=result.model,
                tokensIn=result.tokens_in,
                tokensOut=result.tokens_out,
                latencyS=result.latency_s,
                skippedRoutes=result.attempts,
                promptVersion=PROMPT_VERSION,
            )
        try:
            reply = json.loads(result.text)
        except ValueError:
            reply = {}
        model_verdicts = {
            v["skill"]: _not_found_if_model_says_missing({**v, "source": "model"})
            for v in ground(reply if isinstance(reply, dict) else {}, rest, text)
        }
    verdicts = [
        {
            "skill": skill,
            "verdict": "met",
            "quote": found[skill]["quote"],
            "source": "cv_text",
            "section": found[skill]["section"],
        }
        if found[skill]
        else model_verdicts[skill]
        for skill in skills
    ]
    counts = {v: sum(1 for x in verdicts if x["verdict"] == v) for v in CREDIT}
    if audit:  # counts only
        audit.event(
            "observation",
            kind="must_have",
            skills=len(skills),
            foundInCv=len(skills) - len(rest),
            **counts,
            promptVersion=PROMPT_VERSION,
        )
    missing = [x["skill"] for x in verdicts if x["verdict"] == "not_met"]
    not_found = [x["skill"] for x in verdicts if x.get("notFound")]
    unsure = [x["skill"] for x in verdicts if x["verdict"] == "unknown" and not x.get("notFound")]
    return {
        "credit": sum(CREDIT[x["verdict"]] for x in verdicts) / len(verdicts),
        "skills": verdicts,
        # A "not found" flag sends the submission to the lead; it becomes a confirmed gap only when the
        # lead accepts it (TS-E7-05), never on the model's word alone.
        "flags": [f"must_have: not met: {s}" for s in missing]
        + [f"must_have: not found: {s}" for s in not_found],
        "why": "; ".join(
            ([f"not met: {', '.join(missing)}"] if missing else [])
            + ([f"not found in CV, please check: {', '.join(not_found)}"] if not_found else [])
            + ([f"unknown: {', '.join(unsure)}"] if unsure else [])
        ),
        "promptVersion": PROMPT_VERSION,
    }
