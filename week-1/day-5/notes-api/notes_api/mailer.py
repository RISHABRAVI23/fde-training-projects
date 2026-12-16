"""Sending email. Only the worker sends mail (job_handlers.py); the API just queues a job.

- SmtpMailer: real SMTP. In development the server is Mailpit, which catches every message and
  shows it in a web page instead of delivering it.
- LogMailer: when no mail server is configured, write the message to the notes_api.mail log
  (an accepted risk: threat model section 7).

MAIL_HOST (and optionally MAIL_PORT, MAIL_FROM) choose SMTP; see mailer_from_env().
"""

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Protocol

mail_log = logging.getLogger("notes_api.mail")

DEFAULT_BASE_URL = "http://127.0.0.1:8000"  # the same default as deps.get_app_base_url
DEFAULT_SENDER = "Notes <noreply@localhost>"
RESET_SUBJECT = "Reset your password"
SHARE_SUBJECT = "A note was shared with you"


class Mailer(Protocol):
    def send_password_reset(self, email: str, token: str) -> None: ...

    def send_share_notice(
        self, email: str, *, owner: str, title: str, role: str
    ) -> None: ...


def reset_link(base_url: str, token: str) -> str:
    # The token goes after "#": browsers never send that part of a URL to the server,
    # so it can't end up in access logs or in a Referer header. The page reads it with JS.
    return f"{base_url.rstrip('/')}/reset-password#token={token}"


def reset_body(base_url: str, token: str) -> str:
    return (
        "Someone asked to reset the password of your Notes account.\n\n"
        f"Open this link to choose a new one:\n{reset_link(base_url, token)}\n\n"
        "If it wasn't you, ignore this email: nothing changes unless the link is used.\n"
    )


def share_body(owner: str, title: str, role: str) -> str:
    return (
        f"{owner} shared a note with you as {role}.\n\n"
        f"Title: {title}\n\n"
        "Sign in to Notes to open it.\n"
    )


class LogMailer:
    """DEV ONLY: anyone who can read this log can reset the user's password."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url

    def send_password_reset(self, email: str, token: str) -> None:
        mail_log.info(
            "to=%s subject=%r link=%s",
            email,
            RESET_SUBJECT,
            reset_link(self._base_url, token),
        )

    def send_share_notice(
        self, email: str, *, owner: str, title: str, role: str
    ) -> None:
        # the note's title is left out of the log: logs hold ids, never note content
        mail_log.info(
            "to=%s subject=%r owner=%s role=%s", email, SHARE_SUBJECT, owner, role
        )


class SmtpMailer:
    """Sends through an SMTP server. One connection per message: simple, and our volume is low.

    The timeout matters: a worker thread cannot be cancelled, so a mail server that never
    answers would hold a job until its lease runs out (see worker.py).
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        sender: str,
        base_url: str,
        timeout: float = 10.0,
    ) -> None:
        self._host = host
        self._port = port
        self._sender = sender
        self._base_url = base_url
        self._timeout = timeout

    def send_password_reset(self, email: str, token: str) -> None:
        self._send(email, RESET_SUBJECT, reset_body(self._base_url, token))

    def send_share_notice(
        self, email: str, *, owner: str, title: str, role: str
    ) -> None:
        # The subject is fixed text: user-written text only ever goes in the body.
        self._send(email, SHARE_SUBJECT, share_body(owner, title, role))

    def _send(self, to: str, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = self._sender
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as smtp:
            smtp.send_message(message)


def mailer_from_env() -> Mailer:
    """SmtpMailer if MAIL_HOST is set, otherwise the log-only mailer."""
    base_url = os.environ.get("APP_BASE_URL", DEFAULT_BASE_URL)
    host = os.environ.get("MAIL_HOST")
    if not host:
        return LogMailer(base_url)
    raw_port = os.environ.get("MAIL_PORT", "25")
    try:
        port = int(raw_port)
    except ValueError:
        raise RuntimeError(f"MAIL_PORT must be a number, got {raw_port!r}") from None
    return SmtpMailer(
        host,
        port,
        sender=os.environ.get("MAIL_FROM", DEFAULT_SENDER),
        base_url=base_url,
    )
