"""Role and skill relevance for the search funnel, and the replan strategies (TS-E3-02, FR-AGT-4).

The first search is strict on what the ATS records:
  - role: the candidate's current title has the requirement's role noun (its last word, "Architect")
    and shares one of its other words ("AWS", "Cloud"). A "Cloud Solutions Architect" fits an
    "AWS Cloud Architect" brief; a "Cloud Infrastructure Lead" or "Solutions Architect – AWS" does not;
  - skills: the recorded skills name every mandatory skill;
  - notice: the notice period entered, in days.
A missing value is `unknown`, never `outside`: the candidate stays in and the result says so.

Strategies change how the search reads a value, never a limit (FR-AGT-4a, BR-2):
  - serving_notice: a candidate serving notice whose last working day falls within the notice limit
    counts as within it (UC-001 step 6);
  - alternative_titles: titles that do the same job count for the role (the brief's own
    `alternativeTitles`, else the table below), and the query names them;
  - adjacent_skills: a recorded skill that is another name for a mandatory skill counts for it
    ("EKS" for Kubernetes; the aliases the must-have check uses, TS-E3-03).
"""

from __future__ import annotations

import re
from typing import Any

STRATEGIES = ("serving_notice", "alternative_titles", "adjacent_skills")
LABELS = {
    "serving_notice": "candidates serving notice who join within the limit",
    "alternative_titles": "alternative job titles",
    "adjacent_skills": "other names for the mandatory skills",
}
# Role words -> titles that do the same job. Curated for the roles HR Guru fills most; a brief can
# carry its own list (`alternativeTitles`), which is used instead.
ALTERNATIVE_TITLES: tuple[tuple[frozenset[str], tuple[str, ...]], ...] = (
    (frozenset({"cloud", "architect"}), ("cloud infrastructure lead", "principal devops engineer",
                                         "solutions architect - aws", "cloud platform lead")),
    (frozenset({"aws", "architect"}), ("cloud infrastructure lead", "principal devops engineer",
                                       "solutions architect - aws", "cloud platform lead")),
    (frozenset({"devops", "engineer"}), ("site reliability engineer", "platform engineer",
                                         "build and release engineer")),
    (frozenset({"data", "engineer"}), ("big data engineer", "etl developer", "analytics engineer")),
    (frozenset({"java", "developer"}), ("java engineer", "backend engineer - java", "j2ee developer")),
    (frozenset({"test", "engineer"}), ("qa engineer", "sdet", "automation test engineer")),
)  # fmt: skip
_FILLER = {"sr", "senior", "jr", "junior", "principal", "staff", "the", "and", "of", "for", "-"}


def words(title: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9+#/]+", " ", (title or "").lower().replace("–", "-")).split() if w]


def norm(title: str) -> str:
    return " ".join(words(title))


def alternative_titles(req: dict[str, Any]) -> list[str]:
    own = [norm(t) for t in req.get("alternativeTitles") or [] if norm(t)]
    if own:
        return own
    have = set(words(str(req.get("title") or "")))
    for keys, titles in ALTERNATIVE_TITLES:
        if keys <= have:
            return [norm(t) for t in titles]
    return []


def role_fit(title: str | None, req_title: str, alternatives: list[str] | None = None) -> str:
    """within | outside | unknown for the candidate's current title against the brief's title."""
    want = [w for w in words(req_title) if w not in _FILLER]
    if not want:
        return "unknown"
    have = words(title or "")
    if not have:
        return "unknown"
    if alternatives and norm(title or "") in alternatives:
        return "within"
    noun, qualifiers = want[-1], set(want[:-1])
    if have[-1] != noun:
        return "outside"
    return "within" if not qualifiers or qualifiers & set(have) else "outside"


def skills_fit(recorded: list[str] | None, mandatory: list[str], adjacent: bool = False) -> str:
    """within | outside | unknown for the recorded skills against the mandatory ones."""
    if not mandatory:
        return "unknown"
    rec = [str(s) for s in recorded or [] if str(s).strip()]
    if not rec:
        return "unknown"
    have = {norm(s) for s in rec}

    def named(skill: str) -> bool:
        if norm(skill) in have:
            return True
        if not adjacent:
            return False
        from app.audit.musthave import names_skill

        return any(names_skill(s, skill) for s in rec)

    return "within" if all(named(m) for m in mandatory) else "outside"
