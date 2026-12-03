"""Reply capture (TS-E8-05, FR-VER-5): candidates' email replies and bounces, read from the
verification mailbox over IMAP every few minutes and linked to the verification message.

- **Matching**, most reliable first: the `In-Reply-To` / `References` headers (every sent message
  has the Message-ID `<vm_…@domain>`), then a `vm_…` id anywhere in the subject (the Unsubscribe
  button's mailto writes `STOP vm_…`), then the reference in the subject, `(ref ABCDEF12)`, which
  is the first 8 hex digits of the message id.
- **Bounces** (a delivery-status report, or mail from MAILER-DAEMON / postmaster) are matched by
  the `vm_…` id inside the returned original, and the message's outcome is `unreachable`.
- **Replies** are stored in `verification_replies` with the new text only (quoted history cut),
  whether the sender is the address the message went to, and `classification: pending` for the
  local classifier (TS-E8-06). The message becomes `replied`. A reply whose first word is STOP,
  from the address the message went to, opts the candidate out (TS-E8-09).
- **Replies are candidate data:** they stay in MongoDB, are never logged or sent to a cloud model,
  and expire 12 months after receipt (`retentionUntil`, a TTL index; DPDP pack section 4).
- **Each mail is handled once:** the reply's id is a hash of its Message-ID, so a mail seen again
  (a restart, a second poll) changes nothing. Unmatched mail is not stored: it is counted and
  starred in the mailbox for a person.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Protocol

from app.verification.optout import is_stop, opt_out

log = logging.getLogger("talentscout.verification")
RETENTION = timedelta(days=365)
MESSAGE_ID = re.compile(r"vm_[0-9a-f]{16}")
REFERENCE = re.compile(r"\(ref ([0-9A-F]{8})\)")
BOUNCE_SENDERS = re.compile(r"^(mailer-daemon|postmaster)@", re.I)
# A line that opens the quoted original: "On <date>, <name> wrote:" and the Outlook header block.
QUOTE_START = re.compile(r"^\s*(On .{4,200} wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+)\s*$", re.I)
MAX_TEXT = 4000  # characters kept of a reply; the classifier needs the answer, not the thread


@dataclass
class Mail:
    mail_id: str  # the sender's Message-ID (or a hash of the raw mail when it has none)
    sender: str
    subject: str
    refs: list[str] = field(default_factory=list)  # In-Reply-To and References
    text: str = ""
    bounce: bool = False
    raw: str = ""  # only to find the original's id in a bounce; never stored


class ReplyStore(Protocol):
    def message(self, message_id: str) -> dict[str, Any] | None: ...
    def message_by_reference(self, reference: str) -> dict[str, Any] | None: ...
    def save_reply(self, reply: dict[str, Any]) -> bool: ...  # False when this mail is already stored
    def mark_message(self, message_id: str, fields: dict[str, Any]) -> None: ...


def _text(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, UnicodeDecodeError):
        return ""
    if part.get_content_type() == "text/html":
        content = re.sub(r"<(br|/p|/div)\b[^>]*>", "\n", content, flags=re.I)
        content = re.sub(r"<[^>]+>", "", content)
    return str(content)


def new_text(body: str) -> str:
    """The reply's own words: stop at the quoted original, drop '>' lines and the signature dash."""
    kept = []
    for line in body.replace("\r\n", "\n").split("\n"):
        if QUOTE_START.match(line) or line.strip() == "--":
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line.rstrip())
    return "\n".join(kept).strip()[:MAX_TEXT]


def parse(raw: bytes) -> Mail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)
    sender = parseaddr(str(msg.get("From", "")))[1].strip().lower()
    subject = str(msg.get("Subject", ""))
    refs = " ".join(str(msg.get(h, "")) for h in ("In-Reply-To", "References"))
    report = msg.get_content_type() == "multipart/report"
    bounce = report or bool(BOUNCE_SENDERS.match(sender))
    mail_id = str(msg.get("Message-ID", "")).strip() or hashlib.sha256(raw).hexdigest()
    return Mail(
        mail_id=mail_id,
        sender=sender,
        subject=subject,
        refs=MESSAGE_ID.findall(refs),
        text="" if bounce else new_text(_text(msg)),
        bounce=bounce,
        raw=raw.decode("utf-8", "replace") if bounce else "",
    )


