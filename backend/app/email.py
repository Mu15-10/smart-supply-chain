"""Email delivery boundary for verification, recovery, and invitations."""

from __future__ import annotations

import logging
import smtplib
import ssl
from abc import ABC, abstractmethod
from dataclasses import dataclass
from email.message import EmailMessage as StdlibEmailMessage

from .core.config import Settings

logger = logging.getLogger("madar.email")


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str


class EmailSender(ABC):
    """Provider-neutral email contract; route code never talks to SMTP directly."""

    @abstractmethod
    def send(self, message: OutgoingEmail) -> None:
        raise NotImplementedError


class LoggingEmailSender(EmailSender):
    """Non-production sender used for local development and deterministic tests."""

    def send(self, message: OutgoingEmail) -> None:
        logger.info("email queued", extra={"email_subject": message.subject})


class SmtpEmailSender(EmailSender):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def send(self, message: OutgoingEmail) -> None:
        email = StdlibEmailMessage()
        email["From"] = self._settings.email_from
        email["To"] = message.to
        email["Subject"] = message.subject
        email.set_content(message.text)
        context = ssl.create_default_context()
        if self._settings.smtp_ca_file:
            context.load_verify_locations(cafile=self._settings.smtp_ca_file)
        if not self._settings.smtp_tls_verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        if self._settings.smtp_implicit_tls:
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(
                self._settings.smtp_host, self._settings.smtp_port, timeout=10, context=context
            )
        else:
            smtp = smtplib.SMTP(self._settings.smtp_host, self._settings.smtp_port, timeout=10)
        with smtp:
            if self._settings.smtp_starttls and not self._settings.smtp_implicit_tls:
                smtp.starttls(context=context)
            if self._settings.smtp_username:
                smtp.login(self._settings.smtp_username, self._settings.smtp_password)
            smtp.send_message(email)


class CapturingEmailSender(EmailSender):
    """Test-only sender; it records messages without exposing tokens in HTTP responses."""

    def __init__(self) -> None:
        self.messages: list[OutgoingEmail] = []

    def send(self, message: OutgoingEmail) -> None:
        self.messages.append(message)


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.email_sender_backend == "smtp":
        return SmtpEmailSender(settings)
    return LoggingEmailSender()
