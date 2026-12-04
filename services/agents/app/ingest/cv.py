"""CV parsing for candidates synced from the ATS (TS-E2-07, FR-CAND-0).

For each candidate whose CV file is on the ATS uploads volume (mounted read-only):
  file -> text (.docx, .pdf, .txt) -> resume.parse (structured fields) -> sections (for chunking,
  TS-E2-02) -> stored on the candidate as `cvParse`.

- The raw CV text is never stored. Sections are kept only after masking: emails, phone numbers,
  links and the candidate's name become [email], [phone], [link], [name].
- A CV that cannot be read is stored as `needs_review` with the reason (unsupported format, no
  text such as a scanned PDF, encrypted, too large, unreadable), never silently dropped.
- Candidates without a CV file are `not_available` (most older CVs were lost with the EC2 host).
- Local only: no model is involved, so real CVs never leave the Mac (BR-4).
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile
from datetime import UTC, datetime
from html import unescape
from typing import Any

from app.tools.parsers import PARSER_VERSION, ParseError, resume_parse

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_DOCX_XML_BYTES = 20 * 1024 * 1024  # guards against zip bombs
MAX_PDF_PAGES = 20
MIN_TEXT_CHARS = 80  # less than this from a PDF means a scanned image, not a text CV
# 1.1: CVs are found by their ATS path (cv_url), not only by name in the top folder.
INGEST_VERSION = f"cv-ingest@1.1/{PARSER_VERSION}"

SECTION_HEADINGS = {
    "summary": ("summary", "profile", "professional summary", "career objective", "objective", "about me"),
    "experience": ("experience", "work experience", "professional experience", "employment history",
                   "work history", "career history"),
    "skills": ("skills", "technical skills", "key skills", "core skills", "skill set", "technologies"),
    "projects": ("projects", "key projects", "project experience"),
    "education": ("education", "academic qualifications", "qualifications", "academics"),
    "certifications": ("certifications", "certificates", "licenses and certifications"),
}  # fmt: skip
_HEADING = {h: name for name, heads in SECTION_HEADINGS.items() for h in heads}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
# Protected attributes (HLD: fairness; TS-E5-08): not job-relevant, so never stored, embedded or
# sent to a model. "Gender: Female", "Religion: ...", "DOB: ..." keep the label, lose the value;
# gendered pronouns become neutral and honorifics go.
_PERSONAL = re.compile(
    r"\b(gender|sex|marital\s+status|religion|caste|date\s+of\s+birth|d\.?o\.?b\.?|age"
    r"|(?:father|mother|husband|wife)'?s\s+name|spouse(?:'?s\s+name)?)\s*[:\-]\s*[^|\n]*",
    re.I,
)
_GENDERED = {"he": "they", "she": "they", "him": "them", "his": "their", "her": "their", "hers": "theirs",
             "himself": "themselves", "herself": "themselves"}  # fmt: skip
_PRONOUN = re.compile(r"\b(" + "|".join(_GENDERED) + r")\b", re.I)
_HONORIFIC = re.compile(r"\b(?:Mr|Mrs|Ms|Shri|Smt|Kumari)\.?\s+(?=[A-Z\[])")


class Unreadable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- text extraction -----------------------------------------------------------------------------
def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            info = z.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise Unreadable("too_large")
            xml = z.read(info).decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, KeyError):
        raise Unreadable("unreadable_docx") from None
    paragraphs = []
    for para in xml.split("</w:p>"):
        texts = re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", para)
        if texts:
            paragraphs.append(unescape("".join(texts)))
    return "\n".join(paragraphs)


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise Unreadable("encrypted_pdf")
        pages = reader.pages[:MAX_PDF_PAGES]
        return "\n".join((page.extract_text() or "") for page in pages)
    except Unreadable:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError):
        raise Unreadable("unreadable_pdf") from None


def extract_text(path: str) -> str:
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        raise Unreadable("too_large")
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as handle:
        data = handle.read()
    if ext == ".docx":
        text = _docx_text(data)
    elif ext == ".pdf":
        text = _pdf_text(data)
    elif ext == ".txt":
        text = data.decode("utf-8", errors="replace")
    else:  # .doc, .rtf, images...: not readable without extra tools
        raise Unreadable(f"unsupported_format:{ext or 'none'}")
    if len(re.sub(r"\s+", "", text)) < MIN_TEXT_CHARS:
        raise Unreadable("no_text" if ext == ".pdf" else "empty")
    return text


# --- masking and sections -------------------------------------------------------------------------
def mask(text: str, names: tuple[str, ...] = ()) -> str:
    """Replace contact details, the candidate's name and protected attributes (`neutral`). Used for
    everything stored, embedded or sent to a model."""
    out = _URL.sub("[link]", _EMAIL.sub("[email]", text))
    out = _PHONE.sub("[phone]", out)
    for name in names:
        for word in sorted({name, *name.split()}, key=len, reverse=True):
            if len(word) > 2:
                out = re.sub(r"(?<!\w)" + re.escape(word) + r"(?!\w)", "[name]", out, flags=re.I)
    return neutral(out)


def neutral(text: str) -> str:
    """Protected attributes out: personal-details values, gendered pronouns and honorifics."""
    out = _PERSONAL.sub(lambda m: f"{m.group(1)}: [removed]", text)
    out = _HONORIFIC.sub("", out)

    def swap(m: re.Match[str]) -> str:
        word = _GENDERED[m.group(1).lower()]
        return word.capitalize() if m.group(1)[0].isupper() else word

    return _PRONOUN.sub(swap, out)


def _heading(line: str) -> tuple[str, str] | None:
    """'EXPERIENCE' -> ('experience', ''); 'Skills: AWS, Terraform' -> ('skills', 'AWS, Terraform')."""
    head, sep, rest = line.partition(":")
    key = re.sub(r"[^a-z ]", "", head.lower()).strip()
    if key in _HEADING and (sep or len(line) <= 40):
        return _HEADING[key], rest.strip()
    return None


def sections(text: str) -> list[dict[str, str]]:
    """Split a CV into sections; lines before the first heading are the header (contact details)."""
    out: list[dict[str, Any]] = [{"name": "header", "lines": []}]
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        found = _heading(line)
        if found:
            name, rest = found
            out.append({"name": name, "lines": [rest] if rest else []})
        else:
            out[-1]["lines"].append(line)
    merged: dict[str, list[str]] = {}
    for s in out:
        if s["lines"]:
            merged.setdefault(s["name"], []).extend(s["lines"])
    return [{"name": k, "text": "\n".join(v)} for k, v in merged.items()]


# --- where the CV file is ---------------------------------------------------------------------------
def locate(cv: dict[str, Any], uploads_dir: str | None) -> tuple[str | None, str]:
    """(path, reason). The ATS saves CVs in subfolders and records the path in cv_url
    ("/uploads/recruiters/<owner>/candidates/bulk/<batch>/<file>"); older rows only have a name in
    the top folder. CVs kept in Google Drive ("/api/drive_file/<id>") are not on the volume."""
    url, filename = (cv.get("url") or "").strip(), (cv.get("filename") or "").strip()
    if not uploads_dir or not (url or filename):
        return None, "no_cv_file"
    if url.startswith("/api/drive_file/"):
        return None, "in_google_drive"
    root = os.path.realpath(uploads_dir)
    tries = []
    if url.startswith("/uploads/"):
        tries.append(url[len("/uploads/") :])
    if filename:
        tries.append(os.path.basename(filename))
    for rel in tries:
        path = os.path.realpath(os.path.join(root, rel))
        if path.startswith(root + os.sep) and os.path.isfile(path):  # never outside the volume
            return path, ""
    return None, "file_missing"


# --- one candidate --------------------------------------------------------------------------------
def parse_candidate(doc: dict[str, Any], uploads_dir: str | None) -> dict[str, Any]:
    now = datetime.now(UTC)
    cv = doc.get("cv") or {}
    filename = cv.get("filename") or ""
    base = {"ingestVersion": INGEST_VERSION, "filename": filename, "url": cv.get("url") or "",
            "parsedAt": now, "cvAvailable": bool(cv.get("available"))}  # fmt: skip
    path, reason = locate(cv, uploads_dir)
    if path is None:
        return {**base, "status": "not_available", "reason": reason}
    pii = doc.get("pii") or {}
    names = tuple(n for n in [pii.get("name", "")] if n)
    try:
        text = extract_text(path)
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        fields = resume_parse(
            text[:60_000],
            {
                "currentRole": doc.get("currentTitle", ""),
                "currentCompany": doc.get("currentCompany", ""),
                "experienceYears": str(doc.get("totalExperienceYears") or ""),
                "keySkills": ", ".join(doc.get("skills") or []),
                "location": doc.get("location", ""),
                "candidateName": pii.get("name", ""),
            },
        )
    except Unreadable as exc:
        return {**base, "status": "needs_review", "reason": exc.reason}
    except ParseError as exc:
        return {**base, "status": "needs_review", "reason": f"parse_failed:{exc.code}"}
    secs = [{"name": s["name"], "text": mask(s["text"], names)} for s in sections(text)]
    return {**base, "status": "parsed", "fileSha256": digest, "fields": fields, "sections": secs}


def needs_parse(doc: dict[str, Any]) -> bool:
    """Parse when never parsed, the CV file changed, the parser changed, or a missing file appeared."""
    done = doc.get("cvParse")
    cv = doc.get("cv") or {}
    if not done:
        return True
    if done.get("ingestVersion") != INGEST_VERSION or done.get("filename") != (cv.get("filename") or ""):
        return True
    if done.get("url", "") != (cv.get("url") or ""):  # the ATS replaced the file
        return True
    # A missing file is tried again only once the connector has seen it appear (no retry loop).
    return done.get("status") == "not_available" and bool(cv.get("available")) and not done.get("cvAvailable")