def match(store: ReplyStore, mail: Mail) -> dict[str, Any] | None:
    """The verification message this mail answers, or None."""
    candidates = list(mail.refs) + MESSAGE_ID.findall(mail.subject)
    if mail.bounce:
        candidates += MESSAGE_ID.findall(mail.raw)
    for mid in candidates:
        m = store.message(mid)
        if m is not None:
            return m
    ref = REFERENCE.search(mail.subject)
    return store.message_by_reference(ref.group(1).lower()) if ref else None


def _wants_stop(mail: Mail) -> bool:
    # A typed reply starting with STOP, or the Unsubscribe button's mail (subject "STOP vm_…", no text)
    return is_stop(mail.text) or (is_stop(mail.subject) and not mail.text.strip())


def handle(store: Any, mailer: Any, audit_sink: Any, mail: Mail, now: datetime | None = None) -> str:
    """File one mail. Returns what happened: bounce, reply, stop, duplicate or unmatched."""
    now = now or datetime.now(UTC)
    m = match(store, mail)
    if m is None:
        return "unmatched"
    from_candidate = mail.sender == str(m.get("to", "")).lower()
    kind = "bounce" if mail.bounce else "reply"
    reply = {
        "_id": hashlib.sha256(mail.mail_id.encode()).hexdigest(),
        "messageId": m["_id"], "batchId": m.get("batchId"), "submissionRef": m.get("submissionRef"),
        "kind": kind, "receivedAt": now, "fromCandidate": from_candidate,
        "text": mail.text, "classification": None if mail.bounce else "pending",
        "retentionUntil": now + RETENTION,
    }  # fmt: skip
    if not store.save_reply(reply):
        return "duplicate"
    if mail.bounce:
        store.mark_message(m["_id"], {"status": "bounced", "outcome": "unreachable", "repliedAt": now})
        return "bounce"
    store.mark_message(m["_id"], {"status": "replied", "repliedAt": now})
    if from_candidate and _wants_stop(mail):
        opt_out(store, mailer, audit_sink, m["_id"], "reply")
        return "stop"
    return "reply"


class ImapInbox:
    """The verification mailbox over IMAP with TLS. Settings from the environment only:
    AGENTS_IMAP_HOST, AGENTS_IMAP_PORT (993), and the same user and app password as SMTP unless
    AGENTS_IMAP_USER / AGENTS_IMAP_PASSWORD are set. Reads unseen mail from INBOX and marks each one
    seen only after it has been filed, so a crash re-reads it (and filing is idempotent)."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        env = env if env is not None else dict(os.environ)
        self.host = env.get("AGENTS_IMAP_HOST", "")
        self.port = int(env.get("AGENTS_IMAP_PORT", "993") or 993)
        self.user = env.get("AGENTS_IMAP_USER") or env.get("AGENTS_SMTP_USER", "")
        self.password = env.get("AGENTS_IMAP_PASSWORD") or env.get("AGENTS_SMTP_PASSWORD", "")

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self.password)

    def poll(self, file_one: Any, limit: int = 200) -> dict[str, int]:
        counts: dict[str, int] = {}
        if not self.configured:
            return counts
        with imaplib.IMAP4_SSL(self.host, self.port, timeout=60) as imap:
            imap.login(self.user, self.password)
            imap.select("INBOX")
            _, data = imap.uid("search", None, "UNSEEN")
            for uid in (data[0] or b"").split()[:limit]:
                _, parts = imap.uid("fetch", uid, "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw is None:
                    continue
                outcome = file_one(parse(raw))
                counts[outcome] = counts.get(outcome, 0) + 1
                # Unmatched mail is starred for a person to look at; nothing of it is stored.
                flags = "(\\Seen \\Flagged)" if outcome == "unmatched" else "(\\Seen)"
                imap.uid("store", uid, "+FLAGS", flags)
        return counts


def poll_inbox(store: Any, mailer: Any, audit_sink: Any, inbox: Any) -> dict[str, int]:
    counts = inbox.poll(lambda mail: handle(store, mailer, audit_sink, mail))
    if counts:
        log.info("verification inbox: %s", counts)  # counts only
    return counts
