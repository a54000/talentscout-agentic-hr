"""Map ATS rows (free-text columns typed by recruiters) to TalentScout documents (LLD section 2).

Pure functions, no I/O. Values that cannot be read become None and are listed in `dataIssues`,
so the audit (UC-002) can flag them instead of guessing.
"""

from __future__ import annotations

import re
from typing import Any

CANDIDATE_COLUMNS = (
    "id",
    "upload_batch",
    "recruiter_name",
    "recruiter_email",
    "role_name",
    "education",
    "candidate_name",
    "email_addr",
    "phone",
    "current_company",
    "current_role",
    "experience_years",
    "key_skills",
    "notice_period",
    "current_salary",
    "expected_salary",
    "current_location",
    "preferred_location",
    "remarks",
    "cv_filename",
    "cv_url",
    "candidate_feedback",
    "status",
    "selection_date",
    "industry_domain",
    "tags",
    "is_duplicate",
    "duplicate_of",
    "missing_info",
    "sourcer_id",
    "requirement_id",
    "created_at",
    "updated_at",
)
REQUIREMENT_COLUMNS = (
    "id",
    "requisition_id",
    "title",
    "description",
    "client_name",
    "jd_filename",
    "jd_url",
    "assigned_sourcer_id",
    "assigned_recruiter_id",
    "daily_target",
    "status",
    "created_by",
    "created_at",
    "updated_at",
)

_NUM = r"(\d+(?:\.\d+)?)"
_SKILL_SPLIT = re.compile(r"[,;|\n•]+")
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


# TS-E7-09: the ATS team, so a submission counts against its sourcer. The reader role can see only
# these columns (apps/ats/deploy/sql/talentscout_reader.sql).
TEAM_MEMBER_COLUMNS = ("id", "name", "role")


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def parse_experience_years(value: Any) -> float | None:
    """'5', '5.5 years', '5 yrs 6 months', '5-7', 'Fresher' -> years (first number of a range)."""
    text = _text(value).lower()
    if not text:
        return None
    if re.search(r"\bfresher\b", text):
        return 0.0
    text = re.sub(_NUM + r"\s*(?:-|to)\s*" + _NUM, r"\1", text)  # a range counts as its lower end
    years = re.search(_NUM + r"\s*(?:\+\s*)?(?:years?|yrs?|y\b)", text)
    months = re.search(_NUM + r"\s*(?:months?|mos?|m\b)", text)
    if years or months:
        total = (float(years.group(1)) if years else 0.0) + (float(months.group(1)) / 12 if months else 0.0)
        return round(total, 1) if total <= 60 else None
    bare = re.match(r"\s*" + _NUM, text)
    if bare and float(bare.group(1)) <= 60:
        return float(bare.group(1))
    return None


def parse_notice(value: Any) -> dict[str, Any]:
    """'30 days', '2 months', 'Immediate', 'Serving notice, LWD 15 Dec' -> notice fields."""
    text = _text(value).lower()
    out: dict[str, Any] = {"noticeDays": None, "servingNotice": False, "lastWorkingDay": None}
    if not text:
        return out
    out["servingNotice"] = bool(re.search(r"\bserving\b|\blwd\b|last working", text))
    lwd = re.search(r"(\d{1,2})\s*(?:st|nd|rd|th)?\s*([a-z]{3})", text)
    if out["servingNotice"] and lwd and lwd.group(2) in _MONTHS:
        out["lastWorkingDay"] = f"--{_MONTHS[lwd.group(2)]:02d}-{int(lwd.group(1)):02d}"  # ISO 8601 no year
    if re.search(r"\bimmediate", text):
        out["noticeDays"] = 0
    elif m := re.search(_NUM + r"\s*(?:days?|d\b)", text):
        out["noticeDays"] = int(float(m.group(1)))
    elif m := re.search(_NUM + r"\s*(?:months?|mon\b)", text):
        out["noticeDays"] = int(float(m.group(1)) * 30)
    elif m := re.search(_NUM + r"\s*(?:weeks?|wks?)", text):
        out["noticeDays"] = int(float(m.group(1)) * 7)
    elif re.fullmatch(r"\d{1,3}", text):
        out["noticeDays"] = int(text)
    if out["noticeDays"] is not None and out["noticeDays"] > 365:
        out["noticeDays"] = None
    return out


def parse_ctc_lpa(value: Any) -> float | None:
    """'12 LPA', '12.5 lakhs', '₹12,00,000', '1.2 Cr', '1200000' -> lakhs per annum."""
    text = _text(value).lower().replace("₹", "").replace("rs.", "").replace("inr", "")
    if not text:
        return None
    number = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    if not number:
        return None
    amount = float(number.group(0).replace(",", ""))
    if re.search(r"\bcr\b|crore", text):
        amount *= 100
    elif re.search(r"\bk\b|thousand", text):
        amount /= 100
    elif amount >= 1000:  # plain rupees
        amount /= 100000
    return round(amount, 2) if 0 < amount < 1000 else None


