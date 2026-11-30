"""Duplicate submissions across recruiters (TS-E7-03, FR-AUD-4).

Within one requirement:
- **duplicate**: same email or same phone (last 10 digits) as an earlier submission. The earliest
  (ATS `created_at`, then ATS id) is the original; later ones point at it (`duplicateOf`).
- **possible duplicate**: different contact details, but the same name and company and CV text
  that is very similar (word-shingle overlap >= SIMILARITY). For a person to review.
The same person submitted to a *different* requirement is noted (`otherRequirements`), not flagged.

Contact details are compared as one-way hashes, built in memory for this run. They are never
written to audit records, logs or events (BR-4).
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any

SIMILARITY = 0.6
CREDIT = {"original": 1.0, "possible_duplicate": 0.5, "duplicate": 0.0}


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16] if value else ""


def contact_keys(sub: dict[str, Any]) -> dict[str, str]:
    pii = sub.get("pii") or {}
    email = (pii.get("email") or "").strip().lower()
    digits = re.sub(r"\D", "", pii.get("phone") or "")[-10:]
    name = " ".join(re.findall(r"[a-z]+", (pii.get("name") or "").lower()))
    company = " ".join(re.findall(r"[a-z0-9]+", (sub.get("currentCompany") or "").lower()))
    return {
        "email": _h(email) if "@" in email else "",
        "phone": _h(digits) if len(digits) == 10 else "",
        "name": _h(name),
        "company": _h(company) if company else "",
    }


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {tuple(words[i : i + 3]) for i in range(max(0, len(words) - 2))}


def similarity(a: str, b: str) -> float:
    sa, sb = _shingles(a), _shingles(b)
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def _order(sub: dict[str, Any]) -> tuple[str, int]:
    return (sub.get("atsCreatedAt") or "9999", int(sub.get("atsId") or 0))


def find_duplicates(subs: list[dict[str, Any]], cv_text: Any = None) -> dict[str, dict[str, Any]]:
    """externalRef -> {result, duplicateOf?, possibleDuplicateOf?, similarity?, otherRequirements}.
    `cv_text(sub) -> str` gives the masked CV text, only asked for name + company matches."""
    keys = {s["externalRef"]: contact_keys(s) for s in subs}
    by_req: dict[str, list[dict[str, Any]]] = defaultdict(list)
    people: dict[str, set[str]] = defaultdict(set)  # contact hash -> requirements
    for s in subs:
        by_req[s["requirementRef"]].append(s)
        for kind in ("email", "phone"):
            if keys[s["externalRef"]][kind]:
                people[kind + keys[s["externalRef"]][kind]].add(s["requirementRef"])
    out: dict[str, dict[str, Any]] = {}
    for req, group in by_req.items():
        group.sort(key=_order)
        seen: dict[str, str] = {}  # "email<hash>" / "phone<hash>" -> original ref
        names: list[dict[str, Any]] = []
        for s in group:
            ref, k = s["externalRef"], keys[s["externalRef"]]
            others = sorted(
                {r for kind in ("email", "phone") if k[kind] for r in people[kind + k[kind]]} - {req}
            )
            first = next(
                (seen[kind + k[kind]] for kind in ("email", "phone") if k[kind] and kind + k[kind] in seen),
                None,
            )
            if first:
                out[ref] = {"result": "duplicate", "duplicateOf": first, "otherRequirements": others}
                continue
            for kind in ("email", "phone"):
                if k[kind]:
                    seen[kind + k[kind]] = ref
            result: dict[str, Any] = {"result": "original", "otherRequirements": others}
            if cv_text and k["name"] and k["company"]:
                for earlier in names:
                    ek = keys[earlier["externalRef"]]
                    if (ek["name"], ek["company"]) == (k["name"], k["company"]):
                        score = similarity(cv_text(s), cv_text(earlier))
                        if score >= SIMILARITY:
                            result = {
                                "result": "possible_duplicate",
                                "possibleDuplicateOf": earlier["externalRef"],
                                "similarity": round(score, 2),
                                "otherRequirements": others,
                            }
                            break
            names.append(s)
            out[ref] = result
    return out


def duplicate_check(dup: dict[str, Any]) -> dict[str, Any]:
    """The audit's `duplicates` check (weight 10) from one find_duplicates entry."""
    result = dup["result"]
    flags = {"duplicate": ["duplicate"], "possible_duplicate": ["possible duplicate"]}.get(result, [])
    why = {
        "duplicate": f"duplicate of {dup.get('duplicateOf')}",
        "possible_duplicate": f"possible duplicate of {dup.get('possibleDuplicateOf')}",
    }.get(result, "")
    return {"credit": CREDIT[result], "flags": flags, "why": why, **dup}
