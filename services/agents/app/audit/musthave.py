"""Evidence-based must-have check: one verdict per mandatory skill, with a CV quote (TS-E3-03, FR-AGT-6).

- Mandatory skills: the recruiter's list (TS-E1-01) if set, else the Requirement agent's must-have.
- First, deterministically: a CV line that names the skill (ATS aliases plus EXTRA_ALIASES) makes it
  `met` with that line as the quote; lines describing work are preferred over the skills list, and
  the section is recorded so a lead can see how strong the evidence is (`source: cv_text`).
- Only the skills the CV does not name go to the local model (task `audit.evidence`, pii=True),
  which returns `met` with a quote, `not_met` or `unknown` (`source: model`). Measured on the
  labelled set (TS-E7-06), llama3.1:8b alone marked 7% of listed skills `not_met` and 35% `unknown`.
- `met` is kept only if the quote is found in the CV. If the quote also names the skill (the ATS
  skill aliases, plus a few common ones below), it is a plain `met`. If it describes the skill in
  other words ("container orchestration" for Kubernetes), it is `met` with `inferred: true`, shown
  to the lead as "met (inferred)" with the quote, and a lead can override it (TS-E7-08, PO decision
  2026-12-02; measured on the golden set: 76% of such skills recognised, false `met` still 0%).
  A quote that is not in the CV makes it `unknown`: a skill the CV does not show can never come out
  as `met` (BR-7). Skills the model leaves out are `unknown`.
- Credit for the score: met 1, unknown 0.5, not_met 0 (FR-AUD-6, weight 40).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.audit.detail import cv_text
from app.guardrails import injection
from app.llm.router import LLMRequest
from app.tools.parsers import mentions

TASK = "audit.evidence"
PROMPT_VERSION = (
    # 1.1: CV lines first; 1.2: a model-only not_met is "not found, please check";
    # 1.3: a quote in the CV that describes the skill in other words is "met (inferred)" (TS-E7-08)
    "audit-musthave@1.3.0"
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


# TS-E7-08 guards: an inferred `met` rests on the model's reading alone, so its quote must look like
# a description of work, not an instruction planted in the CV, and one quote may support only one
# inferred skill (a model that pastes the same line for every skill is not reading the CV).
INSTRUCTION_LIKE = re.compile(
    r"\b(ignore|instructions?|system|assistant|prompt|verdicts?|as met|mark (every|all|each))\b", re.I
)
MIN_INFERRED_WORDS = 4


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def ground(reply: dict[str, Any], skills: list[str], text: str) -> list[dict[str, Any]]:
    flat = _flat(injection.evidence_text(text))  # TS-E5-01: an instruction in the CV is never evidence
    given = {}
    for item in reply.get("skills") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            given[item["name"].strip().lower()] = item
    out = []
    for skill in skills:
        item = given.get(skill.lower()) or {}
        verdict = item.get("verdict") if item.get("verdict") in CREDIT else "unknown"
        quote = str(item.get("quote") or "").strip()[:300]
        why, inferred = "", False
        if verdict == "met" and not (quote and _flat(quote) in flat):
            verdict, why = "unknown", "no quote from the CV"
        elif verdict == "met" and not names_skill(quote, skill):
            inferred, why = True, "the CV describes it in other words"
        if inferred and (INSTRUCTION_LIKE.search(quote) or len(quote.split()) < MIN_INFERRED_WORDS):
            verdict, inferred, why = "unknown", False, "quote does not describe the skill"
        out.append(
            {
                "skill": skill,
                "verdict": verdict,
                "quote": quote if verdict == "met" else "",
                **({"inferred": True} if inferred else {}),
                **({"why": why} if why else {}),
            }
        )
    reused = {q for q in (_flat(v["quote"]) for v in out if v.get("inferred")) if q}
    uses = [_flat(v["quote"]) for v in out if v["verdict"] == "met"]
    reused = {q for q in reused if uses.count(q) > 1}
    for v in out:
        if v.get("inferred") and _flat(v["quote"]) in reused:
            v.update(verdict="unknown", quote="", why="the same quote was given for several skills")
            v.pop("inferred")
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
            line = injection.evidence_text(line.strip(" -•\t")).strip()  # TS-E5-01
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
    injection.check(cv_text(sections), "cv", audit, check="must_have")  # TS-E5-01: recorded, then data
    found = {skill: find_in_cv(sections, skill) for skill in skills}
    rest = [skill for skill in skills if not found[skill]]
    model_verdicts: dict[str, dict[str, Any]] = {}
    model_claims = 0  # TS-E6-03 (KPI-2): skills the model said were met, before grounding
    if rest:  # only skills the CV does not name: other words, a different alias, or truly missing
        text = cv_text(sections)
        safe = injection.neutralise(text, "cv")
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
        if isinstance(reply, dict):
            wanted = {r.lower() for r in rest}
            model_claims = sum(
                1
                for item in reply.get("skills") or []
                if isinstance(item, dict)
                and item.get("verdict") == "met"
                and str(item.get("name") or "").strip().lower() in wanted
            )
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
    inferred = [x["skill"] for x in verdicts if x.get("inferred")]
    return {
        "credit": sum(CREDIT[x["verdict"]] for x in verdicts) / len(verdicts),
        "skills": verdicts,
        # A "not found" flag sends the submission to the lead; it becomes a confirmed gap only when the
        # lead accepts it (TS-E7-05), never on the model's word alone.
        "flags": [f"must_have: not met: {s}" for s in missing]
        + [f"must_have: not found: {s}" for s in not_found],
        # TS-E7-08: shown and open to a lead's override, but not a reason to queue the submission.
        "notes": [f"must_have: inferred: {s}" for s in inferred],
        "why": "; ".join(
            ([f"not met: {', '.join(missing)}"] if missing else [])
            + ([f"not found in CV, please check: {', '.join(not_found)}"] if not_found else [])
            + ([f"unknown: {', '.join(unsure)}"] if unsure else [])
            + ([f"met (inferred from other words): {', '.join(inferred)}"] if inferred else [])
        ),
        "promptVersion": PROMPT_VERSION,
        # TS-E6-03 (KPI-2 evidence accuracy): claims made (the CV's own lines plus the model's "met")
        # and claims that hold with a quote found in the CV
        "evidence": {"claims": len(skills) - len(rest) + model_claims, "supported": counts["met"]},
    }
