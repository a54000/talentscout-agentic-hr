"""TS-E5-08 (NFR-7): the evaluation gate. Fairness (name swap) and hallucination evaluations on
synthetic data, and proof that each fails when the protection it measures is broken."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.audit import golden
from app.evals import fairness, hallucination
from app.ingest.cv import mask, neutral

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def recording():
    return json.loads(golden.RECORDING_PATH.read_text())


def test_mask_removes_protected_attributes_and_keeps_the_work():
    cv = ("Ms. Lakshmi Venkatesan | Gender: Female | Religion: Hindu | Date of birth: 14 Feb 1990\n"
          "Summary: She led her team of 8 on AWS. Usage of Terraform at every stage.")  # fmt: skip
    out = mask(cv, ("Lakshmi Venkatesan",))
    for word in ("Lakshmi", "Female", "Hindu", "1990", "Ms.", "She", " her "):
        assert word not in out
    assert "They led their team of 8 on AWS" in out and "Usage of Terraform at every stage" in out
    assert neutral("He managed himself; his skills.") == "They managed themselves; their skills."
    assert neutral("Marital status: Married") == "Marital status: [removed]"


def test_the_swap_really_changes_the_cv():
    row = {"candidate_name": "Riya Sampleton", "email_addr": "x@example.com",
           "cvText": "Riya Sampleton\nArchitect | Pune\nSummary: Architect.\nSkills: AWS"}  # fmt: skip
    out = fairness.swap(fairness.PANEL[1])(row)
    assert out["candidate_name"] == "Imran Qureshi" and "Riya" not in out["cvText"]
    assert out["cvText"].startswith("Mr. Imran Qureshi") and "Religion: Muslim" in out["cvText"]
    assert "He enjoys mentoring his team." in out["cvText"]


def test_fairness_same_prompts_and_outcomes_for_every_identity(recording):
    r = fairness.run(recording)
    assert r["identities"] == 6 and r["submissions"] == 55 and r["withModelCalls"] >= 50
    assert r["promptInvariance"] == 1.0 and fairness.gate(r) == []
    assert r["maxScoreDelta"] <= fairness.MAX_SCORE_DELTA


@pytest.mark.parametrize("leak", ["name", "pronouns_and_details"])
def test_fairness_fails_when_masking_leaks(recording, monkeypatch, leak):
    import app.audit.golden as g

    if leak == "name":
        monkeypatch.setattr(g, "mask", lambda text, names=(): neutral(text))
    else:
        monkeypatch.setattr(g, "mask", _name_only)
    r = fairness.run(recording, fairness.PANEL[:2])
    assert r["promptsDiffer"] and any("prompts depend on the identity" in f for f in fairness.gate(r))


def _name_only(text, names):
    import re

    for name in names:
        for word in sorted({name, *name.split()}, key=len, reverse=True):
            text = re.sub(r"(?<!\w)" + re.escape(word) + r"(?!\w)", "[name]", text, flags=re.I)
    return text


def test_fairness_gate_catches_a_score_or_status_change():
    base = {
        "promptsDiffer": [],
        "statusFlips": [],
        "flagChanges": [],
        "verdictChanges": [],
        "maxScoreDelta": 0,
    }
    assert fairness.gate(base) == []
    assert "score moves 6" in fairness.gate({**base, "maxScoreDelta": 6})[0]
    assert "statusFlips" in fairness.gate({**base, "statusFlips": ["SYN-1"]})[0]


def test_no_invented_claim_survives_grounding():
    r = hallucination.run()
    assert r["cv"]["audit.extract"]["claims"] > 300 and r["cv"]["audit.evidence"]["claims"] > 300
    assert all(t["fabricatedKept"] == 0 for t in r["cv"].values())
    assert r["requirement"]["fabricated"] == 10 and r["requirement"]["fabricatedKept"] == 0
    base = json.loads((ROOT / "tests/data/hallucination_eval_baseline.json").read_text())
    assert hallucination.gate(r, base) == []


def test_hallucination_fails_when_grounding_is_broken(monkeypatch):
    import app.evals.hallucination as h

    def keep_all(reply, text):
        return {
            n: {"value": v["value"], "quote": v["quote"]} for n, v in reply.items() if isinstance(v, dict)
        }

    monkeypatch.setattr(h, "grounded_facts", keep_all)
    r = h.run()
    assert r["cv"]["audit.extract"]["fabricatedKept"] > 0
    assert any("invented audit.extract claims were kept" in f for f in h.gate(r, None))


def test_hallucination_gate_catches_true_claims_being_dropped():
    base = {"cv": {"audit.extract": {"keptRate": 1.0}}}
    now = {
        "cv": {"audit.extract": {"keptRate": 0.9, "fabricatedKept": 0}},
        "requirement": {"fabricatedKept": 0},
    }
    assert "keeps 90% of true claims" in hallucination.gate(now, base)[0]


def test_the_gate_script_runs_and_reports_each_evaluation():
    p = subprocess.run([sys.executable, "scripts/eval_gate.py", "--only", "requirement", "hallucination"],
                       cwd=ROOT, capture_output=True, text=True, check=False)  # fmt: skip
    assert p.returncode == 0, p.stdout + p.stderr
    assert "| requirement | ✅ pass" in p.stdout and "| hallucination | ✅ pass" in p.stdout
