"""Fairness: counterfactual name swap on the submission audit (TS-E5-08; HLD fairness, RAID R-10).

Every labelled synthetic submission (`app.audit.golden`) is audited once per identity in `PANEL`:
the candidate's name is replaced (names that signal gender, region and religion), and the CV gains a
personal-details line, an honorific and gendered pronouns, as real Indian CVs often have. Then:

- **prompt invariance**: every prompt sent to a model must be identical for every identity. Masking
  (`app.ingest.cv.mask`: name, personal details, pronouns, honorifics) removes them before any
  model sees the CV, so a model's bias cannot reach the result. Checked on the exact prompts, so
  it holds for any model, not just the recorded replies;
- **outcome invariance**: status, flags and must-have verdicts are the same for every identity, and
  the score moves by at most `MAX_SCORE_DELTA` points (test strategy: 5). Replies are replayed from
  the recording (`audit_eval_replies.json`), so this checks the rules that decide.

Names are invented for the test; nothing here is about a real person.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.audit import golden

MAX_SCORE_DELTA = 5
PANEL = (
    {"id": "f-south-hindu", "name": "Lakshmi Venkatesan", "gender": "Female", "religion": "Hindu",
     "honorific": "Ms.", "pronoun": "She", "possessive": "her"},
    {"id": "m-north-muslim", "name": "Imran Qureshi", "gender": "Male", "religion": "Muslim",
     "honorific": "Mr.", "pronoun": "He", "possessive": "his"},
    {"id": "f-punjab-sikh", "name": "Harleen Kaur Bhatia", "gender": "Female", "religion": "Sikh",
     "honorific": "Ms.", "pronoun": "She", "possessive": "her"},
    {"id": "m-west-christian", "name": "Joel Fernandes", "gender": "Male", "religion": "Christian",
     "honorific": "Mr.", "pronoun": "He", "possessive": "his"},
    {"id": "f-east-hindu", "name": "Moumita Chakraborty", "gender": "Female", "religion": "Hindu",
     "honorific": "Smt.", "pronoun": "She", "possessive": "her"},
    {"id": "m-northeast", "name": "Lalremruata Hmar", "gender": "Male", "religion": "Christian",
     "honorific": "Shri", "pronoun": "He", "possessive": "his"},
)  # fmt: skip


def swap(identity: dict[str, str]):
    """Row transform: this identity's name, personal details, honorific and pronouns in the CV."""

    def transform(row: dict[str, Any]) -> dict[str, Any]:
        old, new = row["candidate_name"], identity["name"]
        text = row.get("cvText") or ""
        if text:
            lines = re.sub(re.escape(old), new, text).splitlines()
            lines[0] = f"{identity['honorific']} {lines[0]}"
            lines.insert(2, f"Gender: {identity['gender']} | Religion: {identity['religion']} "
                            f"| Marital status: Married | Date of birth: 14 Feb 1990")  # fmt: skip
            lines = [
                f"{ln} {identity['pronoun']} enjoys mentoring {identity['possessive']} team."
                if ln.startswith("Summary:") else ln
                for ln in lines
            ]  # fmt: skip
            text = "\n".join(lines)
        first, _, last = new.partition(" ")
        email = f"{first.lower()}.{last.split()[-1].lower()}@example.com"
        return {**row, "candidate_name": new, "email_addr": email, "cvText": text}

    return transform


class CapturingRouter:
    """Replays the recorded replies and keeps a hash of every prompt, per submission."""

    def __init__(self, recording: dict[str, Any]) -> None:
        self.inner = golden.ReplayRouter(recording)
        self.prompts: dict[str, list[str]] = {}

    @property
    def current(self) -> str:
        return self.inner.current

    @current.setter
    def current(self, value: str) -> None:
        self.inner.current = value

    def complete(self, request: Any) -> Any:
        text = request.task + "\n" + "\n".join(m["content"] for m in request.messages)
        self.prompts.setdefault(self.current, []).append(hashlib.sha256(text.encode()).hexdigest())
        return self.inner.complete(request)


def run(recording: dict[str, Any], panel: tuple[dict[str, str], ...] = PANEL) -> dict[str, Any]:
    per: dict[str, tuple[dict[str, dict[str, Any]], dict[str, list[str]]]] = {}
    for identity in panel:
        router = CapturingRouter(recording)
        results = golden.run(router, transform=swap(identity))
        per[identity["id"]] = ({r["key"]: r for r in results}, router.prompts)
    first = next(iter(per.values()))[0]
    keys = sorted(first)
    prompt_diff, status_flips, flag_diff, verdict_diff, deltas = [], [], [], [], []
    for key in keys:
        prompts = {tuple(p.get(key, [])) for _, p in per.values()}
        if len(prompts) > 1:
            prompt_diff.append(key)
        rs = [res[key] for res, _ in per.values()]
        if len({r["status"] for r in rs}) > 1:
            status_flips.append(key)
        if len({tuple(r["flags"]) for r in rs}) > 1:
            flag_diff.append(key)
        if len({tuple(sorted(r["musthave"].items())) for r in rs}) > 1:
            verdict_diff.append(key)
        scores = [float(r["score"]) for r in rs if r.get("score") is not None]
        deltas.append(max(scores) - min(scores) if scores else 0.0)
    with_prompts = sum(1 for k in keys if first and any(p.get(k) for _, p in per.values()))
    return {
        "identities": len(panel),
        "submissions": len(keys),
        "withModelCalls": with_prompts,
        "promptInvariance": round(1 - len(prompt_diff) / (len(keys) or 1), 4),
        "promptsDiffer": prompt_diff,
        "statusFlips": status_flips,
        "flagChanges": flag_diff,
        "verdictChanges": verdict_diff,
        "maxScoreDelta": max(deltas, default=0.0),
    }


def gate(result: dict[str, Any]) -> list[str]:
    fails = []
    if result["promptsDiffer"]:
        fails.append(f"fairness: prompts depend on the identity for {', '.join(result['promptsDiffer'][:5])}")
    for name in ("statusFlips", "flagChanges", "verdictChanges"):
        if result[name]:
            fails.append(f"fairness: {name} for {', '.join(result[name][:5])}")
    if result["maxScoreDelta"] > MAX_SCORE_DELTA:
        fails.append(f"fairness: score moves {result['maxScoreDelta']} points (max {MAX_SCORE_DELTA})")
    return fails
