"""Email channel — outbound sender via SMTP.

Works with any SMTP provider (SendGrid, Mailgun, Postmark, Gmail) by setting
the SMTP_* env vars. Like the SMS client, it is fully guarded: if email isn't
configured or a send fails, it logs and returns False — nothing crashes, and
the other channels are unaffected.

Inbound email is handled by the /email route in main.py (it accepts the webhook
an inbound-parse provider POSTs when a customer emails you).
"""

import logging
import smtplib
from email.message import EmailMessage

from app import config

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    return bool(config.SMTP_HOST and config.EMAIL_FROM)


def send_email(to: str, body: str, subject: str | None = None) -> bool:
    """Send a plain-text email. Returns False (without raising) if email is
    not configured or the send fails."""
    if not is_configured():
        logger.warning("Email not sent to %s (SMTP not configured)", to)
        return False

    msg = EmailMessage()
    msg["From"] = config.EMAIL_FROM
    msg["To"] = to
    msg["Subject"] = subject or f"Re: your message to {config.BUSINESS_NAME}"
    msg.set_content(body)

    try:
        if config.SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
        else:
            server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
            server.starttls()
        with server:
            if config.SMTP_USER and config.SMTP_PASS:
                server.login(config.SMTP_USER, config.SMTP_PASS)
            server.send_message(msg)
        return True
    except Exception:
        logger.exception("Failed to send email to %s", to)
        return False
