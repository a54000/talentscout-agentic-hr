"""TS-E2-07: parse ATS CVs into fields and masked sections; unreadable CVs are flagged, not dropped."""

import json
from datetime import date

import pytest

from app.connector.store import MemoryStore
from app.connector.sync import cv_available as sync_cv_available
from app.connector.sync import parse_cvs
from app.ingest import cv as ingest
from app.synthetic.generate import Generator, docx_bytes


def text_pdf(lines: list[str]) -> bytes:
    """A minimal, valid one-page PDF with real text (Helvetica), like an exported CV."""
    stream = (
        "BT /F1 10 Tf 50 780 Td 14 TL "
        + " ".join(
            "(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*"
            for line in lines
        )
        + " ET"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = "%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out.encode()))
        out += f"{i} 0 obj\n{body}\nendobj\n"
    xref = len(out.encode())
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(
        f"{o:010d} 00000 n \n" for o in offsets
    )
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return out.encode("latin-1")


def blank_pdf() -> bytes:
    from io import BytesIO

    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=595, height=842)  # a scanned CV: an image, no text layer
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


CV_LINES = [
    "Aarav Testwala",
    "Cloud Architect | Gurgaon | aarav.testwala@example.com | +91 9000000101",
    "Summary: Cloud Architect with 14 years of experience. Portfolio: https://example.com/aarav",
    "Experience",
    "Cloud Architect, Example Tech, Jan 2019 - Present",
    "- Designed AWS landing zones with Terraform; ran EKS (Kubernetes) for 40 services.",
    "Senior Systems Engineer, Sample Cloud Ltd, Jun 2012 - Dec 2018",
    "Skills: AWS, Terraform, Kubernetes, Networking, Security, Disaster Recovery",
    "Education: B.Tech, Computer Science",
]


def candidate(ats_id: int, filename: str | None, available: bool | None = True) -> dict:
    return {
        "atsId": ats_id, "externalRef": f"ats:{ats_id}", "source": "ats",
        "cv": {"filename": filename, "url": "", "available": available} if filename else None,
        "pii": {"name": "Aarav Testwala"}, "currentTitle": "Cloud Architect", "currentCompany": "Example Tech",
        "totalExperienceYears": 14, "skills": ["AWS", "Terraform"], "location": "Gurgaon",
    }  # fmt: skip


@pytest.fixture
def uploads(tmp_path):
    (tmp_path / "cv_docx.docx").write_bytes(docx_bytes("\n".join(CV_LINES)))
    (tmp_path / "cv_text.pdf").write_bytes(text_pdf(CV_LINES))
    (tmp_path / "cv_scan.pdf").write_bytes(blank_pdf())
    (tmp_path / "cv_old.doc").write_bytes(b"\xd0\xcf\x11\xe0 binary word file")
    (tmp_path / "cv_broken.docx").write_bytes(b"not a zip")
    return tmp_path


@pytest.mark.parametrize("filename", ["cv_docx.docx", "cv_text.pdf"])
def test_docx_and_pdf_cvs_are_parsed_into_fields_and_masked_sections(uploads, filename):
    out = ingest.parse_candidate(candidate(1, filename), str(uploads))
    assert out["status"] == "parsed", out.get("reason")
    assert out["fields"]["totalExperienceYears"] == pytest.approx(14, abs=1)
    assert {"aws", "terraform", "kubernetes"} <= {s.lower() for s in out["fields"]["skills"]}
    names = {s["name"] for s in out["sections"]}
    assert {"header", "summary", "experience", "skills", "education"} <= names
    stored = json.dumps(out, default=str)
    for secret in ("aarav.testwala@example.com", "9000000101", "https://example.com", "Aarav", "Testwala"):
        assert secret not in stored, secret  # no contact details or name anywhere in what is stored
    header = next(s["text"] for s in out["sections"] if s["name"] == "header")
    assert "[name]" in header and "[email]" in header and "[phone]" in header
    assert out["fileSha256"] and out["ingestVersion"].startswith("cv-ingest@")


@pytest.mark.parametrize(
    "filename, reason",
    [
        ("cv_scan.pdf", "no_text"),
        ("cv_old.doc", "unsupported_format:.doc"),
        ("cv_broken.docx", "unreadable_docx"),
    ],
)
def test_unreadable_cvs_are_flagged_for_review_with_the_reason(uploads, filename, reason):
    out = ingest.parse_candidate(candidate(1, filename), str(uploads))
    assert out == {**out, "status": "needs_review", "reason": reason}
    assert "fields" not in out and "sections" not in out


def test_missing_files_and_path_tricks_are_not_available(uploads):
    assert ingest.parse_candidate(candidate(1, None), str(uploads))["status"] == "not_available"
    assert ingest.parse_candidate(candidate(1, "gone.pdf"), str(uploads))["reason"] == "file_missing"
    assert ingest.parse_candidate(candidate(1, "../../etc/passwd"), str(uploads))["reason"] == "file_missing"
    assert ingest.parse_candidate(candidate(1, "cv_docx.docx"), None)["status"] == "not_available"


