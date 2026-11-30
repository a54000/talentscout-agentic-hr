"""TS-E7-03: the same candidate submitted twice to a requirement is linked; contacts never stored."""

import json
from datetime import date

from app.audit.duplicates import find_duplicates, similarity
from app.audit.pipeline import audit_submissions
from app.connector.mapping import candidate_doc
from app.connector.store import MemoryStore
from app.synthetic.generate import Generator

AS_OF = date(2026, 11, 30)
CV_A = "Cloud Architect, Example Tech. Designed AWS landing zones with Terraform and ran EKS for 40 services."


def s(
    ref, req="ats:7", email="", phone="", name="Aarav Testwala", company="Example Tech", created="2026-11-01"
):
    return {
        "externalRef": ref,
        "atsId": int(ref.split(":")[1]),
        "requirementRef": req,
        "currentCompany": company,
        "atsCreatedAt": created,
        "pii": {"email": email, "phone": phone, "name": name},
    }


def test_same_email_or_phone_in_one_requirement_links_later_submissions_to_the_earliest():
    subs = [
        s("ats:3", email="a.t@example.com", created="2026-11-03"),
        s("ats:1", email="A.T@Example.com ", created="2026-11-01"),  # first submitted
        s("ats:2", email="other@example.com", phone="+91 90000 00101", created="2026-11-02"),
        s("ats:4", email="x@example.com", phone="9000000101", created="2026-11-04"),  # same phone as ats:2
    ]
    out = find_duplicates(subs)
    assert out["ats:1"]["result"] == "original" and out["ats:2"]["result"] == "original"
    assert out["ats:3"] == {"result": "duplicate", "duplicateOf": "ats:1", "otherRequirements": []}
    assert out["ats:4"]["duplicateOf"] == "ats:2"


def test_same_name_company_and_similar_cv_is_a_possible_duplicate_for_review():
    cvs = {
        "ats:1": CV_A,
        "ats:2": CV_A + " Based in Gurgaon.",
        "ats:3": "Java developer, Spring Boot and Kafka.",
    }
    subs = [
        s("ats:1", email="a@example.com", created="2026-11-01"),
        s("ats:2", email="b@example.com", created="2026-11-02"),
        s("ats:3", email="c@example.com", created="2026-11-03"),
    ]
    out = find_duplicates(subs, lambda sub: cvs[sub["externalRef"]])
    assert out["ats:2"]["result"] == "possible_duplicate" and out["ats:2"]["possibleDuplicateOf"] == "ats:1"
    assert out["ats:2"]["similarity"] >= 0.6 and similarity(CV_A, cvs["ats:3"]) < 0.2
    assert out["ats:3"]["result"] == "original"  # same name and company, different CV


def test_the_same_person_for_another_requirement_is_noted_not_flagged():
    out = find_duplicates(
        [s("ats:1", req="ats:7", email="a@example.com"), s("ats:2", req="ats:8", email="a@example.com")]
    )
    assert out["ats:1"] == {"result": "original", "otherRequirements": ["ats:8"]}
    assert out["ats:2"]["result"] == "original"


def synthetic_store():
    gen = Generator(42, AS_OF).run()
    labels = {lab["syntheticKey"]: lab for lab in gen.audit_labels}
    store, refs = MemoryStore(), {}
    store.docs["requirements"][7] = {"externalRef": "ats:7", "sourceHash": "r", "constraints": {}}
    for i, row in enumerate((r for r in gen.rows if r["syntheticKey"] in labels), 1):
        lab = labels[row["syntheticKey"]]
        if not lab["scenario"].startswith("duplicate"):
            continue
        doc = candidate_doc({**row, "id": i, "requirement_id": 7}, f"h{i}")
        doc["requirementRef"] = f"ats:{100 + (row['requirementKey'] == 'REQ-JAVA')}"
        doc["cvParse"] = {"status": "parsed", "fileSha256": f"f{i}"}
        store.docs["candidates"][i] = doc
        refs[row["syntheticKey"]] = (doc["externalRef"], lab)
    for ref in ("ats:100", "ats:101"):
        store.docs["requirements"][int(ref[4:])] = {"externalRef": ref, "sourceHash": "r", "constraints": {}}
    return store, refs, gen


def test_on_the_labelled_set_every_second_submission_is_linked_to_the_first():
    store, refs, gen = synthetic_store()
    out = audit_submissions(store, 100, AS_OF)
    assert out["audited"] == 8
    latest = {a["submissionRef"]: a for a in store.audits}
    for ref, lab in refs.values():
        a = latest[ref]
        if lab["scenario"] == "duplicate:second":
            assert a["status"] == "flagged" and "duplicate" in a["flags"], a["flags"]
            assert a["checks"]["duplicates"]["duplicateOf"] == refs[lab["expected"]["duplicateOf"]][0]
        else:
            assert a["status"] == "clean" and a["checks"]["duplicates"]["result"] == "original"
    stored = json.dumps(store.audits, default=str)
    for row in gen.rows:
        if row["syntheticKey"] in refs:
            assert (
                row["email_addr"] not in stored
                and row["phone"] not in stored
                and row["candidate_name"] not in stored
            )


def test_when_the_original_is_deleted_the_second_is_audited_again_as_the_original():
    store, refs, _ = synthetic_store()
    audit_submissions(store, 100, AS_OF)
    second_ref, lab = next(v for v in refs.values() if v[1]["scenario"] == "duplicate:second")
    first_ref = refs[lab["expected"]["duplicateOf"]][0]
    del store.docs["candidates"][int(first_ref[4:])]
    out = audit_submissions(store, 100, AS_OF)
    assert out["audited"] == 1
    assert [a for a in store.audits if a["submissionRef"] == second_ref][-1]["checks"]["duplicates"][
        "result"
    ] == "original"
