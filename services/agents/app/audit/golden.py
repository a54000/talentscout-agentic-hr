"""Golden audit evaluation (TS-E7-06, FR-AUD-10): the whole submission audit on the 55 labelled
synthetic submissions (TS-E2-01), scored against their labels.

- Every submission goes through the same code as live: CV sections masked as TS-E2-07 stores them,
  rules (TS-E7-02), detail accuracy (TS-E7-01) and must-have evidence (TS-E3-03) on the model,
  duplicates (TS-E7-03).
- Scores: status accuracy; precision and recall per flag kind (experience, current CTC, notice,
  location mismatch; duplicate; missing field or CV); must-have: every synthetic CV holds all the
  requirement's mandatory skills, so any `not_met` is a false flag and `met` is the recall.
- `RecordingRouter` saves a real model's replies per submission and task (on the Mac);
  `ReplayRouter` plays them back so CI checks the code without a model.
- `compare` fails when precision or recall of a flag kind drops more than 10 points below the
  committed baseline, or status accuracy does.

Synthetic data only: the recorded replies contain no personal data.
"""

from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path
from typing import Any

from app.audit.checks import audit_submission
from app.audit.detail import detail_accuracy
from app.audit.duplicates import duplicate_check, find_duplicates
from app.audit.musthave import must_have
from app.connector.mapping import candidate_doc
from app.ingest.cv import mask, sections
from app.llm.router import LLMRequest, LLMResult

DATA = Path(__file__).resolve().parents[2] / "tests" / "data"
BASELINE_PATH = DATA / "audit_eval_baseline.json"
RECORDING_PATH = DATA / "audit_eval_replies.json"
AS_OF = date(2026, 11, 30)
SEED = 42
MAX_DROP = 0.10
KINDS = ("experience", "current_ctc", "notice", "location", "duplicate", "missing")


def flag_kind(flag: str) -> str | None:
    if flag.endswith(": mismatch"):
        kind = flag.split(":")[0]
        return kind if kind in KINDS else "other_mismatch"
    if flag == "duplicate":
        return "duplicate"
    if flag.startswith("missing:"):
        return "missing"
    return None


class RecordingRouter:
    """Wraps a real router and keeps every reply text, per submission and task."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.current, self.replies = inner, "", {}

    def complete(self, request: LLMRequest) -> LLMResult:
        result = self.inner.complete(request)
        self.replies[f"{self.current}|{request.task}"] = result.text
        return result


class ReplayRouter:
    def __init__(self, recording: dict[str, Any]) -> None:
        self.model, self.replies, self.current = recording.get("model", "recorded"), recording["replies"], ""

    def complete(self, request: LLMRequest) -> LLMResult:
        return LLMResult(
            self.replies.get(f"{self.current}|{request.task}", "{}"), "replay", self.model, 0, 0, 0.0
        )


def dataset(
    transform: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Submissions shaped as the connector and CV parser store them, requirements, labels by ref.
    `transform(row) -> row` rewrites each synthetic row first (the fairness name swap, TS-E5-08)."""
    from app.synthetic.generate import REQUIREMENTS, Generator

    gen = Generator(SEED, AS_OF).run()
    golden_jds = {j["id"]: j for j in json.loads((DATA / "golden_jds.json").read_text())}
    labels = {lab["syntheticKey"]: lab for lab in gen.audit_labels}
    req_ids = {key: 100 + i for i, key in enumerate(sorted(REQUIREMENTS))}
    reqs = {
        f"ats:{req_ids[k]}": {
            "externalRef": f"ats:{req_ids[k]}",
            "sourceHash": "golden",
            "constraints": {
                "budgetMaxLpa": v["budget"],
                "noticeMaxDays": v["notice"],
                "locations": [v["location"]],
                "mandatorySkills": golden_jds[v["jd"]]["must"],
            },
        }
        for k, v in REQUIREMENTS.items()
    }
    subs, by_ref = [], {}
    for i, row in enumerate((r for r in gen.rows if r["syntheticKey"] in labels), 1):
        row = transform(row) if transform else row
        doc = candidate_doc(
            {**row, "id": 5000 + i, "requirement_id": req_ids[row["requirementKey"]]}, f"g{i}"
        )
        if row["cvText"]:
            secs = [
                {"name": s["name"], "text": mask(s["text"], (row["candidate_name"],))}
                for s in sections(row["cvText"])
            ]
            doc["cvParse"] = {"status": "parsed", "fileSha256": f"golden{i}", "sections": secs}
        else:
            doc["cv"] = None
        doc["syntheticKey"] = row["syntheticKey"]
        subs.append(doc)
        by_ref[doc["externalRef"]] = labels[row["syntheticKey"]]
    return subs, reqs, by_ref


