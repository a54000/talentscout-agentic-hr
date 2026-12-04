"""Long-term feedback memory (TS-E4-05, FR-MEM-2, FR-MEM-3; LLD feedback_memory).

What it remembers: the reason a recruiter gave at the approval gate for rejecting a candidate
("no hands-on EKS"). Only an approved reason is saved: `memory.save_feedback` needs the approval id,
and the approval must hold that very rejection with that very reason (BR-5, checked in the
catalogue). Before it is stored the text is masked (contact details and the candidate's name) and
embedded with the local model only (`memory.embed`, never a cloud route); it is tagged with the
requirement's role family.

How it is used: when the Sourcing agent plans, `memory.search_feedback` ranks the feedback in the
same role family by similarity to the new requirement (title and mandatory skills) and returns the
closest few. The worker puts them in the run trace, so the recruiter sees what the plan took into
account.

The candidate ref is kept with each note, so a DPDP erasure of that candidate deletes it too
(`ERASE` in app/connector/store.py). Similarity is computed in Python over one role family's notes
(a few hundred at most in the pilot), which leaves the last free Atlas search-index slot unused.
"""

from __future__ import annotations

import math
import re
from typing import Any

from app.vendor.ats_parsers.taxonomy_core import infer_role_family

EMBED_TASK = "memory.embed"
DOC_PREFIX, QUERY_PREFIX = "search_document: ", "search_query: "  # nomic-embed-text task prefixes
OTHER = "Other"
MIN_SCORE = 0.2  # a floor for clearly unrelated notes; the role family is the main filter
# Words the ATS taxonomy does not catch on their own ("AWS Cloud Architect" has no family there).
_FALLBACK = (
    (r"\barchitect", "Software Architecture"),
    (r"\b(cloud|kubernetes|aws|azure|gcp)\b", "DevOps / Cloud Engineering"),
    (r"\b(tester|testing)\b", "Quality Assurance"),
    (r"\b(java|python|\.net|node|react|angular)\b", "Software Engineering"),
)


def role_family(title: str, skills: list[str] | tuple[str, ...] = ()) -> str:
    """The requirement's role family: from the title first, then title and skills, else a fallback."""
    for text in (title, f"{title} {' '.join(skills)}"):
        ranked = infer_role_family(text or "")
        if ranked:
            return str(ranked[0]["family"])
    low = f"{title} {' '.join(skills)}".lower()
    for pattern, family in _FALLBACK:
        if re.search(pattern, low):
            return family
    return OTHER


def requirement_profile(req: dict[str, Any]) -> tuple[str, str]:
    """(role family, query text) for a requirement as the catalogue reads it."""
    constraints = req.get("constraints") or {}
    skills = list(constraints.get("mandatorySkills") or req.get("mustHave") or [])
    title = str(req.get("title") or "")
    return role_family(title, skills), f"{title}. Must have: {', '.join(skills)}".strip()


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def rank(query: list[float], notes: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The closest notes first, each with its score; never the embedding."""
    scored = [(cosine(query, n.get("embedding") or []), n) for n in notes]
    keep = sorted((s for s in scored if s[0] >= MIN_SCORE), key=lambda s: s[0], reverse=True)[:limit]
    return [{"text": n["text"], "roleFamily": n.get("roleFamily"), "requirementRef": n.get("requirementRef"),
             "score": round(s, 3)} for s, n in keep]  # fmt: skip
