"""Sending email. There is no real email service yet (Friday), so the dev "mailer" writes
the message to the notes_api.mail log instead (an accepted risk: threat model section 7).
"""

import logging
from typing import Protocol

mail_log = logging.getLogger("notes_api.mail")


class Mailer(Protocol):
    def send_password_reset(self, email: str, token: str) -> None: ...


class LogMailer:
    """DEV ONLY: anyone who can read this log can reset the user's password."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/")

    def send_password_reset(self, email: str, token: str) -> None:
        # The token goes after "#": browsers never send that part of a URL to the server,
        # so it can't end up in access logs or in a Referer header. The page reads it with JS.
        link = f"{self._base_url}/reset-password#token={token}"
        mail_log.info("to=%s subject='Reset your password' link=%s", email, link)
