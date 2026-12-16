"""The mailers: what SmtpMailer puts in a message, and how the environment chooses one."""

import logging
import smtplib
from email.message import EmailMessage
from types import TracebackType
from typing import Any, ClassVar, Self

import pytest
from notes_api.mailer import (
    LogMailer,
    SmtpMailer,
    mailer_from_env,
    reset_link,
)


class FakeSmtp:
    """Stands in for smtplib.SMTP: remembers the connection details and the messages."""

    instances: ClassVar[list["FakeSmtp"]] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.messages: list[EmailMessage] = []
        FakeSmtp.instances.append(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        return None

    def send_message(self, message: EmailMessage) -> dict[str, Any]:
        self.messages.append(message)
        return {}


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSmtp]:
    FakeSmtp.instances = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    return FakeSmtp


def make_mailer() -> SmtpMailer:
    return SmtpMailer(
        "mail.test",
        1025,
        sender="Notes <noreply@notes.test>",
        base_url="https://notes.test/",
    )


def test_the_reset_email_has_the_link_and_a_fixed_subject(smtp: type[FakeSmtp]) -> None:
    make_mailer().send_password_reset("rishab@example.com", "TOKEN123")
    [connection] = smtp.instances
    assert (connection.host, connection.port, connection.timeout) == (
        "mail.test",
        1025,
        10.0,
    )
    [message] = connection.messages
    assert message["To"] == "rishab@example.com"
    assert message["From"] == "Notes <noreply@notes.test>"
    assert message["Subject"] == "Reset your password"
    assert "https://notes.test/reset-password#token=TOKEN123" in message.get_content()


def test_a_reset_link_has_the_token_after_a_hash_and_no_double_slash() -> None:
    assert (
        reset_link("https://notes.test/", "T")
        == "https://notes.test/reset-password#token=T"
    )


def test_the_share_email_puts_the_title_in_the_body_never_the_subject(
    smtp: type[FakeSmtp],
) -> None:
    nasty = "Plan\r\nBcc: attacker@example.com"
    make_mailer().send_share_notice(
        "priya@example.com", owner="rishab", title=nasty, role="editor"
    )
    [message] = smtp.instances[0].messages
    assert message["Subject"] == "A note was shared with you"
    assert message["Bcc"] is None  # the newline in the title did not become a header
    body = message.get_content()
    assert "rishab shared a note with you as editor" in body
    assert "Title: Plan" in body


def test_one_connection_per_message(smtp: type[FakeSmtp]) -> None:
    mailer = make_mailer()
    mailer.send_password_reset("a@example.com", "t1")
    mailer.send_password_reset("b@example.com", "t2")
    assert len(smtp.instances) == 2


def test_a_server_problem_is_raised_so_the_job_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise ConnectionRefusedError("nobody is listening")

    monkeypatch.setattr(smtplib, "SMTP", refuse)
    with pytest.raises(ConnectionRefusedError):
        make_mailer().send_password_reset("a@example.com", "t")


# ---------- the log-only mailer ----------


def test_the_log_mailer_logs_the_link_but_not_the_note_title(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mailer = LogMailer("http://testserver")
    with caplog.at_level(logging.INFO, logger="notes_api.mail"):
        mailer.send_password_reset("a@example.com", "TOK")
        mailer.send_share_notice(
            "b@example.com", owner="rishab", title="Secret plan", role="viewer"
        )
    assert "http://testserver/reset-password#token=TOK" in caplog.text
    assert "owner=rishab" in caplog.text
    assert "Secret plan" not in caplog.text


# ---------- choosing a mailer from the environment ----------


def test_no_mail_host_means_the_log_mailer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAIL_HOST", raising=False)
    assert isinstance(mailer_from_env(), LogMailer)


def test_a_mail_host_means_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAIL_HOST", "mailpit")
    monkeypatch.setenv("MAIL_PORT", "1025")
    assert isinstance(mailer_from_env(), SmtpMailer)


def test_a_bad_mail_port_stops_the_start_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAIL_HOST", "mailpit")
    monkeypatch.setenv("MAIL_PORT", "smtp")
    with pytest.raises(RuntimeError, match="MAIL_PORT"):
        mailer_from_env()
