"""Sending approved verification batches (TS-E8-04). The dispatcher never sends mail itself: it
asks the MCP tool server (`message.send`, the supervisor's scope), which checks the lead's
approval, the opt-outs, the rate limits and the idempotency key for every message.

- Right after a lead approves a batch, and every few minutes after that (the agents service's
  background loop), every approved or queued message is offered to `message.send`.
- Over the hourly or daily cap (`rate_limited`), or with no mailbox configured, the round stops;
  the rest stay queued for the next round. A message whose candidate opted out is skipped.
- When none is left to send, the batch is `sent`. Counts only in the logs.
"""

from __future__ import annotations

import logging
from typing import Any

from app.mcp.client import ToolCallFailed, ToolsUnavailable

log = logging.getLogger("talentscout.verification")
STOP = {"rate_limited", "mail_not_configured"}
PENDING = ("approved", "queued")


def dispatch_batch(store: Any, tools: Any, batch_id: str) -> dict[str, int]:
    batch = store.batch(batch_id)
    counts = {"sent": 0, "queued": 0, "optedOut": 0, "failed": 0}
    if not batch or batch.get("status") != "approved":
        return counts
    session = tools.for_agent("supervisor", f"verify:{batch_id}")
    stopped = False
    for m in store.messages(batch_id):
        if m.get("status") not in PENDING:
            continue
        if stopped:
            counts["queued"] += 1
            continue
        try:
            session.call("message.send", {"approvalId": batch["approvalId"], "messageId": m["_id"],
                                          "idempotencyKey": f"{m['_id']}:send"})  # fmt: skip
            counts["sent"] += 1
        except ToolCallFailed as exc:
            if exc.code in STOP:
                stopped = True
                counts["queued"] += 1
            elif exc.code == "opted_out":
                counts["optedOut"] += 1
            else:
                counts["failed"] += 1
        except ToolsUnavailable:
            stopped = True
            counts["queued"] += 1
    if not any(m.get("status") in PENDING for m in store.messages(batch_id)):
        store.update_batch(batch_id, {"status": "sent"})
    log.info("verification batch %s: %s", batch_id, counts)
    return counts


def dispatch_pending(store: Any, tools: Any, mailer: Any = None) -> int:
    """One round over every approved batch that still has messages to send, and any opt-out
    confirmation that could not go out at the time (TS-E8-09)."""
    if mailer is not None:
        from app.verification.optout import retry_confirmations

        retry_confirmations(store, mailer)
    rounds = 0
    for batch in store.recent_batches(50):
        if batch.get("status") == "approved":
            dispatch_batch(store, tools, batch["_id"])
            rounds += 1
    return rounds
