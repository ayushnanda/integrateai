"""Email delivery of reports over SMTP (standard library only).

Email is best-effort: a delivery failure is logged and never loses the report, which is already on disk."""
from __future__ import annotations

import logging
import smtplib
import ssl
from collections.abc import Callable, Sequence
from email.message import EmailMessage
from pathlib import Path

from .settings import SmtpSettings

log = logging.getLogger(__name__)


class EmailNotifier:
    def __init__(self, settings: SmtpSettings, smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP):
        self.settings = settings
        self._smtp_factory = smtp_factory

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def send(self, recipients: Sequence[str], subject: str, body: str, attachments: Sequence[Path] = ()) -> bool:
        """Send an email; returns False (and logs why) instead of raising."""
        if not self.enabled or not recipients:
            log.debug("email skipped (not configured or no recipients): %s", subject)
            return False
        s = self.settings
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = s.sender, ", ".join(recipients), subject
        message.set_content(body)
        for path in attachments:
            message.add_attachment(path.read_bytes(), maintype="text", subtype="markdown", filename=path.name)
        try:
            with self._smtp_factory(s.host, s.port, timeout=30) as smtp:
                if s.starttls:
                    smtp.starttls(context=ssl.create_default_context())
                if s.username and s.password:
                    smtp.login(s.username, s.password)
                smtp.send_message(message)
        except (smtplib.SMTPException, OSError) as exc:
            log.warning("could not send email %r to %s: %s", subject, ", ".join(recipients), exc)
            return False
        log.info("emailed %r to %s", subject, ", ".join(recipients))
        return True