def split_list(value: Any, limit: int = 40) -> list[str]:
    seen: dict[str, str] = {}
    for part in _SKILL_SPLIT.split(_text(value)):
        item = re.sub(r"\s+", " ", part).strip(" .-")
        if item and len(item) <= 60 and item.lower() not in seen:
            seen[item.lower()] = item
    return list(seen.values())[:limit]


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def candidate_doc(row: dict[str, Any], source_hash: str) -> dict[str, Any]:
    """One ATS `candidates` row -> TalentScout `candidates` document (without _id)."""
    issues = []
    experience = parse_experience_years(row.get("experience_years"))
    if experience is None and _text(row.get("experience_years")):
        issues.append("experience_years unreadable")
    notice = parse_notice(row.get("notice_period"))
    if notice["noticeDays"] is None and _text(row.get("notice_period")) and not notice["servingNotice"]:
        issues.append("notice_period unreadable")
    current_ctc, expected_ctc = (
        parse_ctc_lpa(row.get("current_salary")),
        parse_ctc_lpa(row.get("expected_salary")),
    )
    for column, parsed in (("current_salary", current_ctc), ("expected_salary", expected_ctc)):
        if parsed is None and _text(row.get(column)):
            issues.append(f"{column} unreadable")
    cv_file = _text(row.get("cv_filename"))
    return {
        "externalRef": f"ats:{row['id']}",
        "source": "ats",
        "atsId": int(row["id"]),
        "requirementRef": f"ats:{row['requirement_id']}" if _int_or_none(row.get("requirement_id")) else None,
        "roleName": _text(row.get("role_name")),
        "currentTitle": _text(row.get("current_role")),
        "currentCompany": _text(row.get("current_company")),
        "totalExperienceYears": experience,
        "skills": split_list(row.get("key_skills")),
        "location": _text(row.get("current_location")),
        "preferredLocations": split_list(row.get("preferred_location"), 10),
        **notice,
        "currentCtcLpa": current_ctc,
        "expectedCtcLpa": expected_ctc,
        "education": _text(row.get("education")),
        "industryDomain": _text(row.get("industry_domain")),
        "status": _text(row.get("status")) or "New",
        "tags": split_list(row.get("tags"), 20),
        "isDuplicate": str(row.get("is_duplicate") or 0).lower() in ("1", "true"),
        "duplicateOfRef": f"ats:{row['duplicate_of']}" if _int_or_none(row.get("duplicate_of")) else None,
        "missingInfo": _text(row.get("missing_info")),
        "submittedBy": {
            "recruiterName": _text(row.get("recruiter_name")),
            "recruiterEmail": _text(row.get("recruiter_email")).lower(),
            "sourcerId": _int_or_none(row.get("sourcer_id")),
            "uploadBatch": _text(row.get("upload_batch")),
        },
        "cv": {"filename": cv_file, "url": _text(row.get("cv_url"))}
        if cv_file or row.get("cv_url")
        else None,
        # Contact details and free-text notes: shown to authorised users only, never sent to an
        # LLM, a log or a trace (LLD section 2, BR-4).
        "pii": {
            "name": _text(row.get("candidate_name")),
            "email": _text(row.get("email_addr")).lower(),
            "phone": _text(row.get("phone")),
            "remarks": _text(row.get("remarks")),
            "feedback": _text(row.get("candidate_feedback")),
        },
        "dataIssues": issues,
        "atsCreatedAt": _text(row.get("created_at")),
        "atsUpdatedAt": _text(row.get("updated_at")),
        "sourceHash": source_hash,
    }


def team_member_doc(row: dict[str, Any], source_hash: str) -> dict[str, Any]:
    """One ATS `team_members` row (id, name and role only) -> TalentScout team member."""
    return {
        "externalRef": f"ats:{row['id']}",
        "source": "ats",
        "atsId": int(row["id"]),
        "name": _text(row.get("name")),
        "role": _text(row.get("role")),
        "sourceHash": source_hash,
    }


def requirement_doc(row: dict[str, Any], source_hash: str) -> dict[str, Any]:
    """One ATS `requirements` row -> TalentScout requirement snapshot. Constraints and analysis are
    TalentScout-owned fields (TS-E1-01) and are never overwritten by a sync."""
    return {
        "externalRef": f"ats:{row['id']}",
        "source": "ats",
        "atsId": int(row["id"]),
        "requisitionId": _text(row.get("requisition_id")),
        "title": _text(row.get("title")),
        "client": _text(row.get("client_name")),
        "jdText": _text(row.get("description")),
        "jdFile": {"filename": _text(row.get("jd_filename")), "url": _text(row.get("jd_url"))}
        if row.get("jd_filename") or row.get("jd_url")
        else None,
        "atsStatus": _text(row.get("status")) or "Open",
        "assignedSourcerId": _int_or_none(row.get("assigned_sourcer_id")),
        "assignedRecruiterId": _int_or_none(row.get("assigned_recruiter_id")),
        "dailyTarget": _int_or_none(row.get("daily_target")),
        "createdBy": _text(row.get("created_by")),
        "atsCreatedAt": _text(row.get("created_at")),
        "atsUpdatedAt": _text(row.get("updated_at")),
        "sourceHash": source_hash,
    }
