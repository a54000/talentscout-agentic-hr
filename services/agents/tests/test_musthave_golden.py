"""TS-E7-07: the must-have check on skills in other words or absent, scored against labels."""

import json
import re

import pytest

from app.audit import golden_musthave as gm
from app.audit import musthave as mh
from app.llm.router import LLMResult


class Model:
    """Stand-in model; `answer(skill, kind, cv)` -> (verdict, quote)."""

    def __init__(self, answer):
        self.answer, self.current, self.cases = answer, "", {c["id"]: c for c in gm.cases()}

    def complete(self, request):
        prompt = request.messages[0]["content"]
        skills = json.loads(re.search(r"Skills \(use exactly these names\): (\[.*\])", prompt).group(1))
        cv = prompt.split("<cv>\n", 1)[1].rsplit("\n</cv>", 1)[0]
        kinds = self.cases[self.current]["kinds"]
        out = []
        for s in skills:
            verdict, quote = self.answer(s, kinds[s], cv)
            out.append({"name": s, "verdict": verdict, "quote": quote})
        return LLMResult(json.dumps({"skills": out}), "fake", "fake", 0, 0, 0.0)


def careful(skill, kind, cv):
    if kind == "other":
        line = next(ln.strip("- ").rstrip(".") for ln in cv.splitlines() if gm.OTHER_WORDS[skill][:30] in ln)
        return "met", line
    return "not_met", ""


def overclaims(skill, kind, cv):
    return "met", f"Expert in {skill}"


def test_every_case_tests_what_its_label_says():
    cases = gm.cases()
    assert len(cases) == 24
    kinds = [k for c in cases for k in c["kinds"].values()]
    assert {k: kinds.count(k) for k in ("named", "other", "absent")} == {
        "named": 48,
        "other": 49,
        "absent": 47,
    }
    for phrase in gm.OTHER_WORDS.values():  # an "other words" line never names any skill
        assert not [s for s in gm.OTHER_WORDS if mh.names_skill(phrase, s)], phrase


def test_named_skills_are_settled_from_the_cv_and_only_the_rest_reach_the_model():
    asked = []

    def spy(skill, kind, cv):
        asked.append(kind)
        return careful(skill, kind, cv)

    results = gm.run(Model(spy))
    assert set(asked) == {"other", "absent"} and len(asked) == 96
    assert all(r["verdict"] == "met" and r["source"] == "cv_text" for r in results if r["kind"] == "named")


def test_a_careful_model_is_scored_correctly_and_other_words_count_as_met_inferred():
    results = gm.run(Model(careful))
    s = gm.summary(results)
    assert s["falseMetRate"] == 0 and s["accuracy"] == 1.0
    # TS-E7-08: a correct "met" whose quote is in the CV but describes the skill in other words is
    # "met (inferred)", shown with the quote (before: downgraded to unknown, more for leads to check).
    assert s["otherMetRate"] == 1.0 and s["otherUnknownRate"] == 0.0


def test_a_model_that_pastes_one_line_for_every_skill_gets_no_inferred_met():
    def one_line(skill, kind, cv):
        return "met", "Mentored two junior engineers and ran weekly design reviews"

    s = gm.summary(gm.run(Model(one_line)))
    assert s["falseMetRate"] == 0 and s["otherMetRate"] == 0


def test_the_gate_fails_if_a_rule_change_lets_a_model_claim_skills_the_cv_does_not_show(monkeypatch):
    baseline = gm.summary(gm.run(Model(careful)))
    today = gm.compare(gm.run(Model(overclaims)), baseline)
    assert not any("false 'met'" in f for f in today)  # today's rule blocks every false claim

    def trusting_ground(reply, skills, text):  # a loosened rule: take the model's word for it
        given = {i["name"]: i for i in reply.get("skills", [])}
        return [{"skill": s, "verdict": given[s]["verdict"], "quote": given[s]["quote"]} for s in skills]

    monkeypatch.setattr(mh, "ground", trusting_ground)
    fails = gm.compare(gm.run(Model(overclaims)), baseline)
    assert any("false 'met' on absent skills" in f for f in fails)


@pytest.mark.skipif(not gm.RECORDING_PATH.exists(), reason="no recorded model replies yet (run on the Mac)")
def test_recorded_model_replies_are_at_or_above_the_baseline():
    from app.audit.golden import ReplayRouter

    fails = gm.compare(gm.run(ReplayRouter(gm.load_recording())), json.loads(gm.BASELINE_PATH.read_text()))
    assert fails == [], fails
