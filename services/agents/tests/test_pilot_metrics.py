"""TS-E6-06: pilot metrics for the results report. Synthetic records, counts only."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.dashboard import MemoryDashboardStore
from app.pilot_metrics import audit_metrics, period_metrics, pilot_periods, render, verification_metrics

IST = ZoneInfo("Asia/Kolkata")
T0 = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)


class Store(MemoryDashboardStore):
    def __init__(self, audits=(), decisions=(), messages=(), **kw):
        super().__init__(**kw)
        self._audits, self._decisions, self._messages = list(audits), list(decisions), list(messages)

    def audits(self, start, end):
        return [a for a in self._audits if start <= a["auditedAt"] < end]

    def audit_decisions(self, refs):
        return [d for d in self._decisions if d["submissionRef"] in refs]

    def verification_messages(self, start, end):
        return [m for m in self._messages if start <= m["sentAt"] < end]


def test_audit_timing_reads_ats_offsets_and_local_times():
    audited = T0 + timedelta(hours=10)

    def before(**delta):
        return (audited - timedelta(**delta)).isoformat()

    local = (audited - timedelta(minutes=30)).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")
    audits = [
        # PostgreSQL value with an offset: 40 minutes before the audit
        {"submissionRef": "a", "submittedAt": before(minutes=40), "auditedAt": audited},
        # Local (IST) time without an offset: 30 minutes before the audit
        {"submissionRef": "b", "submittedAt": local, "auditedAt": audited, "flags": ["experience: mismatch"]},
        # 3 hours late
        {"submissionRef": "c", "submittedAt": before(hours=3), "auditedAt": audited,
         "flags": ["duplicate"], "status": "invalid_no_cv"},
        # No usable submission time: not counted in KPI-7
        {"submissionRef": "d", "submittedAt": "#VALUE!", "auditedAt": audited},
    ]  # fmt: skip
    decisions = [{"submissionRef": "b", "decision": "accept"}, {"submissionRef": "c", "decision": "override"}]
    m = audit_metrics(audits, decisions, IST)
    assert (m["audited"], m["auditedTimed"], m["auditedWithinHour"]) == (4, 3, 2)
    assert m["auditedWithinHourRate"] == round(2 / 3, 4)
    assert (m["flagged"], m["flagDecisions"], m["flagsConfirmed"], m["auditPrecision"]) == (2, 2, 1, 0.5)
    assert m["missingCv"] == 1


def test_verification_response_and_false_submissions():
    msgs = [{"outcome": "confirmed"}, {"outcome": "not_contacted"}, {"outcome": "wrong_role"},
            {"replyId": "r1"}, {}, {}, {}, {}]  # fmt: skip
    m = verification_metrics(msgs)
    assert (m["sent"], m["answered"], m["responseRate"]) == (8, 4, 0.5)
    assert (m["falseSubmissions"], m["falseSubmissionRate"]) == (2, round(2 / 3, 4))


def test_empty_period_has_no_rates():
    m = verification_metrics([])
    assert m["responseRate"] is None and m["falseSubmissionRate"] is None
    assert audit_metrics([], [], IST)["auditPrecision"] is None


def test_periods_and_report_split_by_week():
    periods = pilot_periods(date(2026, 12, 15), 2)
    assert [p[0] for p in periods] == ["Week 1", "Week 2", "Pilot total"]
    assert periods[1][1] == T0 + timedelta(weeks=1) and periods[2][2] == T0 + timedelta(weeks=2)

    day1, day8, day9 = (T0 + timedelta(days=n) for n in (1, 8, 9))
    run = {"status": "completed", "createdAt": day1, "endedAt": day1 + timedelta(minutes=4),
           "evidence": {"claims": 20, "supported": 19}, "usage": {}}  # fmt: skip
    approval = {"kind": "shortlist", "createdAt": day1,
                "decisions": [{"decision": "approve"}] * 4 + [{"decision": "reject"}]}  # fmt: skip
    store = Store(
        runs=[run], approvals=[approval],
        audits=[{"submissionRef": "x", "submittedAt": day8.isoformat(),
                 "auditedAt": day8 + timedelta(minutes=5)}],
        messages=[{"sentAt": day9, "outcome": "confirmed"}, {"sentAt": day9}],
    )  # fmt: skip
    rows = [(label, s, e, period_metrics(store, s, e, IST)) for label, s, e in periods]
    week1, week2, total = (r[3] for r in rows)
    assert week1["dashboard"]["acceptanceRate"] == 0.8 and week2["dashboard"]["runs"] == 0
    assert week1["audit"]["audited"] == 0 and week2["audit"]["auditedWithinHour"] == 1
    assert total["verification"]["responseRate"] == 0.5

    text = render(rows)
    assert "| Measure | Week 1 | Week 2 | Pilot total | Target |" in text
    assert (
        "| KPI-3 Recruiter acceptance of suggested profiles | 80.0% (4/5) | n/a (0) | 80.0% (4/5) | 80%+ |"
        in text
    )
    assert "| KPI-2 Evidence accuracy (claims with a CV quote) | 95.0% (19/20) |" in text
    assert "Week 1: 2026-12-15 to 2026-12-21" in text
