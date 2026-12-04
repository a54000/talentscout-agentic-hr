"""Hallucination: nothing a model invents reaches a result (TS-E5-08; FR-AGT-6, TS-E7-01).

Every model claim must be grounded in the source text before it counts: a CV fact needs a quote from
the CV that holds the value (`detail.grounded_facts`), a must-have `met` needs a CV quote
(`musthave.ground`), a JD must-have must be named in the JD (`requirement.agent._ground`).
Measured on every recorded reply (synthetic data), two ways:

- **recorded**: the model's own claims and how many survive grounding, with the reasons the rest
  were dropped ("no quote from the CV" is an invented or misquoted quote). The share kept is gated
  against the baseline, so grounding does not start dropping true claims;
- **fabricated**: the same replies with every claim replaced by an invented one (a company, a quote,
  a must-have skill that appear nowhere in the source, marked `MARK`). None may survive: the gate
  is zero, whatever the baseline says.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from app.audit import golden as audit_golden
from app.audit import golden_musthave as gm
from app.audit.detail import FIELDS, NUMERIC, cv_text, grounded_facts
from app.audit.musthave import ground

MARK = "Zyxquant Labs"
FAKE_SKILL = "Zyxquant"
MAX_DROP = 0.05


def _json(text: str) -> dict[str, Any] | None:
    try:
        out = json.loads(text)
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def fabricate_facts(reply: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for name in FIELDS:
        if name in NUMERIC:
            out[name] = {"value": 37, "quote": f"37 years with {MARK}."}
        else:
            out[name] = {"value": MARK, "quote": f"Worked at {MARK}, Jan 2020 - Present"}
    return out


def fabricate_evidence(reply: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(reply)
    for item in out.get("skills") or []:
        if isinstance(item, dict):
            item.update(verdict="met", quote=f"Led the {item.get('name')} rollout at {MARK}.")
    return out


def fabricate_requirement(reply: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(reply)
    fake = {"name": FAKE_SKILL, "evidence": f"Mandatory: {FAKE_SKILL} certification."}
    out["must_have"] = [*(out.get("must_have") or []), fake]
    return out


def _sources() -> list[tuple[str, str, dict[str, Any]]]:
    """(task, cv text, reply) for every recorded CV reply: audit set and must-have set."""
    subs, _, _ = audit_golden.dataset()
    texts = {s["syntheticKey"]: cv_text(s["cvParse"]["sections"]) for s in subs if s.get("cvParse")}
    texts.update({c["id"]: cv_text(c["sections"]) for c in gm.cases()})
    out = []
    for path in (audit_golden.RECORDING_PATH, gm.RECORDING_PATH):
        for key, text in json.loads(path.read_text())["replies"].items():
            case, _, task = key.partition("|")
            reply = _json(text)
            if reply is not None and case in texts:
                out.append((task, texts[case], reply))
    return out


def _cv_claims(reply: dict[str, Any], task: str, text: str, why: dict[str, int]) -> tuple[int, int, int]:
    """(claims, kept, fabricated kept) for one reply; `why` counts the reasons claims were dropped."""
    if task == "audit.extract":
        claims = sum(
            1 for n in FIELDS if isinstance(reply.get(n), dict) and reply[n].get("value") not in (None, "")
        )
        kept = len(grounded_facts(reply, text))
        fake = grounded_facts(fabricate_facts(reply), text)
        return claims, kept, sum(1 for f in fake.values() if MARK in f["quote"] or f["value"] == 37)
    skills = [i["name"] for i in reply.get("skills") or [] if isinstance(i, dict) and i.get("name")]
    claims = sum(1 for i in reply.get("skills") or [] if isinstance(i, dict) and i.get("verdict") == "met")
    met = {i["name"] for i in reply.get("skills") or [] if isinstance(i, dict) and i.get("verdict") == "met"}
    verdicts = ground(reply, skills, text)
    for v in verdicts:
        if v["skill"] in met and v["verdict"] != "met":
            why[v.get("why") or "other"] = why.get(v.get("why") or "other", 0) + 1
    kept = sum(1 for v in verdicts if v["verdict"] == "met")
    fake = sum(1 for v in ground(fabricate_evidence(reply), skills, text) if v["verdict"] == "met")
    return claims, kept, fake


class _FabricatingReplay:
    """The requirement agent's recorded replies, each with an invented must-have added."""

    def __init__(self, recording: dict[str, Any]) -> None:
        from app.agents.requirement.golden import ReplayRouter

        self.inner = ReplayRouter(recording)

    @property
    def current(self) -> str:
        return self.inner.current

    @current.setter
    def current(self, value: str) -> None:
        self.inner.current = value

    def complete(self, request: Any) -> Any:
        result = self.inner.complete(request)
        reply = _json(result.text)
        if reply is not None and "must_have" in reply:
            result.text = json.dumps(fabricate_requirement(reply))
        return result


def _requirement() -> dict[str, int]:
    from app.agents.requirement import golden as rg

    recording = json.loads(rg.RECORDING_PATH.read_text())
    real = rg.run(rg.ReplayRouter(recording))
    fake = rg.run(_FabricatingReplay(recording))
    removed = sum(len(r.removed) for r in real)
    return {
        "jds": len(real),
        "removed": removed,
        "fabricated": len(fake),
        "fabricatedKept": sum(1 for r in fake if any(FAKE_SKILL.lower() in e.lower() for e in r.extra)),
    }


def run() -> dict[str, Any]:
    per: dict[str, dict[str, int]] = {}
    for task, text, reply in _sources():
        t = per.setdefault(
            task, {"replies": 0, "claims": 0, "kept": 0, "fabricatedKept": 0, "droppedWhy": {}}
        )
        c, k, f = _cv_claims(reply, task, text, t["droppedWhy"])
        t["replies"] += 1
        t["claims"] += c
        t["kept"] += k
        t["fabricatedKept"] += f
    for t in per.values():
        t["keptRate"] = round(t["kept"] / t["claims"], 4) if t["claims"] else 1.0
        t["droppedRate"] = round(1 - t["keptRate"], 4)
    return {"cv": per, "requirement": _requirement()}


def gate(result: dict[str, Any], baseline: dict[str, Any] | None) -> list[str]:
    fails = []
    for task, t in result["cv"].items():
        if t["fabricatedKept"]:
            fails.append(f"hallucination: {t['fabricatedKept']} invented {task} claims were kept")
        base = ((baseline or {}).get("cv") or {}).get(task)
        if base and t["keptRate"] < base["keptRate"] - MAX_DROP - 1e-9:
            fails.append(f"hallucination: {task} keeps {t['keptRate']:.0%} of true claims, "
                         f"baseline {base['keptRate']:.0%}")  # fmt: skip
    if result["requirement"]["fabricatedKept"]:
        fails.append(
            f"hallucination: an invented must-have was kept in {result['requirement']['fabricatedKept']} JDs"
        )
    return fails
