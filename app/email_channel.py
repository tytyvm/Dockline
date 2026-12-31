"""Email channel — outbound sender via SMTP.

Works with any SMTP provider (SendGrid, Mailgun, Postmark, Gmail) by setting
the SMTP_* env vars. Like the SMS client, it is fully guarded: if email isn't
configured or a send fails, it logs and returns False — nothing crashes, and
the other channels are unaffected.

Inbound email arrives through email_poller.py (Gmail), or through the /email
route in main.py if an inbound-parse provider is used instead.
"""

import logging
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from app import config

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    return bool(config.SMTP_HOST and config.EMAIL_FROM)


def _connect() -> smtplib.SMTP:
    """Open a logged-in SMTP connection. Raises on failure."""
    if config.SMTP_PORT == 465:
        server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
    else:
        server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
    try:
        if config.SMTP_PORT != 465:
            server.starttls()
        if config.SMTP_USER and config.SMTP_PASS:
            server.login(config.SMTP_USER, config.SMTP_PASS)
    except Exception:
        server.close()
        raise
    return server


def check_connection() -> str | None:
    """Try to connect and log in without sending. Returns None if sending should
    work, otherwise a plain explanation that is safe to show publicly."""
    try:
        with _connect():
            return None
    except smtplib.SMTPAuthenticationError as e:
        logger.error("SMTP login refused: %s", e)
        return "the mail server refused the login; check SMTP_USER and SMTP_PASS"
    except Exception as e:
        logger.error("SMTP connection failed: %r", e)
        return (f"cannot reach the mail server on port {config.SMTP_PORT}; "
                "Render's free plan blocks email sending, a paid plan allows it")


def _one_line(value: str) -> str:
    """Header values must be a single line (long subjects arrive folded)."""
    return " ".join(value.split())


def send_email(to: str, body: str, subject: str | None = None,
               in_reply_to: str | None = None, references: str | None = None) -> bool:
    """Send a plain-text email. Returns False (without raising) if email is
    not configured or the send fails."""
    if not is_configured():
        logger.warning("Email not sent to %s (SMTP not configured)", to)
        return False

    try:
        msg = EmailMessage()
        msg["From"] = config.EMAIL_FROM
        msg["To"] = to
        msg["Subject"] = _one_line(subject or f"Re: your message to {config.BUSINESS_NAME}")
        msg["Date"] = formatdate()
        msg["Message-ID"] = make_msgid()
        # Tells other auto-responders not to answer this automated reply.
        msg["Auto-Submitted"] = "auto-replied"
        if in_reply_to:
            # Keeps the reply in the customer's original email thread.
            msg["In-Reply-To"] = _one_line(in_reply_to)
            msg["References"] = _one_line(f"{references or ''} {in_reply_to}")
        msg.set_content(body)
        with _connect() as server:
            server.send_message(msg)
        return True
    except Exception:
        logger.exception("Failed to send email to %s", to)
        return False
