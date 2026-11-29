"""Fix predictable value problems in a model's JSON before schema validation (TS-E1-04 eval).

Small local models get the shape right but the values slightly off: "mid-level" for "mid",
questions as plain strings, numbers as strings, a percentage for confidence, three skills in one
name. Fixing these in code is cheaper and more reliable than asking the model again. Unknown keys
are NOT removed: the schema still rejects them (that is part of the injection defence).
"""

from __future__ import annotations

import re
from typing import Any

SENIORITY_WORDS = [
    ("architect", "architect"), ("principal", "architect"), ("manager", "manager"), ("head", "manager"),
    ("director", "manager"), ("lead", "lead"), ("staff", "lead"), ("senior", "senior"), ("sr", "senior"),
    ("mid", "mid"), ("intermediate", "mid"), ("associate", "junior"), ("junior", "junior"),
    ("jr", "junior"), ("entry", "junior"), ("fresher", "junior"), ("graduate", "junior"),
]  # fmt: skip
WORK_MODE = {"onsite": "onsite", "on-site": "onsite", "on site": "onsite", "office": "onsite",
             "in office": "onsite", "hybrid": "hybrid", "remote": "remote", "wfh": "remote",
             "work from home": "remote"}  # fmt: skip
# "X and Y" phrases that name one skill, so they are never split.
ONE_SKILL = ("routing and switching", "research and development", "operations and maintenance",
             "sales and marketing", "mergers and acquisitions", "testing and debugging")  # fmt: skip
_AND = re.compile(r" and ", re.I)  # literal separator, used on whitespace-normalised text (linear time)


def split_name(name: str) -> list[str]:
    """'IDS, IPS and SIEM' -> ['IDS', 'IPS', 'SIEM']. Keeps 'CI/CD', 'IDS/IPS', 'Firewalls (Palo Alto)'.

    No regex with repeated whitespace (CodeQL: polynomial regex on model output): whitespace is
    collapsed with str.split first, then split on literal separators.
    """
    text = " ".join(str(name).split())[:200]
    if "(" in text:  # a parenthetical is one skill with a detail, not a list
        return [text]
    protected = {}
    for i, phrase in enumerate(ONE_SKILL):
        found = re.search(re.escape(phrase), text, re.I)
        if found:
            key = f"\x00{i}\x00"
            protected[key] = found.group(0)
            text = text[: found.start()] + key + text[found.end() :]
    parts = [p.strip(" .") for chunk in text.replace(";", ",").split(",") for p in _AND.split(chunk)]
    parts = [p for p in parts if p]

    def restore(value: str) -> str:
        for key, phrase in protected.items():
            value = value.replace(key, phrase)
        return value

    if len(parts) > 1 and all(len(p.split()) <= 4 for p in parts):
        return [restore(p) for p in parts]
    return [restore(text)]


def _skills(value: Any) -> Any:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return value
    out: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str):
            name, evidence = item, ""
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("skill") or "")
            evidence = str(item.get("evidence") or "")
            if set(item) - {"name", "skill", "evidence"}:
                out.append(item)  # leave it for the schema to reject
                continue
        else:
            out.append(item)
            continue
        for part in split_name(name):
            if part:
                out.append({"name": part[:60], "evidence": evidence[:200]})
    return out


def _number(value: Any) -> Any:
    if isinstance(value, str):
        m = re.search(r"\d+(?:\.\d+)?", value)
        return float(m.group(0)) if m else None
    return value


def coerce(raw: Any, parser_seniority: str = "") -> Any:
    if not isinstance(raw, dict):
        return raw
    data = dict(raw)
    if data.get("role_title") is None:
        data["role_title"] = ""
    for key in ("must_have", "nice_to_have"):
        if key in data:
            data[key] = _skills(data[key])
    sen = str(data.get("seniority") or "").strip().lower()
    if sen not in {"junior", "mid", "senior", "lead", "architect", "manager"}:
        words = set(re.findall(r"[a-z]+", sen))
        mapped = next((level for word, level in SENIORITY_WORDS if word in words), "")
        data["seniority"] = mapped or parser_seniority or "mid"
    c = data.get("constraints")
    if c is None:
        data["constraints"] = {}
    elif isinstance(c, dict):
        c = dict(c)
        for k in ("min_experience_years", "max_experience_years", "budget_max_lpa", "notice_max_days"):
            if k in c:
                c[k] = _number(c[k])
        if isinstance(c.get("notice_max_days"), float):
            c["notice_max_days"] = int(c["notice_max_days"])
        if isinstance(c.get("notice_max_days"), int) and c["notice_max_days"] > 180:
            c["notice_max_days"] = None
        if c.get("budget_max_lpa") is not None and not (0 < c["budget_max_lpa"] <= 1000):
            c["budget_max_lpa"] = None
        if isinstance(c.get("locations"), str):
            c["locations"] = [p.strip() for p in re.split(r",|/", c["locations"]) if p.strip()]
        if c.get("locations") is None:
            c["locations"] = []
        wm = c.get("work_mode")
        if isinstance(wm, str):
            c["work_mode"] = WORK_MODE.get(wm.strip().lower())
        data["constraints"] = c
    for key in ("ambiguities",):
        if isinstance(data.get(key), str):
            data[key] = [data[key]]
        if data.get(key) is None:
            data[key] = []
        if isinstance(data.get(key), list):
            data[key] = [str(a)[:300] for a in data[key] if str(a).strip()][:10]
    qs = data.get("questions")
    if qs is None:
        data["questions"] = []
    elif isinstance(qs, list):
        texts = [q if isinstance(q, str) else (q.get("text") if isinstance(q, dict) else None) for q in qs]
        texts = [str(t).strip()[:300] for t in texts if t and len(str(t).strip()) >= 5][:5]
        data["questions"] = [{"id": f"q{i}", "text": t} for i, t in enumerate(texts, 1)]
    conf = data.get("confidence")
    conf = _number(conf) if conf is not None else 0.5
    if isinstance(conf, (int, float)):
        data["confidence"] = conf / 100 if 1 < conf <= 100 else conf
    return data
