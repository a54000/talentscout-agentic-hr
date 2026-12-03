"""TS-E8-09 (FR-VER-7, NFR-2): a candidate who replies STOP or opens the unsubscribe link is opted
out, gets exactly one confirmation, and is left out of every later batch; the opt-out is a hash."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.audit.events import MemoryAuditSink
from app.verification import optout
from app.verification.batches import build_batch, draft, email_hash
from app.verification.mailer import MailError, SmtpMailer
from tests.test_verification_batches import LIVE, MONDAY, REQ, store, sub

SECRET = "s" * 32
ENV = {"AGENTS_UNSUBSCRIBE_BASE_URL": "https://ts.example.com/api/v1/unsubscribe",
       "AGENTS_UNSUBSCRIBE_SECRET": SECRET}  # fmt: skip


class Mailer:
    def __init__(self, down=False):
        self.sent, self.down = [], down

    def send(self, to, subject, body, message_id):
        if self.down:
            raise MailError("SMTPServerDisconnected")
        self.sent.append({"to": to, "subject": subject, "messageId": message_id})
        return f"<{message_id}@test>"


def batch_store(n=3):
    subs = [sub(i) for i in range(1, n + 1)]
    s = store(subs, flagged={x["externalRef"] for x in subs})  # all flagged: every one gets a message
    b = build_batch(s, MONDAY, "lead", LIVE)
    return s, b, s.messages(b["_id"])


@pytest.mark.parametrize(
    ("reply", "stop"),
    [("STOP", True), ("stop", True), ("  Stop.\nthanks", True), ("\n> quoted\n\nSTOP please", True),
     ("Please stop", False), ("Stopped working there", False), ("", False), ("> STOP", False)],
)  # fmt: skip
def test_the_first_word_of_the_reply_decides(reply, stop):
    assert optout.is_stop(reply) is stop


def test_stop_opts_out_once_with_one_confirmation_and_cancels_unsent_messages():
    s, b, msgs = batch_store()
    first = msgs[0]
    s.msgs[msgs[1]["_id"]]["to"] = first["to"]  # a second message to the same person, not yet sent
    mailer, sink = Mailer(), MemoryAuditSink()
    out = optout.opt_out_by_reply(s, mailer, sink, first["_id"], "STOP")
    assert out == {"status": "opted_out", "cancelled": 2, "confirmation": "sent"}
    assert mailer.sent == [{"to": first["to"], "subject": "You will not hear from us again",
                            "messageId": f"{first['_id']}-optout"}]  # fmt: skip
    assert s.message(msgs[1]["_id"])["status"] == "opted_out"
    assert s.message(msgs[2]["_id"])["status"] == "draft"  # someone else: untouched
    # kept as a hash only
    rec = s.opt_out_records[email_hash(first["to"])]
    assert "@" not in str(rec) and rec["source"] == "reply" and rec["confirmation"] == "sent"
    # audited without the address
    assert [e["type"] for e in sink.events] == ["opt_out"] and "@" not in str(sink.events)
    # a second STOP, or the link: no second confirmation
    assert optout.opt_out(s, mailer, sink, first["_id"], "link") == {"status": "already_opted_out"}
    assert len(mailer.sent) == 1
    assert optout.opt_out_by_reply(s, mailer, sink, msgs[2]["_id"], "Yes, I spoke to the recruiter") is None


def test_later_batches_leave_the_opted_out_candidate_out_even_after_a_re_import():
    s, _, msgs = batch_store()
    optout.opt_out(s, Mailer(), None, msgs[0]["_id"], "link")
    s.subs = [sub(i) for i in range(1, 4)]  # the ATS re-imports the same people
    again = build_batch(s, MONDAY, "lead", LIVE)
    assert again["counts"]["leftOut"]["optedOut"] == 1
    assert msgs[0]["to"] not in {m["to"] for m in s.messages(again["_id"])}


def test_a_confirmation_that_could_not_go_out_is_retried_once():
    s, _, msgs = batch_store()
    out = optout.opt_out(s, Mailer(down=True), None, msgs[0]["_id"], "reply")
    assert out["confirmation"] == "pending"
    mailer = Mailer()
    assert optout.retry_confirmations(s, mailer) == 1
    assert optout.retry_confirmations(s, mailer) == 0 and len(mailer.sent) == 1


def test_the_unsubscribe_link_is_signed_and_only_in_drafts_when_configured(monkeypatch):
    url = optout.unsubscribe_url("vm_0000000000000001", ENV)
    assert url.startswith("https://ts.example.com/api/v1/unsubscribe?m=vm_0000000000000001&t=")
    t = url.rsplit("=", 1)[1]
    assert optout.valid_token("vm_0000000000000001", t, SECRET)
    assert not optout.valid_token("vm_0000000000000002", t, SECRET)
    assert not optout.valid_token("vm_0000000000000001", t, "")
    assert optout.unsubscribe_url("vm_1", {**ENV, "AGENTS_UNSUBSCRIBE_BASE_URL": "http://insecure"}) is None
    req = REQ["ats:7"]
    monkeypatch.delenv("AGENTS_UNSUBSCRIBE_BASE_URL", raising=False)
    assert "unsubscribe" not in draft(sub(1), req, "REF", "vm_0000000000000001")["body"].lower()
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    assert f"Or unsubscribe with this link: {url}" in draft(sub(1), req, "REF", "vm_0000000000000001")["body"]


def test_every_verification_email_offers_a_one_click_unsubscribe_header(monkeypatch):
    class FakeSMTP:
        def __init__(self, *a, **k): ...
        def __enter__(self):
            return self  # noqa: E704

        def __exit__(self, *a):
            return False  # noqa: E704

        def starttls(self, context): ...
        def login(self, user, password): ...
        def send_message(self, msg): ...

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    env = {"AGENTS_SMTP_HOST": "smtp.example.com", "AGENTS_SMTP_USER": "verify@hrguru.example",
           "AGENTS_SMTP_PASSWORD": "app-password", "AGENTS_MAIL_FROM": "verify@hrguru.example"}  # fmt: skip
    m = SmtpMailer(env)
    m.send("person1@example.com", "s", "b", "vm_0000000000000001")
    assert (
        m.last_message["List-Unsubscribe"]
        == "<mailto:verify@hrguru.example?subject=STOP%20vm_0000000000000001>"
    )
    m = SmtpMailer({**env, **ENV})
    m.send("person1@example.com", "s", "b", "vm_0000000000000001")
    assert optout.unsubscribe_url("vm_0000000000000001", ENV) in m.last_message["List-Unsubscribe"]
    assert m.last_message["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    m.send("person1@example.com", "s", "b", "vm_0000000000000001-optout")  # the confirmation: no header
    assert m.last_message["List-Unsubscribe"] is None


def test_the_unsubscribe_endpoint_checks_the_token_and_answers_404_otherwise(monkeypatch):
    import app.main as main

    s, _, msgs = batch_store()
    mid = msgs[0]["_id"]
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(main, "get_verification_store", lambda: s)
    monkeypatch.setattr(main, "_mailer", lambda: Mailer())
    monkeypatch.setattr(main, "get_audit_sink", lambda: MemoryAuditSink())
    client = TestClient(main.app)
    headers = {"X-Service-Token": main.get_settings().service_token}
    good = optout.token(mid, SECRET)
    path = "/v1/verification/unsubscribe"
    r = client.post(
        "/v1/verification/unsubscribe", json={"messageId": mid, "token": "0" * 32}, headers=headers
    )
    assert r.status_code == 404 and s.opt_out_records == {}
    r = client.post(path, json={"messageId": mid, "token": good}, headers=headers)
    assert r.json() == {"status": "opted_out"}
    r = client.post(path, json={"messageId": mid, "token": good}, headers=headers)
    assert r.json() == {"status": "already_opted_out"}
    assert client.post(path, json={"messageId": mid, "token": good}).status_code in (
        401, 403)  # fmt: skip


def test_the_monday_fixture_is_a_monday():
    assert MONDAY == date(2026, 12, 7) and MONDAY.weekday() == 0