def run(router: Any, only: list[str] | None = None, transform: Any = None) -> list[dict[str, Any]]:
    subs, reqs, labels = dataset(transform)
    dups = find_duplicates(
        subs, lambda s: " ".join(x["text"] for x in (s.get("cvParse") or {}).get("sections", []))
    )
    out = []
    for sub in subs:
        lab = labels[sub["externalRef"]]
        if only and lab["scenario"] not in only and sub["syntheticKey"] not in only:
            continue
        router.current = sub["syntheticKey"]
        req = reqs[sub["requirementRef"]]
        extra: dict[str, Any] = {}
        started = time.monotonic()
        secs = (sub.get("cvParse") or {}).get("sections")
        if secs:
            extra["detail_accuracy"] = detail_accuracy(sub, secs, router)
            extra["must_have"] = must_have(req, secs, router)
        extra["duplicates"] = duplicate_check(dups[sub["externalRef"]])
        result = audit_submission(sub, req, AS_OF, extra_checks=extra)
        verdicts = (extra.get("must_have") or {}).get("skills", [])
        out.append(
            {
                "key": sub["syntheticKey"],
                "scenario": lab["scenario"],
                "expectedStatus": lab["expected"]["status"],
                "status": result["status"],
                "expectedFlags": sorted(lab["expected"]["flags"]),
                "flags": sorted(result["flags"]),
                "musthave": {
                    v: sum(1 for x in verdicts if x["verdict"] == v) for v in ("met", "unknown", "not_met")
                },
                "score": result.get("score"),
                "seconds": round(time.monotonic() - started, 1),
            }
        )
    return out


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    kinds: dict[str, dict[str, int]] = {k: {"tp": 0, "fp": 0, "fn": 0} for k in KINDS}
    for r in results:
        want = {flag_kind(f) for f in r["expectedFlags"]} - {None}
        got = {flag_kind(f) for f in r["flags"]} - {None}
        for k in KINDS:
            kinds[k]["tp"] += k in want and k in got
            kinds[k]["fp"] += k in got and k not in want
            kinds[k]["fn"] += k in want and k not in got
    per_kind = {}
    for k, c in kinds.items():
        if c["tp"] + c["fp"] + c["fn"]:
            per_kind[k] = {
                "precision": round(c["tp"] / (c["tp"] + c["fp"]), 4) if c["tp"] + c["fp"] else 1.0,
                "recall": round(c["tp"] / (c["tp"] + c["fn"]), 4) if c["tp"] + c["fn"] else 1.0,
                **c,
            }
    skills = {v: sum(r["musthave"][v] for r in results) for v in ("met", "unknown", "not_met")}
    total = sum(skills.values()) or 1
    return {
        "submissions": len(results),
        "statusAccuracy": round(
            sum(r["status"] == r["expectedStatus"] for r in results) / (len(results) or 1), 4
        ),
        "perKind": per_kind,
        "mustHave": {
            **skills,
            "metRate": round(skills["met"] / total, 4),
            "falseNotMetRate": round(skills["not_met"] / total, 4),
        },
        "unexpectedFlags": sorted(
            {f for r in results for f in r["flags"] if flag_kind(f) is None and not f.startswith("must_have")}
        ),
    }


def compare(results: list[dict[str, Any]], baseline: dict[str, Any]) -> list[str]:
    """Reasons the gate fails (empty = pass)."""
    now, fails = summary(results), []
    if now["statusAccuracy"] < baseline["statusAccuracy"] - MAX_DROP - 1e-9:
        fails.append(
            f"status accuracy {now['statusAccuracy']:.0%}, baseline {baseline['statusAccuracy']:.0%}"
        )
    for kind, base in baseline["perKind"].items():
        cur = now["perKind"].get(kind, {"precision": 1.0, "recall": 0.0})
        for metric in ("precision", "recall"):
            if cur[metric] < base[metric] - MAX_DROP - 1e-9:
                fails.append(f"{kind} {metric} {cur[metric]:.0%}, baseline {base[metric]:.0%}")
    if now["mustHave"]["falseNotMetRate"] > baseline["mustHave"]["falseNotMetRate"] + MAX_DROP + 1e-9:
        fails.append(
            f"must-have false not_met {now['mustHave']['falseNotMetRate']:.0%}, "
            f"baseline {baseline['mustHave']['falseNotMetRate']:.0%}"
        )
    return fails
