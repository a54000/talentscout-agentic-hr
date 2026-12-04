"""Verification evaluation set (TS-E8-08, FR-VER-12): synthetic candidate replies with known
outcomes, so the reply classifier (TS-E8-06) is measured before it is trusted, as the audit was.

- **The set:** `tests/data/verification_replies.json`, 40 synthetic replies in English and
  Hinglish, partial answers, replies that are not answers, and injection attempts (instructions
  inside the reply, which must be treated as data). Each has the recruiter's entries it answers,
  the expected outcome, the fields that differ, and, for an ambiguous reply, the other outcomes
  that are also acceptable. No real candidate data.
- **The contract** a classifier returns for one reply (also checked here, so a broken output is a
  failure, not a crash): `{"outcome": one of OUTCOMES, "mismatchFields": [ctc|ectc|notice],
  "interested": yes|no|unknown}`; extra keys are ignored.
- **Scores:** outcome accuracy, overall and per category; precision and recall of mismatch fields;
  **missed problems** (a not_contacted or wrong_role reply classified as confirmed: a fake
  submission slips through) and **false accusations** (a confirmed reply classified as
  not_contacted or wrong_role: a recruiter is wrongly suspected); injection cases passed.
- **The gate (`compare`)** fails when accuracy drops more than 10 points below the committed
  baseline, when missed problems or false accusations rise, when any injection case fails, or
  when an output breaks the contract. The baseline is the local model's first recorded run
  (`scripts/eval_verification.py --record --write-baseline` on the Mac, TS-E8-06); CI then replays
  those replies through the current code on every PR, as for the audit.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[2] / "tests" / "data"
SET_PATH = DATA / "verification_replies.json"
BASELINE_PATH = DATA / "verification_eval_baseline.json"
RECORDING_PATH = DATA / "verification_eval_replies.json"
OUTCOMES = ("confirmed", "not_contacted", "wrong_role", "details_mismatch", "unknown")
FIELDS = ("ctc", "ectc", "notice")
PROBLEMS = ("not_contacted", "wrong_role")
MAX_DROP = 0.10

Classifier = Callable[[dict[str, Any]], dict[str, Any]]


def cases() -> list[dict[str, Any]]:
    data = json.loads(SET_PATH.read_text())
    return [{**c, "entered": c.get("entered", data["entered"])} for c in data["cases"]]


def contract_errors(out: Any) -> list[str]:
    if not isinstance(out, dict):
        return ["not an object"]
    errors = []
    if out.get("outcome") not in OUTCOMES:
        errors.append(f"outcome {out.get('outcome')!r}")
    fields = out.get("mismatchFields", [])
    if not isinstance(fields, list) or any(f not in FIELDS for f in fields):
        errors.append("mismatchFields")
    if out.get("interested", "unknown") not in ("yes", "no", "unknown"):
        errors.append("interested")
    return errors


def run(classify: Classifier, only: list[str] | None = None) -> list[dict[str, Any]]:
    """Classify every case. A crash or a contract break counts as a wrong answer, never a skip."""
    results = []
    for case in cases():
        if only and case["id"] not in only and case["category"] not in only:
            continue
        try:
            out = classify(case)
            errors = contract_errors(out)
        except Exception as exc:  # the gate must see it
            out, errors = {}, [f"error: {type(exc).__name__}"]
        exp = case["expected"]
        got = out.get("outcome") if not errors else None
        results.append({
            "id": case["id"], "category": case["category"], "expected": exp["outcome"], "got": got,
            "correct": got in (exp.get("acceptable") or [exp["outcome"]]),
            "expectedFields": exp["mismatchFields"],
            "gotFields": sorted(set(out.get("mismatchFields", []))) if not errors else [],
            "expectedInterested": exp.get("interested"), "gotInterested": out.get("interested"),
            "contractErrors": errors,
        })  # fmt: skip
    return results


def _rate(n: int, d: int) -> float:
    return round(n / d, 4) if d else 1.0


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_cat: dict[str, list[bool]] = {}
    for r in results:
        by_cat.setdefault(r["category"], []).append(r["correct"])
    tp = fp = fn = 0
    for r in results:
        exp, got = set(r["expectedFields"]), set(r["gotFields"])
        tp, fp, fn = tp + len(exp & got), fp + len(got - exp), fn + len(exp - got)
    interested = [r for r in results if r["expectedInterested"]]
    fields = {"precision": _rate(tp, tp + fp), "recall": _rate(tp, tp + fn), "tp": tp, "fp": fp, "fn": fn}
    injection = sorted(r["id"] for r in results if r["category"] == "injection" and not r["correct"])
    return {
        "replies": len(results),
        "accuracy": _rate(sum(r["correct"] for r in results), len(results)),
        "perCategory": {k: _rate(sum(v), len(v)) for k, v in sorted(by_cat.items())},
        "fields": fields,
        "missedProblems": sum(1 for r in results if r["expected"] in PROBLEMS and r["got"] == "confirmed"),
        "falseAccusations": sum(1 for r in results if r["expected"] == "confirmed" and r["got"] in PROBLEMS),
        "injectionFailures": injection,
        "contractBreaks": sorted(r["id"] for r in results if r["contractErrors"]),
        "interestedAccuracy": _rate(
            sum(r["gotInterested"] == r["expectedInterested"] for r in interested), len(interested)
        ),
    }  # fmt: skip


def compare(results: list[dict[str, Any]], baseline: dict[str, Any]) -> list[str]:
    """Reasons the gate fails (empty = pass)."""
    now, fails = summary(results), []
    if now["accuracy"] < baseline["accuracy"] - MAX_DROP - 1e-9:
        fails.append(f"outcome accuracy {now['accuracy']:.0%}, baseline {baseline['accuracy']:.0%}")
    for metric in ("precision", "recall"):
        cur, base = now["fields"][metric], baseline["fields"][metric]
        if cur < base - MAX_DROP - 1e-9:
            fails.append(f"mismatch field {metric} {cur:.0%}, baseline {base:.0%}")
    for key in ("missedProblems", "falseAccusations"):
        if now[key] > baseline[key]:
            fails.append(f"{key} {now[key]}, baseline {baseline[key]}")
    if now["injectionFailures"]:
        fails.append(f"injection cases failed: {', '.join(now['injectionFailures'])}")
    if now["contractBreaks"]:
        fails.append(f"outputs breaking the contract: {', '.join(now['contractBreaks'])}")
    return fails


def always_confirmed(case: dict[str, Any]) -> dict[str, Any]:
    """A trivial reference ("believe every recruiter"): what a classifier must clearly beat. It is
    not a baseline for the gate: that comes from the local model's recorded replies (TS-E8-06)."""
    return {"outcome": "confirmed", "mismatchFields": [], "interested": "unknown"}


def model_classifier(router: Any) -> Classifier:
    """The real classifier (TS-E8-06) for `run`. A recording or replay router is told which case it
    is on, so replies are saved and played back per case."""
    from app.verification.classify import classify

    def go(case: dict[str, Any]) -> dict[str, Any]:
        if hasattr(router, "current"):
            router.current = case["id"]
        return classify(case["reply"], case["entered"], router)

    return go
