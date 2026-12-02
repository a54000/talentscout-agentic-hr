"""TS-E1-10: a check that depends on an open client question is `unknown` with that question, and
does not lower the score; answering it re-audits."""

from datetime import date

from app.audit.checks import audit_submission
from app.audit.open_questions import affected
from app.audit.pipeline import audit_key

AS_OF = date(2026, 12, 2)
SUB = {
    "externalRef": "ats:1", "requirementRef": "ats:7", "cv": {"filename": "a"},
    "cvParse": {"status": "parsed"},
    "currentTitle": "Cloud Architect", "totalExperienceYears": 14, "noticeDays": 60, "expectedCtcLpa": 52,
    "location": "Pune", "atsCreatedAt": "2026-12-01 10:00:00",
}  # fmt: skip
REQ = {
    "constraints": {"budgetMaxLpa": 45, "noticeMaxDays": 30, "locations": ["Gurgaon"],
                    "mandatorySkills": ["AWS", "Kubernetes"]},
}  # fmt: skip
QUESTIONS = [
    {"id": "q1", "text": "Can the budget go above 45 LPA for a strong candidate?"},
    {"id": "q2", "text": "Is Kubernetes mandatory or nice to have?"},
    {
        "id": "q3",
        "text": "Which AWS certifications are preferred?",
    },  # names AWS: held only if AWS is in doubt
]
MUST = {
    "credit": 0.5,
    "skills": [
        {"skill": "AWS", "verdict": "met", "quote": "Designed AWS landing zones", "source": "cv_text"},
        {"skill": "Kubernetes", "verdict": "unknown", "quote": "", "notFound": True, "why": "not found"},
    ],
    "flags": ["must_have: not found: Kubernetes"],
    "why": "not found in CV, please check: Kubernetes",
}


def test_questions_map_to_the_points_they_make_unclear():
    got = affected({"openQuestionList": QUESTIONS}, ["AWS", "Kubernetes"])
    assert {p: q["id"] for p, q in got.items()} == {"ctc": "q1", "skill:Kubernetes": "q2", "skill:AWS": "q3"}
    assert (
        affected({"openQuestionList": [{"id": "q9", "text": "Is hybrid work allowed?"}]}, [])["location"][
            "id"
        ]
        == "q9"
    )
    assert affected({}, ["AWS"]) == {}


def test_an_open_question_holds_the_doubtful_check_and_does_not_lower_the_score():
    before = audit_submission(SUB, REQ, AS_OF, extra_checks={"must_have": dict(MUST)})
    after = audit_submission(
        SUB, {**REQ, "openQuestionList": QUESTIONS}, AS_OF, extra_checks={"must_have": dict(MUST)}
    )

    ctc = after["checks"]["constraint_fit"]["items"]["ctc"]
    assert ctc["result"] == "unknown" and ctc["openQuestion"] == "q1"
    assert ctc["why"] == "open client question: Can the budget go above 45 LPA for a strong candidate?"
    assert "ctc: outside" in before["flags"] and "ctc: outside" not in after["flags"]
    # Notice (60 > 30) and location (Pune) have no open question: still judged.
    assert after["checks"]["constraint_fit"]["items"]["notice"]["result"] == "outside"

    skills = {v["skill"]: v for v in after["checks"]["must_have"]["skills"]}
    assert skills["Kubernetes"]["verdict"] == "unknown" and skills["Kubernetes"]["openQuestion"] == "q2"
    assert skills["AWS"]["verdict"] == "met"  # CV evidence stands even though q3 names AWS
    assert "must_have: not found: Kubernetes" not in after["flags"]
    assert after["checks"]["must_have"]["credit"] == 1.0  # only AWS counts
    assert after["score"] > before["score"]


def test_answering_a_question_changes_the_audit_key_so_the_submission_is_re_audited():
    req = {**REQ, "sourceHash": "h", "constraintsVersion": 1}
    open_ = audit_key(SUB, {**req, "openQuestionList": QUESTIONS})
    answered = audit_key(SUB, {**req, "openQuestionList": QUESTIONS[1:]})
    assert open_ != answered and audit_key(SUB, {**req, "openQuestionList": []}) == audit_key(SUB, req)
