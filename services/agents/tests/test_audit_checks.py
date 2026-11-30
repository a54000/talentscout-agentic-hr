"""TS-E7-02: constraint fit, completeness (BR-13) and the quality score. Rules only, no model."""

from datetime import date

import pytest

from app.audit.checks import AuditConfig, audit_submission, constraint_fit, requirement_constraints
from app.connector.mapping import candidate_doc
from app.synthetic.generate import REQUIREMENTS, Generator

AS_OF = date(2026, 11, 30)
REQ = {
    "externalRef": "ats:7",
    "constraints": {"budgetMaxLpa": 30, "noticeMaxDays": 60, "locations": ["Pune"]},
}


def sub(**over):
    base = {
        "externalRef": "ats:1",
        "requirementRef": "ats:7",
        "sourceHash": "h1",
        "submittedBy": {"recruiterEmail": "rec1@example.com"},
        "currentTitle": "Java Developer",
        "totalExperienceYears": 6,
        "noticeDays": 30,
        "servingNotice": False,
        "expectedCtcLpa": 24,
        "location": "Pune",
        "preferredLocations": [],
        "cv": {"filename": "a.docx", "url": "/uploads/a.docx"},
        "cvParse": {"status": "parsed", "fileSha256": "f1"},
        "atsCreatedAt": "2026-12-02 10:00:00",  # after the audit went live,
    }
    return {**base, **over}


def test_expected_ctc_above_the_budget_is_outside():
    out = audit_submission(sub(expectedCtcLpa=34), REQ, AS_OF)
    assert out["checks"]["constraint_fit"]["items"]["ctc"] == {
        "result": "outside",
        "entered": 34,
        "limit": 30,
    }
    assert "ctc: outside" in out["flags"] and out["status"] == "flagged"


def test_the_score_is_the_weighted_checks_and_every_deduction_names_its_check():
    cfg = AuditConfig(weights={"constraint_fit": 30, "completeness": 10})
    out = audit_submission(sub(expectedCtcLpa=34, location=""), REQ, AS_OF, cfg)
    fit = out["checks"]["constraint_fit"]["credit"]  # ctc outside 0, notice within 1, location unknown 0.5
    comp = out["checks"]["completeness"]["credit"]  # 1 of 5 required fields missing
    assert fit == pytest.approx(0.5) and comp == pytest.approx(0.8)
    assert out["score"] == round(100 * (30 * fit + 10 * comp) / 40)
    assert {d["check"] for d in out["deductions"]} == {"constraint_fit", "completeness"}
    assert sum(d["points"] for d in out["deductions"]) == pytest.approx(100 - out["score"], abs=1)
    assert all(d["why"] for d in out["deductions"])
    assert out["pendingChecks"] == []


def test_checks_not_built_yet_are_listed_and_do_not_lower_the_score():
    out = audit_submission(sub(), REQ, AS_OF)
    assert out["score"] == 100 and out["status"] == "clean" and not out["toReview"]
    assert out["pendingChecks"] == ["detail_accuracy", "duplicates", "must_have"]


@pytest.mark.parametrize(
    "cv, parse, reason",
    [
        (None, None, "no_cv_attached"),
        (
            {"filename": "a.pdf", "url": "/uploads/a.pdf"},
            {"status": "not_available", "reason": "file_missing"},
            "file_missing",
        ),
    ],
)
def test_no_cv_file_is_invalid_with_no_score_and_goes_to_the_lead(cv, parse, reason):
    out = audit_submission(sub(cv=cv, cvParse=parse), REQ, AS_OF)
    assert (out["status"], out["score"], out["toReview"]) == ("invalid_no_cv", None, True)
    assert out["cv"]["reason"] == reason and "checks" not in out  # nothing else ran: no model either
    assert out["countsForRecruiter"] is True


