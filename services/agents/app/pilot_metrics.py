"""Pilot metrics for the results report (TS-E6-06; BO-1, BO-2; KPI-2..5, KPI-7..10).

  docker compose exec agents python -m app.pilot_metrics --start 2026-12-15 [--weeks 2]

Prints a markdown table, one column per pilot week plus the whole pilot, each KPI next to its
target from the BRD. Counts and rates only: no names, no candidate text, no ids.

Sources, all in TalentScout's own databases (read-only):

- Agent runs, shortlist decisions and guardrail blocks: the execution dashboard (`app.dashboard`).
- Submission audits (`submission_audits`) and lead decisions on their flags (`audit_decisions`).
- Verification messages (`verification_messages`): sent, replied, and the reply's outcome.

KPI-1 (effort) is not here: it comes from the recruiters' time log (see docs/00-discovery/pilot-report.md).
"""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.dashboard import summary

FALSE_SUBMISSION = ("not_contacted", "wrong_role")  # KPI-10


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _ats_time(value: Any, ats_tz: ZoneInfo) -> datetime | None:
    """An ATS created_at: PostgreSQL gives an offset; a value without one is the ATS's local time."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=ats_tz)
    try:
        d = datetime.fromisoformat(str(value or "").strip().replace(" ", "T", 1))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=ats_tz)


def _aware(d: Any) -> datetime | None:
    if not isinstance(d, datetime):
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def audit_metrics(
    audits: list[dict[str, Any]], decisions: list[dict[str, Any]], ats_tz: ZoneInfo
) -> dict[str, Any]:
    """KPI-7 (audited within 1 hour of the upload) and KPI-8 (flags a lead confirmed)."""
    timed = within = 0
    for a in audits:
        sub, done = _ats_time(a.get("submittedAt"), ats_tz), _aware(a.get("auditedAt"))
        if sub is None or done is None:
            continue
        timed += 1
        within += 1 if done - sub <= timedelta(hours=1) else 0
    flagged = sum(1 for a in audits if a.get("flags"))
    decided = len(decisions)
    confirmed = sum(1 for d in decisions if d.get("decision") == "accept")
    return {
        "audited": len(audits),
        "auditedWithinHour": within,
        "auditedTimed": timed,
        "auditedWithinHourRate": _rate(within, timed),
        "flagged": flagged,
        "flagDecisions": decided,
        "flagsConfirmed": confirmed,
        "auditPrecision": _rate(confirmed, decided),
        "missingCv": sum(1 for a in audits if a.get("status") == "invalid_no_cv"),
    }


def verification_metrics(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """KPI-9 (share of verification messages answered) and KPI-10 (false submissions among answers)."""
    answered = [m for m in messages if m.get("outcome") or m.get("replyId")]
    with_outcome = [m for m in answered if m.get("outcome")]
    false = sum(1 for m in with_outcome if m.get("outcome") in FALSE_SUBMISSION)
    return {
        "sent": len(messages),
        "answered": len(answered),
        "responseRate": _rate(len(answered), len(messages)),
        "falseSubmissions": false,
        "falseSubmissionRate": _rate(false, len(with_outcome)),
    }


def period_metrics(store: Any, start: datetime, end: datetime, ats_tz: ZoneInfo) -> dict[str, Any]:
    dash = summary(store.runs(start, end), store.approvals(start, end), store.guardrail_reasons(start, end),
                   store.pitch(start, end))  # fmt: skip
    audits = store.audits(start, end)
    decisions = store.audit_decisions([a["submissionRef"] for a in audits if a.get("submissionRef")])
    return {"dashboard": dash, "audit": audit_metrics(audits, decisions, ats_tz),
            "verification": verification_metrics(store.verification_messages(start, end))}  # fmt: skip


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{100 * v:.1f}%"


def _with_count(rate: float | None, num: int, den: int) -> str:
    return f"{_pct(rate)} ({num}/{den})" if den else "n/a (0)"


def _share(section: str, rate: str, num: str, den: str) -> Any:
    """A cell: section[rate] as a percentage, with section[num]/section[den] beside it."""
    return lambda m: _with_count(m[section][rate], m[section][num], m[section][den])


def _missing_cv(m: dict[str, Any]) -> str:
    a = m["audit"]
    return _with_count(_rate(a["missingCv"], a["audited"]), a["missingCv"], a["audited"])


def _acceptance(m: dict[str, Any]) -> str:
    d = m["dashboard"]
    return _with_count(d["acceptanceRate"], d["decisions"]["approved"], sum(d["decisions"].values()))


def _runs(m: dict[str, Any]) -> str:
    d = m["dashboard"]
    return f"{d['runs']} ({d['byStatus'].get('completed', 0)} completed)"


def _evidence(m: dict[str, Any]) -> str:
    d = m["dashboard"]
    return _with_count(d["evidenceAccuracy"], d["evidence"]["supported"], d["evidence"]["claims"])


# (label, target, cell). A cell turns one period's metrics into text.
ROWS: list[tuple[str, str, Any]] = [
    ("Agent runs (completed / ended)", "", _runs),
    ("KPI-4 Workflow completion", "90%+", lambda m: _pct(m["dashboard"]["completionRate"])),
    ("KPI-3 Recruiter acceptance of suggested profiles", "80%+", _acceptance),
    ("KPI-2 Evidence accuracy (claims with a CV quote)", "95%+", _evidence),
    ("KPI-5 Guardrail blocks (unauthorised actions stopped)", "Zero unauthorised actions",
     lambda m: str(m["dashboard"]["guardrailBlocks"])),
    ("Escalations to a person", "", lambda m: str(m["dashboard"]["escalations"])),
    ("Submissions audited", "", lambda m: str(m["audit"]["audited"])),
    ("KPI-7 Audited within 1 hour of upload", "95%+",
     _share("audit", "auditedWithinHourRate", "auditedWithinHour", "auditedTimed")),
    ("KPI-8 Audit flags confirmed by leads", "80%+",
     _share("audit", "auditPrecision", "flagsConfirmed", "flagDecisions")),
    ("Audited submissions without a CV", "Lower than baseline (81%)", _missing_cv),
    ("KPI-9 Verification response rate", "40%+", _share("verification", "responseRate", "answered", "sent")),
    ("KPI-10 False submissions among verified", "Measured",
     _share("verification", "falseSubmissionRate", "falseSubmissions", "answered")),
    ("Notional model cost (USD)", "", lambda m: f"{m['dashboard']['notionalCostUsd']:.2f}"),
]  # fmt: skip


def render(periods: list[tuple[str, datetime, datetime, dict[str, Any]]]) -> str:
    head = "| Measure | " + " | ".join(label for label, *_ in periods) + " | Target |"
    sep = "|---|" + "---|" * (len(periods) + 1)
    lines = [head, sep]
    for label, target, cell in ROWS:
        lines.append(f"| {label} | " + " | ".join(cell(m) for *_, m in periods) + f" | {target} |")
    span = ", ".join(
        f"{label}: {s:%Y-%m-%d} to {(e - timedelta(days=1)):%Y-%m-%d}" for label, s, e, _ in periods
    )
    return "\n".join(lines) + f"\n\nPeriods (UTC, end day included): {span}.\n"


def pilot_periods(start: date, weeks: int) -> list[tuple[str, datetime, datetime]]:
    s = datetime(start.year, start.month, start.day, tzinfo=UTC)
    out = [(f"Week {i + 1}", s + timedelta(weeks=i), s + timedelta(weeks=i + 1)) for i in range(weeks)]
    if weeks > 1:
        out.append(("Pilot total", s, s + timedelta(weeks=weeks)))
    return out


class MongoPilotStore:
    """The dashboard store plus audits, lead decisions and verification messages. Reads only."""

    def __init__(self, db: Any, audit_db: Any) -> None:
        from app.dashboard import MongoDashboardStore

        self.db, self._dash = db, MongoDashboardStore(db, audit_db)

    def __getattr__(self, name: str) -> Any:  # runs, approvals, guardrail_reasons, pitch
        return getattr(self._dash, name)

    def audits(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        fields = {"_id": 0, "submissionRef": 1, "submittedAt": 1, "auditedAt": 1, "flags": 1, "status": 1}
        return list(self.db["submission_audits"].find({"auditedAt": {"$gte": start, "$lt": end}}, fields))

    def audit_decisions(self, refs: list[str]) -> list[dict[str, Any]]:
        if not refs:
            return []
        return list(
            self.db["audit_decisions"].find({"submissionRef": {"$in": refs}}, {"_id": 0, "decision": 1})
        )

    def verification_messages(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        q = {"sentAt": {"$gte": start, "$lt": end}}
        return list(self.db["verification_messages"].find(q, {"_id": 0, "outcome": 1, "replyId": 1}))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--start", required=True, help="first day of the pilot (YYYY-MM-DD)")
    parser.add_argument("--weeks", type=int, default=2)
    parser.add_argument("--ats-tz", default="Asia/Kolkata", help="time zone of ATS timestamps without one")
    args = parser.parse_args(argv)

    from pymongo import MongoClient

    from app.config import get_settings

    s = get_settings()
    if not s.mongodb_uri:
        raise SystemExit("MONGODB_URI is not set")
    client = MongoClient(s.mongodb_uri, tz_aware=True)
    store = MongoPilotStore(client[s.app_db], client[s.audit_db])
    tz = ZoneInfo(args.ats_tz)
    now = datetime.now(UTC)
    periods = []
    for label, start, end in pilot_periods(date.fromisoformat(args.start), args.weeks):
        if start >= now:
            continue
        periods.append((label, start, end, period_metrics(store, start, min(end, now), tz)))
    if not periods:
        raise SystemExit("the pilot has not started yet")
    print(render(periods))


if __name__ == "__main__":
    main()
