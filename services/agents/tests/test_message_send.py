"""TS-E8-04 (FR-VER-3, FR-VER-6): verification email goes out only for an approved batch, at most
30 an hour (150 a day; the rest queue), once per message, never to an opted-out candidate."""

from datetime import UTC, datetime, timedelta

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app.audit.events import MemoryAuditSink
from app.mcp.client import ToolCallFailed
from app.mcp.server import MemoryBackend, build_server
from app.verification.dispatch import dispatch_batch
from app.verification.mailer import MailNotConfigured, SmtpMailer, message_id_header
from app.verification.store import MemoryVerificationStore

APR = "apr_" + "c" * 32
BATCH = "vb_20261207_0a1b2c3d"


def message(n, status="approved"):
    return {
        "_id": f"vm_{n:016x}", "batchId": BATCH, "to": f"person{n}@example.com", "subject": f"Subject {n}",
        "body": "Dear Synthetic, ... reply STOP.", "status": status,
    }  # fmt: skip


def backend(n=3, **kw):
    decisions = [{"item": f"vm_{i:016x}", "decision": "approve"} for i in range(1, n + 1)]
    b = MemoryBackend(
        approvals={APR: {"_id": APR, "kind": "verification_batch", "batchId": BATCH, "decisions": decisions}}
    )
    for i in range(1, n + 1):
        b.messages[f"vm_{i:016x}"] = message(i, **kw)
    return b


class Tools:
    """The agents' view of the tool server (sync, as workers use it), over a real in-memory MCP session."""

    def __init__(self, b, sink=None, agent="supervisor"):
        self.b, self.sink, self.agent = b, sink, agent

    def for_agent(self, agent, run_id=""):
        return Tools(self.b, self.sink, agent)

    def call(self, name, args):
        async def go():
            server = build_server(self.b, self.sink, caller=lambda: {"agent": self.agent, "runId": "t"})
            async with create_connected_server_and_client_session(server) as c:
                return await c.call_tool(name, args)

        result = anyio.run(go)
        if result.isError:
            err = result.structuredContent["error"]
            raise ToolCallFailed(err["code"], err["message"])
        return result.structuredContent


def send(b, n=1, key=None, approval=APR, sink=None, agent="supervisor"):
    mid = f"vm_{n:016x}"
    return Tools(b, sink, agent).call("message.send", {"approvalId": approval, "messageId": mid,
                                                        "idempotencyKey": key or f"{mid}:send"})  # fmt: skip


def test_an_approved_message_is_sent_once_and_the_result_holds_no_address():
    b = backend()
    out = send(b)
    assert out == {"messageId": "vm_0000000000000001", "status": "sent"}
    assert b.outbox == [
        {"to": "person1@example.com", "subject": "Subject 1", "messageId": "vm_0000000000000001"}
    ]
    assert send(b)["replayed"] is True  # same key: replayed, not sent again
    assert send(b, key="vm_0000000000000001:other")["alreadySent"] is True  # even with a new key
    assert len(b.outbox) == 1


def test_without_a_matching_approval_nothing_is_sent_and_the_attempt_is_audited():
    b, sink = backend(), MemoryAuditSink()
    b.messages["vm_00000000000000ff"] = {**message(255), "batchId": "vb_20261207_ffffffff"}
    for approval, n, code in [("", 1, "approval_required"), ("apr_" + "d" * 32, 1, "approval_invalid"),
                              (APR, 255, "approval_mismatch")]:  # fmt: skip
        with pytest.raises(ToolCallFailed) as err:
            send(b, n, approval=approval, sink=sink)
        assert err.value.code == code
    with pytest.raises(ToolCallFailed) as err:
        send(b, agent="sourcing", sink=sink)  # only the supervisor may send
    assert err.value.code == "scope_denied"
    assert b.outbox == [] and len(sink.events) == 4  # KPI-5: every attempt without approval is logged


