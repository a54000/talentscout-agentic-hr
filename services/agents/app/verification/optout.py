"""Email opt-out (TS-E8-09, FR-VER-7, NFR-2): a candidate who replies STOP, or opens the
unsubscribe link in a verification email, is never contacted for verification again.

- **Kept as a hashed contact.** `opt_outs` holds the sha256 of the lower-cased address (the id),
  when, how (`reply` or `link`) and the message it came from; never the address itself. Batch
  drafting leaves the hash out and `message.send` refuses it, so it survives re-imports from the
  ATS and new batches.
- **Exactly one confirmation.** The first opt-out sends one short confirmation email; a second
  STOP or click finds the hash already there and sends nothing. If the mailbox is down, the
  confirmation waits (`pending`) and the dispatcher retries it, reading the address from the
  original message, so the opt-out record never needs it.
- **Messages not yet sent** to that address (draft, approved or queued) are marked `opted_out`.
- **Unsubscribe link:** `<AGENTS_UNSUBSCRIBE_BASE_URL>?m=<messageId>&t=<token>`, where the token is
  an HMAC of the message id with `AGENTS_UNSUBSCRIBE_SECRET`. Without both settings, drafts carry
  no link and candidates reply STOP (the `List-Unsubscribe` mail header still offers a mailto).
- Every opt-out is an `opt_out` audit event: source and counts, never the address.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlencode

from app.verification.batches import email_hash

log = logging.getLogger("talentscout.verification")
NOT_SENT = ("draft", "approved", "queued")
CONFIRMATION = {
    "subject": "You will not hear from us again",
    "body": (
        "Hello,\n\nYou asked us to stop. HR Guru will not email you again to verify an application."
        "\n\nThis is the only confirmation we will send.\n\nHR Guru recruitment team"
    ),
}
_QUOTED = re.compile(r"^\s*>")
_FIRST_WORD = re.compile(r"[A-Za-z]+")


class OptOutStore(Protocol):
    def message(self, message_id: str) -> dict[str, Any] | None: ...
    def add_opt_out(self, record: dict[str, Any]) -> bool: ...  # False when the hash is already there
    def cancel_unsent(self, to: str) -> int: ...
    def set_opt_out(self, key: str, fields: dict[str, Any]) -> None: ...
    def pending_confirmations(self) -> list[dict[str, Any]]: ...


def is_stop(reply: str) -> bool:
    """Is the first word of the reply STOP (any case, punctuation ignored)? Quoted lines (">") and
    blank lines before it are skipped; anything after the first word does not matter."""
    for line in reply.splitlines():
        if not line.strip() or _QUOTED.match(line):
            continue
        word = _FIRST_WORD.match(line.strip())
        return bool(word) and word.group(0).lower() == "stop"
    return False


def _secret(env: dict[str, str] | None = None) -> str:
    return (env if env is not None else os.environ).get("AGENTS_UNSUBSCRIBE_SECRET", "")


def token(message_id: str, secret: str) -> str:
    return hmac.new(secret.encode(), message_id.encode(), hashlib.sha256).hexdigest()[:32]


def valid_token(message_id: str, presented: str, secret: str) -> bool:
    return bool(secret) and hmac.compare_digest(token(message_id, secret), presented)


def unsubscribe_url(message_id: str, env: dict[str, str] | None = None) -> str | None:
    """The link for one message, or None when the link is not configured."""
    env = env if env is not None else dict(os.environ)
    base, secret = env.get("AGENTS_UNSUBSCRIBE_BASE_URL", ""), _secret(env)
    if not base.startswith("https://") or not secret:
        return None
    return f"{base}?{urlencode({'m': message_id, 't': token(message_id, secret)})}"


def _confirm(store: OptOutStore, mailer: Any, key: str, message_id: str) -> str:
    m = store.message(message_id) or {}
    to = m.get("to")
    if not to:  # the message is gone (erased): nobody to confirm to
        store.set_opt_out(key, {"confirmation": "not_possible"})
        return "not_possible"
    try:
        mailer.send(to, CONFIRMATION["subject"], CONFIRMATION["body"], f"{message_id}-optout")
    except Exception as exc:  # MailNotConfigured or MailError: retried by the dispatcher
        store.set_opt_out(key, {"confirmation": "pending", "lastError": type(exc).__name__})
        return "pending"
    store.set_opt_out(key, {"confirmation": "sent", "confirmedAt": datetime.now(UTC)})
    return "sent"


def opt_out(store: OptOutStore, mailer: Any, audit_sink: Any, message_id: str, source: str) -> dict[str, Any]:
    """Opt out the address message `message_id` went to. `source`: `reply` (STOP) or `link`."""
    m = store.message(message_id)
    if m is None or not m.get("to"):
        raise LookupError("no such message")
    key = email_hash(m["to"])
    record = {"_id": key, "at": datetime.now(UTC), "source": source, "messageId": message_id,
              "confirmation": "pending"}  # fmt: skip
    if not store.add_opt_out(record):
        return {"status": "already_opted_out"}  # no second confirmation
    cancelled = store.cancel_unsent(m["to"])
    try:  # the opt-out stands even if the audit log is down: stopping contact comes first
        data = {"source": source, "messageId": message_id, "cancelled": cancelled}
        audit_sink.write({"runId": f"verify:{m.get('batchId', '')}", "ts": datetime.now(UTC),
                          "actor": "candidate", "type": "opt_out", "data": data})  # fmt: skip
    except Exception:
        log.exception("opt-out could not be audited (it still applies)")
    confirmation = _confirm(store, mailer, key, message_id)
    log.info("opt-out via %s: %d unsent cancelled, confirmation %s", source, cancelled, confirmation)
    return {"status": "opted_out", "cancelled": cancelled, "confirmation": confirmation}


def opt_out_by_reply(
    store: OptOutStore, mailer: Any, audit_sink: Any, message_id: str, reply: str
) -> dict[str, Any] | None:
    """For reply capture (TS-E8-05): a reply matched to `message_id` whose first word is STOP."""
    return opt_out(store, mailer, audit_sink, message_id, "reply") if is_stop(reply) else None


def retry_confirmations(store: OptOutStore, mailer: Any) -> int:
    """Send confirmations that could not go out at the time (one each, ever)."""
    sent = 0
    for rec in store.pending_confirmations():
        sent += _confirm(store, mailer, rec["_id"], rec["messageId"]) == "sent"
    return sent
