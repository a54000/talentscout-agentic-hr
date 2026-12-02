"""Deterministic submission audit checks (TS-E7-02; FR-AUD-3, FR-AUD-5, FR-AUD-6; BR-13).

A submission is a TalentScout candidate document with a `requirementRef` (connector mapping), plus
its `cvParse` (TS-E2-07). No model is called here: these checks are rules, so they are cheap,
explainable and safe to run on every sync.

Order:
  1. CV (BR-13): no CV file -> `invalid_no_cv`, nothing else runs, no score. CV not parsed yet ->
     `pending`. CV attached but unreadable -> valid; CV-based checks are `unknown` and the
     recruiter gets the action "readable CV needed".
  2. Required fields -> `incomplete` if any are missing (still scored, so the lead sees how far off).
  3. Constraint fit: expected CTC vs budget, notice vs max notice, location vs requirement
     locations -> within / outside / unknown.
  4. Score 0-100 over the checks that have a result; every deduction names its check and why.
     Must-have evidence (TS-E3-03), detail accuracy (TS-E7-01) and duplicates (TS-E7-03) plug in
     through `extra_checks` as they are built; until then they are listed in `pendingChecks`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

AUDIT_VERSION = "audit@0.3"  # 0.2: submittedAt (TS-E7-05); 0.3: go-live date (historical submissions)

# FR-AUD-6 default weights; configurable per deployment.
DEFAULT_WEIGHTS = {
    "must_have": 40,
    "detail_accuracy": 25,
    "constraint_fit": 20,
    "duplicates": 10,
    "completeness": 5,
}
FIT_CREDIT = {"within": 1.0, "unknown": 0.5, "outside": 0.0}
# What a recruiter must enter for every submission (the ATS `missing_info` rules, minus the CV,
# which BR-13 handles on its own).
REQUIRED_FIELDS = {
    "experience_years": lambda s: s.get("totalExperienceYears") is not None,
    "notice_period": lambda s: s.get("noticeDays") is not None or bool(s.get("servingNotice")),
    "expected_ctc": lambda s: s.get("expectedCtcLpa") is not None,
    "current_location": lambda s: bool((s.get("location") or "").strip()),
    "current_role": lambda s: bool((s.get("currentTitle") or "").strip()),
}


@dataclass(frozen=True)
class AuditConfig:
    weights: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    review_below: int = 60  # FR-AUD-8: score below this goes to the lead's queue (PO default)
    # BR-13 (PO, 2026-11-30): submissions created before the audit went live are history. They are
    # audited, but not put in the lead's queue or counted in scorecards; the ones without a CV are
    # listed once in the clean-up report. From this date on, every rule applies in full.
    live_from: date = date(2026, 12, 1)


# --- requirement constraints ----------------------------------------------------------------------
def requirement_constraints(req: dict[str, Any]) -> dict[str, Any]:
    """Recruiter-entered constraints win over the JD analysis (BR-2), field by field."""
    rec = req.get("constraints") or {}
    jd = ((req.get("analysis") or {}).get("constraints")) or {}

    def pick(camel: str, snake: str) -> Any:
        value = rec.get(camel)
        return value if value not in (None, []) else jd.get(snake)

    return {
        "budgetMaxLpa": pick("budgetMaxLpa", "budget_max_lpa"),
        "noticeMaxDays": pick("noticeMaxDays", "notice_max_days"),
        "locations": [x for x in (pick("locations", "locations") or []) if x],
        "workMode": pick("workMode", "work_mode"),
    }


# --- 1. CV (BR-13) ---------------------------------------------------------------------------------
def _created(sub: dict[str, Any]) -> date | None:
    raw = (sub.get("atsCreatedAt") or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def cv_check(sub: dict[str, Any], cfg: AuditConfig) -> dict[str, Any]:
    cv, parse = sub.get("cv") or {}, sub.get("cvParse") or {}
    has_ref = bool(cv.get("filename") or cv.get("url"))
    if has_ref and not parse:
        return {"result": "pending", "reason": "cv_not_parsed_yet"}
    status = parse.get("status")
    if not has_ref or status == "not_available":
        reason = "no_cv_attached" if not has_ref else parse.get("reason", "file_missing")
        # A CV reference whose file is gone (lost with the old EC2 host) vs a CV never attached.
        return {"result": "invalid_no_cv", "reason": reason, "fileLost": has_ref and reason == "file_missing"}
    if status == "needs_review":
        return {"result": "unreadable", "reason": parse.get("reason", ""), "action": "readable_cv_needed"}
    return {"result": "ok"}


# --- 2. completeness --------------------------------------------------------------------------------
def completeness(sub: dict[str, Any]) -> dict[str, Any]:
    missing = [name for name, present in REQUIRED_FIELDS.items() if not present(sub)]
    return {"missing": missing, "credit": 1 - len(missing) / len(REQUIRED_FIELDS)}


# --- 3. constraint fit ------------------------------------------------------------------------------
def _norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


_CITY_ALIASES = {"gurugram": "gurgaon", "bangalore": "bengaluru", "bombay": "mumbai", "newdelhi": "delhi"}


def _city(text: str) -> str:
    n = _norm(text)
    return _CITY_ALIASES.get(n, n)


def _lwd(md: str | None, as_of: date) -> date | None:
    """Connector format '--MM-DD' (no year) -> the next such date on or after as_of."""
    if not md or not md.startswith("--"):
        return None
    try:
        month, day = int(md[2:4]), int(md[5:7])
        d = date(as_of.year, month, day)
    except ValueError:
        return None
    return d if d >= as_of else d.replace(year=as_of.year + 1)


def constraint_fit(sub: dict[str, Any], cons: dict[str, Any], as_of: date) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    budget, expected = cons.get("budgetMaxLpa"), sub.get("expectedCtcLpa")
    if budget is None or expected is None:
        out["ctc"] = {
            "result": "unknown",
            "why": "no budget set" if budget is None else "expected CTC not entered",
        }
    else:
        out["ctc"] = {
            "result": "within" if expected <= budget else "outside",
            "entered": expected,
            "limit": budget,
        }

    max_days = cons.get("noticeMaxDays")
    if max_days is None:
        out["notice"] = {"result": "unknown", "why": "no maximum notice set"}
    elif sub.get("noticeDays") is not None:
        days = sub["noticeDays"]
        out["notice"] = {
            "result": "within" if days <= max_days else "outside",
            "entered": days,
            "limit": max_days,
        }
    elif sub.get("servingNotice"):
        lwd = _lwd(sub.get("lastWorkingDay"), as_of)
        if lwd is None:
            out["notice"] = {"result": "unknown", "why": "serving notice, last working day not entered"}
        else:
            ok = lwd <= as_of + timedelta(days=max_days)
            out["notice"] = {
                "result": "within" if ok else "outside",
                "lastWorkingDay": lwd.isoformat(),
                "limit": max_days,
            }
    else:
        out["notice"] = {"result": "unknown", "why": "notice not entered"}

    wanted = {_city(x) for x in cons.get("locations") or []}
    if cons.get("workMode") == "remote":
        out["location"] = {"result": "within", "why": "remote role"}
    elif not wanted:
        out["location"] = {"result": "unknown", "why": "no location set"}
    else:
        have = {_city(x) for x in [sub.get("location", "")] + list(sub.get("preferredLocations") or []) if x}
        if not have:
            out["location"] = {"result": "unknown", "why": "location not entered"}
        else:
            out["location"] = {
                "result": "within" if have & wanted else "outside",
                "entered": sub.get("location", ""),
                "limit": sorted(cons.get("locations") or []),
            }
    return out


def _hold_skills(must: dict[str, Any], held: dict[str, dict[str, str]]) -> dict[str, Any]:
    """TS-E1-10: skills an open client question names are `unknown` with that question, carry no
    flag or note, and leave the must-have credit (they count neither for nor against)."""
    from app.audit.musthave import CREDIT
    from app.audit.open_questions import reason

    out = {**must, "skills": []}
    held_names = set()
    for v in must.get("skills", []):
        q = held.get(f"skill:{v['skill']}")
        if q and v["verdict"] != "met":  # CV evidence stands; only a doubt or a gap is held
            held_names.add(v["skill"])
            v = {
                "skill": v["skill"],
                "verdict": "unknown",
                "quote": "",
                "why": reason(q),
                "openQuestion": q["id"],
            }
        out["skills"].append(v)
    scored = [v for v in out["skills"] if not v.get("openQuestion")]
    out["credit"] = sum(CREDIT[v["verdict"]] for v in scored) / len(scored) if scored else 1.0
    keep = lambda f: not any(f.endswith(f": {s}") for s in held_names)  # noqa: E731
    out["flags"] = [f for f in must.get("flags", []) if keep(f)]
    if "notes" in must:
        out["notes"] = [n for n in must["notes"] if keep(n)]
    waiting = ", ".join(sorted(held_names))
    out["why"] = "; ".join(x for x in [must.get("why", ""), f"waiting for the client: {waiting}"] if x)
    return out


# --- 4. score and the whole audit ---------------------------------------------------------------------
def _deductions(name: str, weight: float, credit: float, why: str) -> list[dict[str, Any]]:
    lost = round(weight * (1 - credit), 1)
    return [{"check": name, "points": lost, "why": why}] if lost > 0 else []


def audit_submission(
    sub: dict[str, Any],
    req: dict[str, Any],
    as_of: date | None = None,
    cfg: AuditConfig | None = None,
    extra_checks: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One audit result. `extra_checks`: {name: {"credit": 0..1, "why": str, ...}} from later stories."""
    cfg = cfg or AuditConfig()
    as_of = as_of or datetime.now().date()
    base = {
        "auditVersion": AUDIT_VERSION,
        "submissionRef": sub.get("externalRef"),
        "requirementRef": sub.get("requirementRef"),
        "submittedAt": sub.get("atsCreatedAt"),  # scorecards count by submission date (TS-E7-05)
        "recruiterEmail": (sub.get("submittedBy") or {}).get("recruiterEmail", ""),
        "cvFileSha256": (sub.get("cvParse") or {}).get("fileSha256"),
    }
    created = _created(sub)
    historical = created is None or created < cfg.live_from  # before the audit went live (BR-13)
    base["historical"] = historical
    cv = cv_check(sub, cfg)
    if cv["result"] == "pending":
        return {**base, "status": "pending", "cv": cv}
    if cv["result"] == "invalid_no_cv":  # BR-13: invalid, not scored, no model call, to the lead
        return {
            **base,
            "status": "invalid_no_cv",
            "cv": cv,
            "score": None,
            "toReview": not historical,
            "countsForRecruiter": not historical,
            "flags": ["missing: CV"],
        }

    comp = completeness(sub)
    fit = constraint_fit(sub, requirement_constraints(req), as_of)
    # TS-E1-10: a point the client has not clarified yet is not held against the submission.
    from app.audit.musthave import mandatory_skills
    from app.audit.open_questions import affected, reason

    held = affected(req, mandatory_skills(req))
    for point, q in held.items():
        if point in fit and fit[point]["result"] != "within":  # a clear pass stands; only doubt is held
            fit[point] = {"result": "unknown", "why": reason(q), "openQuestion": q["id"]}
    scored = [v for v in fit.values() if not v.get("openQuestion")]
    fit_credit = sum(FIT_CREDIT[v["result"]] for v in scored) / len(scored) if scored else 1.0
    checks: dict[str, dict[str, Any]] = {
        "completeness": {
            "credit": comp["credit"],
            "missing": comp["missing"],
            "why": "missing: " + ", ".join(comp["missing"]) if comp["missing"] else "",
        },
        "constraint_fit": {
            "credit": fit_credit,
            "items": fit,
            "why": "; ".join(f"{k}: {v['result']}" for k, v in fit.items() if v["result"] != "within"),
        },
    }
    checks.update(extra_checks or {})
    if checks.get("must_have") and any(p.startswith("skill:") for p in held):
        checks["must_have"] = _hold_skills(checks["must_have"], held)

    weights = {k: w for k, w in cfg.weights.items() if k in checks}
    total = sum(weights.values())
    score = round(100 * sum(w * checks[k]["credit"] for k, w in weights.items()) / total) if total else None
    deductions = [
        d
        for k, w in weights.items()
        for d in _deductions(k, 100 * w / total, checks[k]["credit"], checks[k].get("why", ""))
    ]

    flags = [f"missing: {m}" for m in comp["missing"]]
    flags += [f"{k}: outside" for k, v in fit.items() if v["result"] == "outside"]
    notes: list[str] = []  # TS-E7-08: open to a lead's override, but not a reason to queue
    for name in extra_checks or {}:
        chk = checks[name]  # after any TS-E1-10 adjustment
        flags += chk.get("flags", [])
        notes += chk.get("notes", [])
    actions = [cv["action"]] if cv.get("action") else []
    status = (
        "incomplete" if comp["missing"] else ("flagged" if flags or score < cfg.review_below else "clean")
    )
    return {
        **base,
        "status": status,
        "cv": cv,
        "score": score,
        "checks": checks,
        "deductions": deductions,
        "flags": flags + notes,
        "actions": actions,
        "toReview": not historical and (status != "clean" or score < cfg.review_below),
        "countsForRecruiter": not historical,
        "pendingChecks": sorted(k for k in cfg.weights if k not in checks),
    }