def test_oversized_files_are_refused(uploads, monkeypatch):
    monkeypatch.setattr(ingest, "MAX_FILE_BYTES", 100)
    assert ingest.parse_candidate(candidate(1, "cv_docx.docx"), str(uploads))["reason"] == "too_large"


def test_the_connector_parses_new_cvs_once_and_again_only_when_something_changes(uploads):
    store = MemoryStore()
    for i, name in enumerate(["cv_docx.docx", "cv_text.pdf", "cv_scan.pdf", "cv_old.doc", "gone.pdf"], 1):
        store.upsert("candidates", candidate(i, name, available=name != "gone.pdf"))
    store.upsert("candidates", candidate(6, None))  # no CV at all: not even attempted
    first = parse_cvs(store, str(uploads), limit=3)
    assert (first["pending"], first["remaining"]) == (5, 2)
    second = parse_cvs(store, str(uploads), limit=10)
    assert second["pending"] == 2 and second["remaining"] == 0
    assert parse_cvs(store, str(uploads), limit=10)["pending"] == 0  # nothing new: nothing re-parsed
    statuses = {i: d.get("cvParse", {}).get("status") for i, d in store.docs["candidates"].items()}
    assert statuses == {
        1: "parsed",
        2: "parsed",
        3: "needs_review",
        4: "needs_review",
        5: "not_available",
        6: None,
    }
    # The ATS replaces candidate 1's CV: parsed again. A connector re-sync keeps cvParse (TalentScout-owned).
    store.upsert("candidates", {**candidate(1, "cv_text.pdf")})
    assert store.docs["candidates"][1]["cvParse"]["status"] == "parsed"
    assert parse_cvs(store, str(uploads), limit=10)["pending"] == 1
    # The missing file appears later: picked up.
    (uploads / "gone.pdf").write_bytes(text_pdf(CV_LINES))
    store.upsert("candidates", candidate(5, "gone.pdf", available=True))  # the next sync sees the file
    assert parse_cvs(store, str(uploads), limit=10)["parsed"] == 1


def test_synthetic_cvs_parse_cleanly(tmp_path):
    gen = Generator(42, date(2026, 11, 30)).run()
    rows = [r for r in gen.rows if r["cvText"]][:60]
    ok = 0
    for i, r in enumerate(rows):
        (tmp_path / r["cv_filename"]).write_bytes(docx_bytes(r["cvText"]))
        doc = {**candidate(i, r["cv_filename"]), "pii": {"name": r["candidate_name"]}}
        out = ingest.parse_candidate(doc, str(tmp_path))
        assert out["status"] == "parsed"
        assert r["email_addr"] not in json.dumps(out, default=str) and r["phone"] not in json.dumps(
            out, default=str
        )
        ok += "experience" in {s["name"] for s in out["sections"]}
    assert ok == len(rows)


def test_a_missing_file_is_not_retried_every_cycle(uploads):
    store = MemoryStore()
    store.upsert("candidates", candidate(1, "never-there.pdf", available=True))  # ATS says yes, file is gone
    assert parse_cvs(store, str(uploads), limit=10)["not_available"] == 1
    assert parse_cvs(store, str(uploads), limit=10)["pending"] == 0


def test_cvs_are_found_by_their_ats_path_in_subfolders(tmp_path):
    """The ATS saves CVs as uploads/recruiters/<owner>/candidates/bulk/<batch>/<batch>_<name> and
    records that path in cv_url; cv_filename is only the original name."""
    folder = tmp_path / "recruiters" / "rec1" / "candidates" / "bulk" / "b7"
    folder.mkdir(parents=True)
    (folder / "b7_Aarav_CV.docx").write_bytes(docx_bytes("\n".join(CV_LINES)))
    doc = candidate(1, "Aarav_CV.docx")
    doc["cv"]["url"] = "/uploads/recruiters/rec1/candidates/bulk/b7/b7_Aarav_CV.docx"
    out = ingest.parse_candidate(doc, str(tmp_path))
    assert out["status"] == "parsed", out.get("reason")
    assert sync_cv_available(doc["cv"], str(tmp_path)) is True
    # Parsed once; the same URL is not parsed again, a replaced file is.
    assert not ingest.needs_parse({**doc, "cvParse": out})
    doc2 = {**doc, "cv": {**doc["cv"], "url": doc["cv"]["url"].replace("b7_", "b8_")}}
    assert ingest.needs_parse({**doc2, "cvParse": out})


def test_drive_cvs_and_path_tricks_in_the_url_are_not_read(tmp_path):
    drive = candidate(1, "x.pdf")
    drive["cv"]["url"] = "/api/drive_file/1AbC"
    assert ingest.parse_candidate(drive, str(tmp_path))["reason"] == "in_google_drive"
    (tmp_path.parent / "outside.docx").write_bytes(docx_bytes("\n".join(CV_LINES)))
    trick = candidate(2, "outside.docx")
    trick["cv"]["url"] = "/uploads/../outside.docx"
    assert ingest.parse_candidate(trick, str(tmp_path))["reason"] == "file_missing"