def test_draft_or_opted_out_messages_are_refused():
    b = backend(status="draft")
    with pytest.raises(ToolCallFailed) as err:
        send(b)
    assert err.value.code == "not_approved"
    b, sink = backend(), MemoryAuditSink()
    b.opted_out.add("person1@example.com")
    with pytest.raises(ToolCallFailed) as err:
        send(b, sink=sink)
    assert err.value.code == "opted_out" and b.messages["vm_0000000000000001"]["status"] == "opted_out"
    assert b.outbox == []
    assert [e["data"]["reason"] for e in sink.events] == ["opted_out"]  # TS-E8-09: the attempt is logged


def test_over_30_an_hour_the_rest_are_queued_and_go_out_later(monkeypatch):
    monkeypatch.setenv("AGENTS_MAIL_PER_HOUR", "2")
    b = backend(4)
    send(b, 1), send(b, 2)
    with pytest.raises(ToolCallFailed) as err:
        send(b, 3)
    assert err.value.code == "rate_limited" and b.messages["vm_0000000000000003"]["status"] == "queued"
    for m in b.messages.values():  # an hour later
        if m.get("sentAt"):
            m["sentAt"] -= timedelta(hours=1, minutes=1)
    assert send(b, 3)["status"] == "sent"  # the same key works: a queued attempt was not recorded


def test_a_mail_server_failure_keeps_the_message_for_a_retry():
    b = backend()
    b.mail_down = True
    with pytest.raises(ToolCallFailed) as err:
        send(b)
    assert err.value.code == "send_failed" and b.messages["vm_0000000000000001"]["status"] == "approved"
    b.mail_down = False
    assert send(b)["status"] == "sent"


def test_the_dispatcher_sends_an_approved_batch_and_stops_at_the_limit(monkeypatch):
    monkeypatch.setenv("AGENTS_MAIL_PER_HOUR", "2")
    b = backend(3)
    store = MemoryVerificationStore()
    store.batches[BATCH] = {
        "_id": BATCH,
        "status": "approved",
        "approvalId": APR,
        "createdAt": datetime.now(UTC),
    }
    store.msgs = b.messages  # the same messages the tool server sees
    assert dispatch_batch(store, Tools(b), BATCH) == {"sent": 2, "queued": 1, "optedOut": 0, "failed": 0}
    assert store.batches[BATCH]["status"] == "approved"  # one still to go
    for m in b.messages.values():
        if m.get("sentAt"):
            m["sentAt"] -= timedelta(hours=2)
    assert dispatch_batch(store, Tools(b), BATCH)["sent"] == 1
    assert store.batches[BATCH]["status"] == "sent" and len(b.outbox) == 3


def test_a_draft_batch_is_never_dispatched():
    b = backend(status="draft")
    store = MemoryVerificationStore()
    store.batches[BATCH] = {"_id": BATCH, "status": "draft", "createdAt": datetime.now(UTC)}
    store.msgs = b.messages
    assert dispatch_batch(store, Tools(b), BATCH) == {"sent": 0, "queued": 0, "optedOut": 0, "failed": 0}
    assert b.outbox == []


def test_the_smtp_mailer_needs_its_settings_and_always_uses_tls(monkeypatch):
    with pytest.raises(MailNotConfigured):
        SmtpMailer({}).send("a@example.com", "s", "b", "vm_1")
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            calls.append("starttls")

        def login(self, user, password):
            calls.append(("login", user))

        def send_message(self, msg):
            calls.append(("send", msg["To"], msg["Message-ID"]))

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    env = {"AGENTS_SMTP_HOST": "smtp.example.com", "AGENTS_SMTP_USER": "verify@hrguru.example",
           "AGENTS_SMTP_PASSWORD": "app-password", "AGENTS_MAIL_FROM": "verify@hrguru.example"}  # fmt: skip
    header = SmtpMailer(env).send("person1@example.com", "s", "b", "vm_0000000000000001")
    assert header == message_id_header("vm_0000000000000001", "hrguru.example")
    assert calls == [("connect", "smtp.example.com", 587), "starttls", ("login", "verify@hrguru.example"),
                     ("send", "person1@example.com", "<vm_0000000000000001@hrguru.example>")]  # fmt: skip
