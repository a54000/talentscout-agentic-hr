"""TS-E8-05 (FR-VER-5): email replies are linked to the verification message they answer; bounces
make the outcome unreachable; STOP from the candidate opts them out (TS-E8-09). Synthetic mail only."""

from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest

from app.audit.events import MemoryAuditSink
from app.verification import replies
from app.verification.batches import email_hash
from app.verification.store import MemoryVerificationStore

MID = "vm_0a1b2c3d4e5f6071"
OTHER = "vm_ffffffffffffffff"
TO = "person1@example.com"
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


class Mailer:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, message_id):
        self.sent.append((to, subject))
        return "<x@test>"


def store():
    s = MemoryVerificationStore()
    for mid, to in ((MID, TO), (OTHER, "person2@example.com")):
        s.msgs[mid] = {"_id": mid, "batchId": "vb_20261207_0a1b2c3d", "submissionRef": "ats:1", "to": to,
                       "status": "sent", "subject": "Your application (ref 0A1B2C3D)"}  # fmt: skip
    return s


def mail(
    body="Yes, he called me on Monday.", sender=TO, subject="Re: Your application", headers=None, html=False
):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = f"Synthetic Person <{sender}>", "verify@hrguru.example", subject
    m["Message-ID"] = f"<reply-{abs(hash((body, sender, subject)))}@mail.example>"
    for k, v in (headers or {}).items():
        m[k] = v
    if html:
        m.set_content(body, subtype="html")
    else:
        m.set_content(body)
    return bytes(m)


def bounce(original=MID):
    return (
        "From: Mail Delivery Subsystem <MAILER-DAEMON@mail.example>\r\n"
        "To: verify@hrguru.example\r\nSubject: Delivery Status Notification (Failure)\r\n"
        "Message-ID: <bounce-1@mail.example>\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="B"\r\n\r\n'
        "--B\r\nContent-Type: text/plain\r\n\r\nThe address was not found.\r\n"
        "--B\r\nContent-Type: message/delivery-status\r\n\r\nFinal-Recipient: rfc822; nobody@example.com\r\n"
        "Action: failed\r\nStatus: 5.1.1\r\n\r\n"
        "--B\r\nContent-Type: text/rfc822-headers\r\n\r\n"
        f"Message-ID: <{original}@hrguru.example>\r\nSubject: Your application\r\n\r\n--B--\r\n"
    ).encode()


def file(s, raw, mailer=None, sink=None):
    return replies.handle(s, mailer or Mailer(), sink, replies.parse(raw), now=NOW)


def test_a_reply_is_linked_by_its_headers_with_only_the_new_text_kept():
    s = store()
    body = "Yes, he called me on Monday.\nNotice is 60 days.\n\n"
    body += "On Mon, 7 Dec 2026, HR Guru wrote:\n> Dear Synthetic"
    raw = mail(body, headers={"In-Reply-To": f"<{MID}@hrguru.example>"})
    assert file(s, raw) == "reply"
    (reply,) = s.replies.values()
    assert reply["messageId"] == MID and reply["kind"] == "reply" and reply["fromCandidate"] is True
    assert reply["text"] == "Yes, he called me on Monday.\nNotice is 60 days."
    assert reply["classification"] == "pending"  # for the local classifier (TS-E8-06)
    assert reply["retentionUntil"] == NOW + timedelta(days=365)
    assert s.message(MID)["status"] == "replied" and s.message(MID)["repliedAt"] == NOW
    assert file(s, raw) == "duplicate" and len(s.replies) == 1  # the same mail seen again changes nothing


def test_without_headers_the_reference_in_the_subject_links_it():
    s = store()
    raw = mail("Correct, all fine.", subject="RE: Your application for AWS Cloud Architect (ref 0A1B2C3D)")
    assert file(s, raw) == "reply"
    assert next(iter(s.replies.values()))["messageId"] == MID


