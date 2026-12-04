"""Sending verification email (TS-E8-04) over SMTP from the mailbox HR Guru provides.

Settings come only from the environment (the password is added with ops/dev/env_add.sh, never in
chat or code): AGENTS_SMTP_HOST, AGENTS_SMTP_PORT (587 = STARTTLS, 465 = TLS), AGENTS_SMTP_USER,
AGENTS_SMTP_PASSWORD, AGENTS_MAIL_FROM. Without them nothing can be sent (`MailNotConfigured`).
Every message carries a Message-ID made from its verification message id, so a reply can be
matched to it (TS-E8-05). Nothing here logs addresses or text.
"""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage


class MailNotConfigured(RuntimeError):
    pass


class MailError(RuntimeError):
    """The mail server refused or could not be reached; the message stays approved for a retry."""


def message_id_header(message_id: str, domain: str = "talentscout.local") -> str:
    return f"<{message_id}@{domain}>"


class SmtpMailer:
    def __init__(self, env: dict[str, str] | None = None) -> None:
        env = env if env is not None else dict(os.environ)
        self.env = env
        self.host = env.get("AGENTS_SMTP_HOST", "")
        self.port = int(env.get("AGENTS_SMTP_PORT", "587") or 587)
        self.user = env.get("AGENTS_SMTP_USER", "")
        self.password = env.get("AGENTS_SMTP_PASSWORD", "")
        self.sender = env.get("AGENTS_MAIL_FROM", "")

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self.password and self.sender)

    def send(self, to: str, subject: str, body: str, message_id: str) -> str:
        if not self.configured:
            raise MailNotConfigured(
                "set AGENTS_SMTP_HOST, AGENTS_SMTP_USER, AGENTS_SMTP_PASSWORD, AGENTS_MAIL_FROM"
            )
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        header = message_id_header(message_id, self.sender.split("@")[-1] or "talentscout.local")
        msg["Message-ID"] = header
        # TS-E8-09 (RFC 2369 / 8058): mail clients show an Unsubscribe button. The mailto asks for a
        # STOP reply to this mailbox; the https link (when configured) unsubscribes in one click.
        if not message_id.endswith("-optout"):
            from app.verification.optout import unsubscribe_url

            base_id = message_id.split("-", 1)[0]  # a follow-up (vm_…-f1) unsubscribes its message
            options = [f"<mailto:{self.sender}?subject=STOP%20{base_id}>"]
            url = unsubscribe_url(base_id, self.env)
            if url:
                options.append(f"<{url}>")
                msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
            msg["List-Unsubscribe"] = ", ".join(options)
        msg.set_content(body)
        self.last_message = msg  # for tests; holds no secret
        context = ssl.create_default_context()
        try:
            if self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, context=context, timeout=30) as smtp:
                    smtp.login(self.user, self.password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=30) as smtp:
                    smtp.starttls(context=context)  # never in clear text
                    smtp.login(self.user, self.password)
                    smtp.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(type(exc).__name__) from None
        return header
