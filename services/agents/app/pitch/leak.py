"""Anonymisation leak test for pitch exports (TS-E9-04, FR-PIT-6, BR-12).

Every pitch pack is scanned before it can be exported, and any hit blocks the export. The scan
covers:

- **Identifiers from the source records.** For each candidate in the pack:
  - the full name and each name word of 3 or more letters, as whole words, in any case;
  - the email, and its part before the @;
  - the phone number, as its last 10 digits wherever they appear, with any separators;
  - the current employer (FR-PIT-3: no employer in a pack);
  - the CV file name and URL;
  - the ATS record reference.
- **Anything that looks like contact details or a photo, whoever it belongs to.** This means any
  email address, any phone-length number, any link and any embedded image (`data:image`).

Text is normalised first, so a name cannot slip through:

- invisible characters are removed;
- compatibility forms are folded (NFKC), so full-width letters count;
- accents are dropped;
- digits are read across separators.

A finding records the kind, where in the pack it was found and which profile it was in. It never
records the matched value: the scan's own output must not leak. The `guardrail_block` audit event
carries the same metadata only.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from app.guardrails.injection import INVISIBLE

MIN_NAME_WORD = 3
_EMAIL = re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+(?:\s*(?:\.|\(dot\)|\[dot\])\s*[\w-]+)+", re.I)
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{8,}\d(?!\w)")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_IMAGE = re.compile(r"data:image/|\.(?:jpe?g|png|gif|webp|heic)\b", re.I)
_REF = re.compile(r"\bats:\d+\b", re.I)


class ExportBlocked(RuntimeError):
    """The pack holds an identifier: it is not exported (FR-PIT-6)."""

    def __init__(self, findings: list[Finding]) -> None:
        kinds = sorted({f.kind for f in findings})
        super().__init__(f"export blocked: {len(findings)} identifier(s) found ({', '.join(kinds)})")
        self.findings = findings


@dataclass(frozen=True)
class Finding:
    kind: str  # name | email | phone | employer | cv_file | record_ref | url | photo
    path: str  # where in the pack, e.g. profiles[2].skills[0].evidence
    source: str | None = None  # the source record it matches (an internal ref, never sent anywhere)


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", INVISIBLE.sub("", text or ""))
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return text.lower()


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def _strings(value: Any, path: str = "") -> list[tuple[str, str]]:
    """Every string in the pack with its path (keys too: a key can carry a value)."""
    if isinstance(value, str):
        return [(path or "$", value)]
    out: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for k, v in value.items():
            out.append((f"{path}.<key>" if path else "<key>", str(k)))
            out += _strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            out += _strings(v, f"{path}[{i}]")
    elif value is not None and not isinstance(value, bool | int | float):
        out.append((path or "$", str(value)))
    return out


MAX_PHRASE = 12  # words; longer identifiers are matched on their first 12 words


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", normalise(text))


def _index(sources: list[dict[str, Any]]) -> tuple[dict[str, set[tuple[str, str]]], dict[str, str]]:
    """Identifier phrases (normalised words joined by a space) -> {(kind, ref)}, and phones -> ref.
    Whole-word matching by construction: a pack string matches only on word boundaries."""
    index: dict[str, set[tuple[str, str]]] = {}
    phones: dict[str, str] = {}

    def add(kind: str, value: Any, ref: str) -> None:
        words = _tokens(str(value or ""))[:MAX_PHRASE]
        if words and len(" ".join(words)) >= MIN_NAME_WORD:
            index.setdefault(" ".join(words), set()).add((kind, ref))

    for record in sources:
        ref = str(record.get("externalRef") or "")
        pii = record.get("pii") or {}
        name = str(pii.get("name") or "")
        add("name", name, ref)
        for word in _tokens(name):
            if len(word) >= MIN_NAME_WORD:
                add("name", word, ref)
        email = str(pii.get("email") or "").strip()
        if email:
            add("email", email, ref)
            if len(email.split("@")[0]) >= 4:
                add("email", email.split("@")[0], ref)
        add("employer", record.get("currentCompany"), ref)
        cv = record.get("cv") or {}
        for value in (cv.get("filename"), cv.get("url")):
            if value and len(str(value)) >= 4:
                add("cv_file", value, ref)
        add("record_ref", ref, ref)
        phone = _digits(str(pii.get("phone") or ""))[-10:]
        if len(phone) >= 7:
            phones[phone] = ref
    return index, phones


def scan(pack: Any, sources: list[dict[str, Any]]) -> list[Finding]:
    """Identifiers in a pack (empty: nothing found). `sources` are the full candidate records the pack
    was built from, with `pii`; they are read here and nowhere else."""
    index, phones = _index(sources)
    longest = max((k.count(" ") + 1 for k in index), default=1)
    findings: list[Finding] = []
    seen: set[tuple[str, str, str | None]] = set()

    def add(kind: str, path: str, source: str | None = None) -> None:
        if (kind, path, source) not in seen:
            seen.add((kind, path, source))
            findings.append(Finding(kind, path, source))

    for path, raw in _strings(pack):
        text, words, digits = normalise(raw), _tokens(raw), _digits(raw)
        for n in range(1, min(longest, len(words)) + 1):
            for i in range(len(words) - n + 1):
                for kind, ref in index.get(" ".join(words[i : i + n]), ()):
                    add(kind, path, ref)
        for phone, ref in phones.items():
            if phone in digits:
                add("phone", path, ref)
        if _EMAIL.search(text):
            add("email", path)
        if any(len(_digits(m)) >= 10 for m in _PHONE.findall(raw)):
            add("phone", path)
        if _URL.search(text):
            add("url", path)
        if _IMAGE.search(text):
            add("photo", path)
        if _REF.search(text):
            add("record_ref", path)
    return findings


def check_export(pack: Any, sources: list[dict[str, Any]], audit: Any = None, **meta: Any) -> None:
    """Raise ExportBlocked when the pack holds an identifier; record a `guardrail_block` audit event
    (kinds and counts, never values). `audit` is an `app.audit.events.Audit` or None."""
    findings = scan(pack, sources)
    if not findings:
        return
    if audit is not None:
        kinds: dict[str, int] = {}
        for f in findings:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        audit.event("guardrail_block", reason="identifier_leak", source="pitch_export",
                    action="export_blocked", findings=len(findings), kinds=kinds, **meta)  # fmt: skip
    raise ExportBlocked(findings)