def test_an_html_only_reply_is_read_as_text():
    s = store()
    raw = mail("<div>Yes, correct.</div><div>Thanks</div>", headers={"References": f"<{MID}@x>"}, html=True)
    file(s, raw)
    assert next(iter(s.replies.values()))["text"] == "Yes, correct.\nThanks"


def test_a_bounce_makes_the_outcome_unreachable():
    s = store()
    assert file(s, bounce()) == "bounce"
    m = s.message(MID)
    assert m["status"] == "bounced" and m["outcome"] == "unreachable"
    (rec,) = s.replies.values()
    assert rec["kind"] == "bounce" and rec["text"] == "" and rec["classification"] is None


def test_stop_from_the_candidate_opts_them_out_with_one_confirmation():
    s, mailer, sink = store(), Mailer(), MemoryAuditSink()
    assert file(s, mail("STOP", headers={"In-Reply-To": f"<{MID}@x>"}), mailer, sink) == "stop"
    assert email_hash(TO) in s.opted_out()
    assert mailer.sent == [(TO, "You will not hear from us again")]
    assert [e["type"] for e in sink.events] == ["opt_out"]


def test_the_unsubscribe_button_mail_counts_as_stop():
    s = store()
    assert file(s, mail("", subject=f"STOP {MID}")) == "stop"
    assert email_hash(TO) in s.opted_out()


def test_stop_from_someone_else_is_kept_as_a_reply_but_opts_nobody_out():
    s = store()
    assert (
        file(s, mail("STOP", sender="someone@else.example", headers={"In-Reply-To": f"<{MID}@x>"})) == "reply"
    )
    assert s.opted_out() == set()
    assert next(iter(s.replies.values()))["fromCandidate"] is False


def test_unmatched_mail_is_not_stored():
    s = store()
    assert file(s, mail("Hello, any jobs?", subject="Job enquiry")) == "unmatched"
    assert file(s, mail("x", subject="(ref 99999999)")) == "unmatched"
    assert s.replies == {}


@pytest.mark.parametrize(
    ("body", "kept"),
    [("Fine\n-- \nSignature", "Fine"), ("Yes\n\n-----Original Message-----\nFrom: x", "Yes"),
     ("> quoted only\nMy answer", "My answer")],
)  # fmt: skip
def test_quoted_history_and_signatures_are_cut(body, kept):
    assert replies.new_text(body) == kept


class FakeImap:
    mails: dict[bytes, bytes] = {}
    flags: dict[bytes, str] = {}

    def __init__(self, host, port, timeout):
        assert port == 993

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, password):
        assert user == "verify@hrguru.example"

    def select(self, box):
        return "OK", [b"2"]

    def uid(self, command, *args):
        if command == "search":
            return "OK", [b" ".join(self.mails)]
        if command == "fetch":
            assert args[1] == "(BODY.PEEK[])"  # reading does not mark it seen
            return "OK", [(b"1 (BODY[] {n}", self.mails[args[0]]), b")"]
        if command == "store":
            self.flags[args[0]] = args[2]
            return "OK", []
        raise AssertionError(command)


def test_the_inbox_files_unseen_mail_and_stars_what_it_cannot_match(monkeypatch):
    s = store()
    FakeImap.mails = {
        b"1": mail("All correct", headers={"In-Reply-To": f"<{MID}@x>"}),
        b"2": mail("hi", subject="?"),
    }
    FakeImap.flags = {}
    monkeypatch.setattr("imaplib.IMAP4_SSL", FakeImap)
    assert replies.ImapInbox({}).poll(lambda m: "x") == {}  # not configured: nothing read
    env = {"AGENTS_IMAP_HOST": "imap.example.com", "AGENTS_SMTP_USER": "verify@hrguru.example",
           "AGENTS_SMTP_PASSWORD": "app-password"}  # fmt: skip
    inbox = replies.ImapInbox(env)
    counts = replies.poll_inbox(s, Mailer(), None, inbox)
    assert counts == {"reply": 1, "unmatched": 1}
    assert FakeImap.flags == {b"1": "(\\Seen)", b"2": "(\\Seen \\Flagged)"}