def test_submissions_before_the_go_live_date_are_history_not_in_the_queue_or_scorecards():
    lost = sub(
        cvParse={"status": "not_available", "reason": "file_missing"}, atsCreatedAt="2026-05-20 09:00:00"
    )
    out = audit_submission(lost, REQ, AS_OF)
    assert out["status"] == "invalid_no_cv" and out["historical"] and out["cv"]["fileLost"]
    assert (out["toReview"], out["countsForRecruiter"]) == (False, False)
    never = audit_submission(sub(cv=None, cvParse=None, atsCreatedAt="2026-05-20 09:00:00"), REQ, AS_OF)
    assert never["cv"] == {"result": "invalid_no_cv", "reason": "no_cv_attached", "fileLost": False}
    assert (never["historical"], never["toReview"], never["countsForRecruiter"]) == (True, False, False)
    flagged_old = audit_submission(sub(expectedCtcLpa=34, atsCreatedAt="2026-11-29 10:00:00"), REQ, AS_OF)
    assert flagged_old["status"] == "flagged" and not flagged_old["toReview"]  # still audited, not queued
    assert audit_submission(sub(atsCreatedAt=None), REQ, AS_OF)["historical"]  # no date: treated as history
    new = audit_submission(sub(cv=None, cvParse=None), REQ, AS_OF)  # from the go-live date: the full rule
    assert (new["historical"], new["toReview"], new["countsForRecruiter"]) == (False, True, True)


def test_an_unreadable_cv_is_valid_and_asks_for_a_readable_copy():
    out = audit_submission(sub(cvParse={"status": "needs_review", "reason": "no_text"}), REQ, AS_OF)
    assert out["status"] == "clean" and out["actions"] == ["readable_cv_needed"]
    assert out["cv"] == {"result": "unreadable", "reason": "no_text", "action": "readable_cv_needed"}


def test_a_cv_not_parsed_yet_waits():
    assert audit_submission(sub(cvParse=None), REQ, AS_OF)["status"] == "pending"


def test_serving_notice_counts_by_last_working_day_and_recruiter_constraints_win():
    cons = requirement_constraints(
        {
            "constraints": {"noticeMaxDays": 30},
            "analysis": {"constraints": {"notice_max_days": 90, "locations": ["Pune"]}},
        }
    )
    assert cons["noticeMaxDays"] == 30 and cons["locations"] == ["Pune"]  # JD fills only what is not entered
    soon = constraint_fit({"servingNotice": True, "lastWorkingDay": "--12-15"}, cons, AS_OF)["notice"]
    late = constraint_fit({"servingNotice": True, "lastWorkingDay": "--01-30"}, cons, AS_OF)["notice"]
    assert soon["result"] == "within" and late["result"] == "outside"
    assert (
        constraint_fit({"location": "Gurugram"}, {"locations": ["Gurgaon"]}, AS_OF)["location"]["result"]
        == "within"
    )


def test_on_the_labelled_synthetic_set_rules_agree_with_the_labels():
    gen = Generator(42, AS_OF).run()
    labels = {lab["syntheticKey"]: lab for lab in gen.audit_labels}
    reqs = {
        k: {
            "constraints": {
                "budgetMaxLpa": v["budget"],
                "noticeMaxDays": v["notice"],
                "locations": [v["location"]],
            }
        }
        for k, v in REQUIREMENTS.items()
    }
    checked = 0
    for i, row in enumerate(r for r in gen.rows if r["syntheticKey"] in labels):
        doc = candidate_doc({**row, "id": i + 1, "requirement_id": 7}, "h")
        doc["cvParse"] = {"status": "parsed", "fileSha256": "f"} if row["cvText"] else {}
        if not row["cvText"]:
            doc["cv"] = None
        out = audit_submission(doc, reqs[row["requirementKey"]], AS_OF)
        lab = labels[row["syntheticKey"]]
        want = lab["expected"]["status"]
        if want in ("invalid_no_cv", "incomplete"):  # what rules alone can decide (TS-E7-02)
            assert out["status"] == want, (lab["scenario"], out["flags"])
            assert set(lab["expected"]["flags"]) <= set(out["flags"]), (lab["scenario"], out["flags"])
        elif lab["scenario"] == "clean":
            assert out["status"] == "clean", (lab["scenario"], out["flags"], out["deductions"])
        checked += 1
    assert checked == len(labels) == 55
