"""`jd.parse` and `resume.parse` (TS-E1-08, ADR-0009, LLD 7.1): the ATS parsers behind a typed contract.

Deterministic and in-process: the vendored code's only network path (llm_extract) is switched off
before import and replaced, and its debug printing is off. Nothing here logs document text.
"""

from __future__ import annotations

import functools
import os
import re
from typing import Any

os.environ["PARSE_LLM_PROVIDER"] = "deterministic"
os.environ["CLOUD_AI_FOR_CANDIDATE_DATA"] = "off"
os.environ["MATCH_DEBUG"] = "0"

from app.vendor import ats_parsers  # noqa: E402
from app.vendor.ats_parsers import ats_pipeline  # noqa: E402

ats_pipeline.llm_extract = lambda _kind, _text: {}  # belt and braces: never call a model from here
ats_pipeline.debug_match = lambda *_a, **_k: None

PARSER_VERSION = ats_parsers.PARSER_VERSION
JD_MAX_CHARS = 20_000
CV_MAX_CHARS = 60_000
SENIORITY = {"junior", "mid", "senior", "lead", "architect", "manager"}


class ParseError(ValueError):
    """`invalid_input` or `parse_failed`; never carries document text."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}{': ' + detail if detail else ''}")
        self.code = code


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)


def scrub(value: str, names: tuple[str, ...] = ()) -> str:
    """Remove emails, phone numbers, links and the candidate's name that the parser sometimes
    sweeps into a field (for example a CV header line taken as the job title)."""
    text = _URL.sub(" ", _PHONE.sub(" ", _EMAIL.sub(" ", value or "")))
    for name in names:
        for word in {name, *name.split()}:
            if len(word) > 2:
                text = re.sub(r"(?<!\w)" + re.escape(word) + r"(?!\w)", " ", text, flags=re.I)
    parts = [p.strip(" ,;-") for p in re.split(r"\s*[|•]\s*|\s+-\s+", text)]
    return " | ".join(p for p in parts if p).strip(" ,;-|")


def _check(text: str, limit: int) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ParseError("invalid_input", "empty text")
    if len(text) > limit:
        raise ParseError("invalid_input", f"longer than {limit} characters")
    return text


def _seniority(value: Any) -> str:
    v = str(value or "").strip().lower()
    for level in ("architect", "manager", "lead", "senior", "junior", "mid"):
        if level in v:
            return level
    return ""


def _years(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def jd_parse(jd_text: str, ats_title: str | None = None) -> dict[str, Any]:
    text = _check(jd_text, JD_MAX_CHARS)
    try:
        p = ats_pipeline.parse_jd(text)
    except Exception as exc:  # the parser's own bug, reported without the JD
        raise ParseError("parse_failed", type(exc).__name__) from None
    exp = p.get("experience_required") or {}
    lo, hi = _years(exp.get("min_years")), _years(exp.get("max_years"))
    return {
        "roleTitle": (ats_title or "").strip() or p.get("role_title") or "",
        "mustHave": list(p.get("must_have_skills") or [])[:16],
        "niceToHave": list(p.get("nice_to_have_skills") or [])[:16],
        "experience": {"minYears": lo, "maxYears": hi} if lo or hi else None,
        "location": p.get("location") or "",
        "seniority": _seniority(p.get("seniority_level")),
        "certifications": list(p.get("certifications_required") or []),
        "warnings": list(p.get("parser_warnings") or []),
        "manualReview": bool(p.get("manual_review_required")),
        "parserVersion": PARSER_VERSION,
    }


def resume_parse(cv_text: str, ats_fields: dict[str, str] | None = None) -> dict[str, Any]:
    text = _check(cv_text, CV_MAX_CHARS)
    ats = ats_fields or {}
    # The candidate's name from the ATS is used only to scrub it out of the output; it is not returned.
    names = tuple(n for n in [str(ats.get("candidateName") or "").strip()] if n)
    parsed_cv = {
        "current_role": ats.get("currentRole", ""),
        "current_company": ats.get("currentCompany", ""),
        "experience_years": ats.get("experienceYears", ""),
        "key_skills": ats.get("keySkills", ""),
        "current_location": ats.get("location", ""),
    }
    try:
        p = ats_pipeline.parse_resume(text, parsed_cv)
    except Exception as exc:
        raise ParseError("parse_failed", type(exc).__name__) from None
    metrics = p.get("experience_metrics") or {}
    history = [
        {
            "title": scrub(h.get("title") or "", names),
            "company": scrub(h.get("company") or "", names),
            "durationYears": h.get("duration_years") or 0,
        }
        for h in (p.get("role_history") or [])
        if isinstance(h, dict)
    ]
    gaps = [g for g in (p.get("career_gap_periods") or []) if isinstance(g, dict)]
    # No name, email or phone: contact details stay in candidates.pii (LLD 7.1).
    return {
        "currentRole": scrub(ats.get("currentRole") or p.get("current_role") or "", names),
        "currentCompany": scrub(ats.get("currentCompany") or p.get("current_company") or "", names),
        "totalExperienceYears": p.get("total_experience_years") or 0,
        "experienceConfidence": metrics.get("experience_confidence") or "low",
        "skills": list(p.get("normalized_skills") or []),
        "productionSkills": list(p.get("production_skills") or []),
        "exposureSkills": list(p.get("beginner_or_exposure_skills") or []),
        "roleHistory": history,
        "careerGaps": gaps,
        "education": [e for e in (p.get("education") or []) if isinstance(e, str)]
        if isinstance(p.get("education"), list)
        else ([p["education"]] if p.get("education") else []),
        "certifications": list(p.get("certifications") or []),
        "location": scrub(ats.get("location") or p.get("location") or "", names),
        "warnings": list(p.get("parser_warnings") or []),
        "manualReview": bool(p.get("manual_review_required")),
        "parserVersion": PARSER_VERSION,
    }


def mentions(text: str, skill: str) -> bool:
    """Whether the JD text mentions a skill (exact words, a plural, or the same canonical ATS skill)."""

    def norm(value: str) -> str:
        return re.sub(r"[^a-z0-9+#/]+", " ", value.lower()).strip()

    t, k = norm(text), norm(skill)
    if not k:
        return False
    if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?:s|es)?(?![a-z0-9])", t):
        return True
    canonical = ats_pipeline.canonical_skill(skill)
    return bool(canonical) and canonical in _canonical_skills(text)


@functools.lru_cache(maxsize=8192)
def _canonical_skills(text: str) -> frozenset[str]:
    """The ATS skills a text names (cached: the same CV line is checked for every mandatory skill,
    and the extractor costs about 3 ms a call; TS-E6-02)."""
    return frozenset(ats_pipeline.canonical_skill(s) for s in ats_pipeline.extract_skills(text))
