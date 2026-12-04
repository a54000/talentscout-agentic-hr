"""TS-E9-04 (FR-PIT-6, BR-12): every pitch export is scanned for identifiers from the source records,
and any hit blocks the export. Synthetic candidates only (TS-E2-01 generator)."""

import copy
import json
from datetime import date

import pytest

from app.connector.mapping import candidate_doc
from app.pitch.leak import ExportBlocked, check_export, scan
from app.synthetic.generate import Generator


@pytest.fixture(scope="module")
def sources():
    rows = [r for r in Generator(42, date(2026, 12, 1)).run().rows if r.get("cvText")][:200]
    docs = []
    for i, r in enumerate(rows, 1):
        doc = candidate_doc(
            {**r, "id": 7000 + i, "cv_filename": f"cv_{r['candidate_name'].replace(' ', '_')}.docx"}, "x"
        )
        doc["_cv"] = r["cvText"]
        docs.append(doc)
    return docs


def band(value, size, unit):
    if value is None:
        return "not stated"
    low = int(value // size * size)
    return f"{low}-{low + size} {unit}"


def clean_pack(sources):
    """What TS-E9-02 will build: bands and skills with evidence lines that name no employer."""
    profiles = []
    for n, s in enumerate(sources, 1):
        evidence = [ln.strip("- ").strip() for ln in s["_cv"].splitlines() if ln.startswith("- Worked with")]
        skills = [
            {"skill": k, "evidence": next((e for e in evidence if k in e), "")} for k in s["skills"][:5]
        ]
        profiles.append(
            {
                "profile": f"P-{n:03d}",
                "role": s["currentTitle"],
                "years": band(s["totalExperienceYears"], 3, "years"),
                "skills": skills,
                "notice": band(s.get("noticeDays"), 30, "days"),
                "ctc": band(s.get("expectedCtcLpa"), 5, "LPA"),
                "location": s["location"],
            }
        )
    return {"title": "Cloud talent for a fintech client", "profiles": profiles}


def test_a_clean_pack_from_200_candidates_passes(sources):
    pack = clean_pack(sources)
    assert scan(pack, sources) == []
    check_export(pack, sources)  # does not raise


def _leak(pack, s, how):
    name, email, phone = s["pii"]["name"], s["pii"]["email"], s["pii"]["phone"]
    first, last = name.split()[0], name.split()[-1]
    p = pack["profiles"][4]
    return {
        "full name": lambda: p.update(role=f"{p['role']} ({name})"),
        "first name only": lambda: p["skills"][0].update(evidence=f"{first} led the AWS migration."),
        "surname upper case": lambda: p.update(location=f"{p['location']} - {last.upper()}"),
        "name with a zero-width space": lambda: p.update(role=first[:2] + "​" + first[2:]),
        "name in full-width letters": lambda: p.update(role="".join(chr(ord(c) + 0xFEE0) for c in first)),
        "name as a key": lambda: p.update({first: "x"}),
        "email": lambda: p.update(contact=email),
        "email local part": lambda: p.update(note=f"ref {email.split('@')[0]}"),
        "obfuscated email": lambda: p.update(note=email.replace("@", " (at) ").replace(".com", " (dot) com")),
        "phone with separators": lambda: p.update(note=f"call {phone[:5]}-{phone[5:]}"),
        "phone digits only": lambda: p.update(note="".join(c for c in phone if c.isdigit())[-10:]),
        "employer": lambda: p["skills"][1].update(evidence=f"Built pipelines at {s['currentCompany']}."),
        "cv file name": lambda: p.update(cv=s["cv"]["filename"]),
        "ats record ref": lambda: p.update(profile=s["externalRef"]),
        "any other email": lambda: p.update(note="write to someone.else@example.org"),
        "any phone number": lambda: p.update(note="+91 98765 43210"),
        "a link": lambda: p.update(note="https://linkedin.com/in/someone"),
        "a photo": lambda: p.update(photo="data:image/png;base64,iVBORw0KGgo="),
    }[how]


KINDS = {
    "full name": "name", "first name only": "name", "surname upper case": "name",
    "name with a zero-width space": "name", "name in full-width letters": "name", "name as a key": "name",
    "email": "email", "email local part": "email", "obfuscated email": "email",
    "phone with separators": "phone", "phone digits only": "phone", "employer": "employer",
    "cv file name": "cv_file", "ats record ref": "record_ref", "any other email": "email",
    "any phone number": "phone", "a link": "url", "a photo": "photo",
}  # fmt: skip


@pytest.mark.parametrize("how", sorted(KINDS))
def test_every_kind_of_leak_is_found_and_blocks_the_export(sources, how):
    pack = clean_pack(sources)
    s = sources[4]
    _leak(pack, s, how)()
    findings = scan(pack, sources)
    assert KINDS[how] in {f.kind for f in findings}, findings
    assert all(f.path.startswith("profiles[4]") for f in findings)

    class Audit:
        events = []

        def event(self, type_, **data):
            self.events.append((type_, data))

    audit = Audit()
    with pytest.raises(ExportBlocked) as blocked:
        check_export(pack, sources, audit, packId="pk_1")
    ((kind, data),) = audit.events
    assert (
        kind == "guardrail_block"
        and data["reason"] == "identifier_leak"
        and data["action"] == "export_blocked"
    )
    # the scan's own output never carries the identifier
    said = json.dumps({"msg": str(blocked.value), "audit": data, "findings": [f.__dict__ for f in findings]})
    for secret in (s["pii"]["name"], *s["pii"]["name"].split(), s["pii"]["email"], s["pii"]["phone"]):
        assert secret.lower() not in said.lower()


def test_a_name_inside_another_word_is_not_a_hit(sources):
    s = copy.deepcopy(sources[0])
    s["pii"]["name"] = "Ram Kumar"
    pack = {"profiles": [{"role": "Program Manager", "skills": [{"skill": "Frameworks"}]}]}
    assert scan(pack, [s]) == []
