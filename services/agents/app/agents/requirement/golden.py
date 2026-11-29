"""Golden JD evaluation for the Requirement agent (TS-E1-07).

- `run(router)` analyses the 10 golden JDs and scores each: status, attempts, must-have recall and
  precision against the labels (spike-style name matching).
- `RecordingRouter` saves a real model's replies per JD (on the Mac, with Ollama);
  `ReplayRouter` plays them back, so CI can check the agent's code without a model.
- `compare(results, baseline)` fails when mean recall drops more than 10 points, or fewer JDs are
  schema-valid, than in the committed baseline.

Synthetic JDs only; the recorded replies contain no personal data.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.agents.requirement.agent import analyse
from app.llm.router import LLMRequest, LLMResult

DATA = Path(__file__).resolve().parents[3] / "tests" / "data"
GOLDEN_PATH = DATA / "golden_jds.json"
BASELINE_PATH = DATA / "requirement_eval_baseline.json"
RECORDING_PATH = DATA / "requirement_eval_replies.json"
MAX_RECALL_DROP = 0.10
UC001_IDS = {j["id"] for j in json.loads(GOLDEN_PATH.read_text()) if j.get("uc001")}


def golden() -> list[dict[str, Any]]:
    return json.loads(GOLDEN_PATH.read_text())


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9/+#]", "", value.lower())


def hit(label: str, names: list[str]) -> bool:
    """Same matching as the model spike: one name contains the other ('REST' ~ 'REST API')."""
    a = norm(label)
    return any(a and norm(n) and (a in norm(n) or norm(n) in a) for n in names)


@dataclass
class JdResult:
    id: str
    status: str
    attempts: int
    recall: float
    precision: float
    extra: list[str]
    removed: list[str]
    seconds: float
    errors: list[str]


class RecordingRouter:
    """Wraps a real router and keeps every reply text, per golden JD."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.current = ""
        self.replies: dict[str, list[str]] = {}

    def complete(self, request: LLMRequest) -> LLMResult:
        result = self.inner.complete(request)
        self.replies.setdefault(self.current, []).append(result.text)
        return result


class ReplayRouter:
    """Answers with the recorded replies for the current JD, in order. Out of replies = the agent
    asked for more repairs than the real model needed, which the gate reports as a failure."""

    def __init__(self, recording: dict[str, Any]) -> None:
        self.model = recording.get("model", "recorded")
        self.replies = recording["replies"]
        self.current = ""
        self._used: dict[str, int] = {}

    def complete(self, request: LLMRequest) -> LLMResult:
        n = self._used.get(self.current, 0)
        replies = self.replies.get(self.current, [])
        self._used[self.current] = n + 1
        text = replies[n] if n < len(replies) else "{}"  # an invalid reply: no answer was recorded
        return LLMResult(text, "replay", self.model, 0, 0, 0.0)


def run(router: Any, only: list[str] | None = None) -> list[JdResult]:
    results = []
    for jd in golden():
        if only and jd["id"] not in only:
            continue
        if hasattr(router, "current"):
            router.current = jd["id"]
        started = time.monotonic()
        out = analyse(jd["text"], router, ats_title=jd["title"])
        got = [s.name for s in out.analysis.must_have] if out.analysis else []
        matched = [g for g in got if any(hit(m, [g]) for m in jd["must"])]
        results.append(
            JdResult(
                id=jd["id"],
                status=out.status,
                attempts=out.attempts,
                recall=sum(hit(m, got) for m in jd["must"]) / len(jd["must"]),
                precision=len(matched) / len(got) if got else 0.0,
                extra=sorted(set(got) - set(matched)),
                removed=out.removed,
                seconds=round(time.monotonic() - started, 1),
                errors=out.errors,
            )
        )
    return results


def summary(results: list[JdResult]) -> dict[str, Any]:
    n = len(results) or 1
    return {
        "valid": sum(r.status == "analysed" for r in results),
        "total": len(results),
        "recall": round(sum(r.recall for r in results) / n, 4),
        "precision": round(sum(r.precision for r in results) / n, 4),
        "uc001_recall": next((r.recall for r in results if r.id in UC001_IDS), None),
        "per_jd": {r.id: {"recall": round(r.recall, 4), "precision": round(r.precision, 4)} for r in results},
    }


def compare(results: list[JdResult], baseline: dict[str, Any]) -> list[str]:
    """Reasons the gate fails (empty = pass)."""
    now = summary(results)
    fails = []
    if now["recall"] < baseline["recall"] - MAX_RECALL_DROP - 1e-9:
        fails.append(
            f"mean recall {now['recall']:.0%} is more than {MAX_RECALL_DROP:.0%} below "
            f"the baseline {baseline['recall']:.0%}"
        )
    if now["valid"] < baseline["valid"]:
        fails.append(f"{now['valid']}/{now['total']} schema-valid, baseline {baseline['valid']}")
    if baseline.get("uc001_recall") == 1 and now["uc001_recall"] not in (None, 1):
        fails.append(f"UC-001 recall {now['uc001_recall']:.0%}, must stay 100%")
    return fails


def as_json(results: list[JdResult]) -> list[dict[str, Any]]:
    return [asdict(r) for r in results]
