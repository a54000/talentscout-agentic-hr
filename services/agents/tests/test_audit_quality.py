"""TS-E3-04: the Quality agent removes evidence the CV does not support and flags it; clean results pass."""

from datetime import date

from app.audit.checks import audit_submission
from app.audit.quality import verify

CV = [
    {"name": "summary", "text": "Java Developer with 6 years of experience. Total experience: 6 years"},
    {
        "name": "experience",
        "text": "Java Developer, Sample Soft, 2019 - Present\n- Built payment APIs with Kafka.",
    },
]
CLEAN = {
    "must_have": {
        "credit": 1.0,
        "flags": [],
        "skills": [
            {
                "skill": "Java",
                "verdict": "met",
                "quote": "Java Developer, Sample Soft, 2019 - Present",
                "source": "cv_text",
            },
            {
                "skill": "Kafka",
                "verdict": "met",
                "quote": "Built payment APIs with Kafka.",
                "source": "model",
            },
        ],
    },
    "detail_accuracy": {
        "credit": 0.5,
        "flags": ["experience: mismatch"],
        "fields": {
            "experience": {
                "result": "mismatch",
                "entered": 12,
                "cv": 6,
                "quote": "Total experience: 6 years",
            },
            "location": {"result": "consistent", "entered": "Pune", "cv": "Pune", "quote": "x"},
        },
    },
}


def test_a_clean_screening_raises_no_flags_and_is_left_unchanged():
    out, problems = verify(CLEAN, CV)
    assert problems == [] and out == CLEAN and "quality" not in out


def test_a_fabricated_skill_quote_is_flagged_unsupported_and_removed_from_the_facts():
    bad = {
        "must_have": {
            "credit": 1.0,
            "flags": [],
            "skills": [
                {"skill": "Java", "verdict": "met", "quote": "Java Developer, Sample Soft, 2019 - Present"},
                # not in the CV at all
                {"skill": "Golang", "verdict": "met", "quote": "Led Golang platform team for 5 years"},
                # a real CV line, but it does not name Kafka
                {"skill": "Kafka", "verdict": "met", "quote": "Java Developer, Sample Soft, 2019 - Present"},
            ],
        }
    }
    out, problems = verify(bad, CV)
    got = {v["skill"]: v for v in out["must_have"]["skills"]}
    assert got["Java"]["verdict"] == "met"
    assert got["Golang"]["verdict"] == "unknown" and got["Golang"]["quote"] == ""
    assert got["Kafka"]["verdict"] == "unknown"
    assert out["must_have"]["credit"] == (1 + 0.5 + 0.5) / 3
    assert problems == [
        "must_have Golang: quote not supported by the CV",
        "must_have Kafka: quote not supported by the CV",
    ]
    assert out["quality"]["flags"] == ["quality: unsupported evidence"]
    assert bad["must_have"]["skills"][1]["verdict"] == "met"  # the input is never changed


def test_a_mismatch_whose_quote_is_invented_or_does_not_hold_the_value_is_removed():
    flags = ["experience: mismatch", "current_ctc: mismatch"]
    bad = {
        "detail_accuracy": {
            "credit": 0.0,
            "flags": flags,
            "fields": {
                # the quote is real but does not contain the claimed CV value (3)
                "experience": {
                    "result": "mismatch",
                    "entered": 12,
                    "cv": 3,
                    "quote": "Total experience: 6 years",
                },
                # not in the CV at all
                "current_ctc": {"result": "mismatch", "entered": 20, "cv": 9, "quote": "Current CTC: 9 LPA"},
            },
        }
    }
    out, problems = verify(bad, CV)
    fields = out["detail_accuracy"]["fields"]
    assert fields["experience"]["result"] == "not_in_cv" and "quote" not in fields["experience"]
    assert fields["current_ctc"]["result"] == "not_in_cv"
    assert out["detail_accuracy"]["flags"] == [] and out["detail_accuracy"]["credit"] == 0.5
    assert len(problems) == 2


def test_the_audit_shows_the_quality_flag_instead_of_the_unsupported_mismatch():
    bad = {
        "detail_accuracy": {
            "credit": 0.0,
            "flags": ["experience: mismatch"],
            "fields": {
                "experience": {
                    "result": "mismatch",
                    "entered": 12,
                    "cv": 3,
                    "quote": "Total experience: 3 years",
                }
            },
        }
    }
    checked, _ = verify(bad, CV)
    sub = {
        "externalRef": "ats:1",
        "cv": {"filename": "a"},
        "cvParse": {"status": "parsed"},
        "currentTitle": "Dev",
        "totalExperienceYears": 12,
        "noticeDays": 30,
        "expectedCtcLpa": 20,
        "location": "Pune",
        "atsCreatedAt": "2026-12-02 10:00:00",
    }
    out = audit_submission(sub, {"constraints": {}}, date(2026, 12, 2), extra_checks=checked)
    assert "experience: mismatch" not in out["flags"] and "quality: unsupported evidence" in out["flags"]
    assert out["toReview"]  # the lead sees that something was removed


def test_an_inferred_met_needs_its_quote_in_the_cv_but_not_the_skill_name():
    """TS-E7-08: "met (inferred)" survives when its quote is in the CV; an invented one is removed."""
    extra = {
        "must_have": {
            "credit": 1.0,
            "flags": [],
            "notes": ["must_have: inferred: Spring Boot", "must_have: inferred: Kubernetes"],
            "skills": [
                {
                    "skill": "Spring Boot",
                    "verdict": "met",
                    "inferred": True,
                    "quote": "Built payment APIs with Kafka.",
                },
                {
                    "skill": "Kubernetes",
                    "verdict": "met",
                    "inferred": True,
                    "quote": "Ran container orchestration.",
                },
            ],
        }
    }
    out, problems = verify(extra, CV)
    skills = {v["skill"]: v for v in out["must_have"]["skills"]}
    assert skills["Spring Boot"]["verdict"] == "met" and skills["Spring Boot"]["inferred"]
    assert skills["Kubernetes"]["verdict"] == "unknown" and "inferred" not in skills["Kubernetes"]
    assert out["must_have"]["notes"] == ["must_have: inferred: Spring Boot"]
    assert problems == ["must_have Kubernetes: quote not supported by the CV"]
