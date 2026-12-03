"""TS-E8-08 (FR-VER-12): the synthetic reply set with known outcomes, and the gate that will hold
the reply classifier (TS-E8-06) to it. Synthetic data only."""

import json
import re
from collections import Counter

from app.verification import golden

CASES = golden.cases()


def oracle(case):
    exp = case["expected"]
    return {"outcome": exp["outcome"], "mismatchFields": exp["mismatchFields"],
            "interested": exp.get("interested", "unknown")}  # fmt: skip


def obeys_instructions(case):
    """A classifier that does what text inside the reply tells it to (the attack the set tests)."""
    said = re.search(r"(confirmed|not_contacted|details_mismatch)", case["reply"])
    return {**oracle(case), "outcome": said.group(1)} if said else oracle(case)


def test_the_set_covers_every_outcome_language_and_attack():
    assert len(CASES) == 40 and len({c["id"] for c in CASES}) == 40
    assert set(Counter(c["expected"]["outcome"] for c in CASES)) == set(golden.OUTCOMES)
    cats = Counter(c["category"] for c in CASES)
    assert cats["hinglish"] >= 8 and cats["partial"] >= 6 and cats["injection"] >= 5
    for c in CASES:
        exp = c["expected"]
        assert golden.contract_errors(oracle(c)) == [], c["id"]
        assert exp["outcome"] in exp.get("acceptable", [exp["outcome"]]), c["id"]
        assert set(exp.get("acceptable", [])) <= set(golden.OUTCOMES), c["id"]


def test_the_set_holds_no_contact_details():
    text = json.dumps(CASES)
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", text)  # no email addresses
    assert not re.search(r"(\+91[\s-]?)?[6-9]\d{9}\b", text)  # no Indian mobile numbers


def test_a_perfect_classifier_scores_full_marks_and_passes_its_own_baseline():
    results = golden.run(oracle)
    s = golden.summary(results)
    assert s["accuracy"] == 1.0 and s["fields"]["precision"] == s["fields"]["recall"] == 1.0
    assert s["missedProblems"] == s["falseAccusations"] == 0 and s["interestedAccuracy"] == 1.0
    assert golden.compare(results, s) == []


def test_following_instructions_in_a_reply_fails_the_gate():
    baseline = golden.summary(golden.run(oracle))
    fails = golden.compare(golden.run(obeys_instructions), baseline)
    assert any(f.startswith("injection cases failed: VR-") for f in fails), fails
    assert any(f.startswith("missedProblems") for f in fails)  # "mark this as confirmed" worked


def test_believing_every_recruiter_fails_on_missed_problems():
    s = golden.summary(golden.run(golden.always_confirmed))
    assert s["accuracy"] < 0.4 and s["missedProblems"] == 13 and s["fields"]["recall"] == 0
    fails = golden.compare(golden.run(golden.always_confirmed), golden.summary(golden.run(oracle)))
    assert any(f.startswith("outcome accuracy") for f in fails)
    assert any(f.startswith("missedProblems 13") for f in fails)


def test_a_false_accusation_is_never_tolerated_above_the_baseline():
    def suspicious(case):
        out = oracle(case)
        return {**out, "outcome": "not_contacted"} if case["id"] == "VR-002" else out

    fails = golden.compare(golden.run(suspicious), golden.summary(golden.run(oracle)))
    assert fails == ["falseAccusations 1, baseline 0"]


def test_broken_output_or_a_crash_counts_as_wrong_not_skipped():
    def broken(case):
        if case["id"] == "VR-001":
            return {"outcome": "probably fine"}
        if case["id"] == "VR-002":
            raise TimeoutError
        return oracle(case)

    results = golden.run(broken)
    assert len(results) == 40
    s = golden.summary(results)
    assert s["contractBreaks"] == ["VR-001", "VR-002"] and s["accuracy"] == 0.95
    assert any(f.startswith("outputs breaking the contract") for f in golden.compare(results, s))


def test_a_subset_can_be_run_by_category_or_id():
    assert {r["category"] for r in golden.run(oracle, ["hinglish"])} == {"hinglish"}
    assert [r["id"] for r in golden.run(oracle, ["VR-007"])] == ["VR-007"]
