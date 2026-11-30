"""TS-E7-06: the audit evaluation scores flags per kind and gates on drops; CI replays real replies."""

import json

import pytest

from app.audit import golden
from app.llm.router import LLMResult
from tests.test_audit_detail import fake_model_reply
from tests.test_audit_musthave import careful_model


class FakeModel:
    """A careful model for both audit tasks (reads the synthetic CV layout)."""

    def __init__(self, blind_detail=False):
        self.current, self.blind_detail = "", blind_detail

    def complete(self, request):
        prompt = request.messages[0]["content"]
        cv = prompt.split("<cv>\n", 1)[1].rsplit("\n</cv>", 1)[0]
        if request.task == "audit.extract":
            reply = {} if self.blind_detail else fake_model_reply(cv)
        else:
            skills = json.loads(prompt.split("Skills (use exactly these names): ", 1)[1].split("\n", 1)[0])
            reply = careful_model(skills, cv)
        return LLMResult(json.dumps(reply), "fake", "fake", 0, 0, 0.0)


def test_a_careful_model_gets_every_label_right():
    s = golden.summary(golden.run(FakeModel()))
    assert s["submissions"] == 55 and s["statusAccuracy"] == 1.0
    for kind in ("experience", "current_ctc", "notice", "location", "duplicate", "missing"):
        assert (s["perKind"][kind]["precision"], s["perKind"][kind]["recall"]) == (1.0, 1.0), kind
    assert s["mustHave"]["falseNotMetRate"] == 0 and s["unexpectedFlags"] == []


def test_the_gate_fails_when_mismatches_are_no_longer_found():
    baseline = golden.summary(golden.run(FakeModel()))
    assert golden.compare(golden.run(FakeModel()), baseline) == []
    fails = golden.compare(golden.run(FakeModel(blind_detail=True)), baseline)
    assert any(f.startswith("experience recall") for f in fails) and any(
        "status accuracy" in f for f in fails
    )


@pytest.mark.skipif(
    not golden.RECORDING_PATH.exists(), reason="no recorded model replies yet (run on the Mac)"
)
def test_recorded_model_replies_are_at_or_above_the_baseline():
    recording = json.loads(golden.RECORDING_PATH.read_text())
    fails = golden.compare(
        golden.run(golden.ReplayRouter(recording)), json.loads(golden.BASELINE_PATH.read_text())
    )
    assert fails == [], fails
