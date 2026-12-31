"""Email channel — outbound sender, via SMTP or a Google script.

Works with any SMTP provider (SendGrid, Mailgun, Postmark, Gmail) by setting
the SMTP_* env vars. Where the host blocks SMTP (Render's free plan), set
GMAIL_SCRIPT_URL and GMAIL_SCRIPT_SECRET to send over HTTPS through the script in
google-script/ instead. Like the SMS client, it is fully guarded: if email isn't
configured or a send fails, it logs and returns False — nothing crashes, and
the other channels are unaffected.

Inbound email arrives through email_poller.py (Gmail), or through the /email
route in main.py if an inbound-parse provider is used instead.
"""

import hashlib
import json
import logging
import smtplib
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

from app import config

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    return bool((_uses_script() or config.SMTP_HOST) and config.EMAIL_FROM)


def _uses_script() -> bool:
    return bool(config.GMAIL_SCRIPT_URL and config.GMAIL_SCRIPT_SECRET)


def _call_script(payload: dict) -> dict:
    """POST to the Google script and return its JSON answer. Raises on failure."""
    request = urllib.request.Request(
        config.GMAIL_SCRIPT_URL,
        data=json.dumps({"secret": config.GMAIL_SCRIPT_SECRET, **payload}).encode(),
        headers={"Content-Type": "application/json"},
    )
    # Google answers with a redirect to the result, which urllib follows.
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _check_script() -> str | None:
    try:
        result = _call_script({"check": True})
    except ValueError:  # a web page instead of JSON
        return ("the Google script did not answer; check that GMAIL_SCRIPT_URL ends in /exec "
                "and that the script is deployed with access for Anyone")
    except Exception as e:
        logger.error("Google script check failed: %r", e)
        return "cannot reach the Google script; check GMAIL_SCRIPT_URL"
    if result.get("ok"):
        return None
    logger.error("Google script refused the check: %s", result.get("error"))
    if result.get("error") == "bad secret":
        return "the Google script refused the secret; check GMAIL_SCRIPT_SECRET"
    return "the Google script reported an error; see the logs"


def _send_via_script(to: str, subject: str, body: str, in_reply_to: str | None) -> bool:
    payload = {"to": to, "subject": subject, "body": body,
               "name": parseaddr(config.EMAIL_FROM)[0]}
    if in_reply_to:
        payload["inReplyTo"] = _one_line(in_reply_to)
        # Same reply to the same email = same id, so a retry is never sent twice.
        payload["id"] = hashlib.sha256(f"{to}\n{in_reply_to}\n{body}".encode()).hexdigest()
    try:
        result = _call_script(payload)
    except Exception as e:
        logger.error("Google script failed to send to %s: %r", to, e)
        return False
    if not result.get("ok"):
        logger.error("Google script could not send to %s: %s", to, result.get("error"))
    return bool(result.get("ok"))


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
    if _uses_script():
        return _check_script()
    try:
        with _connect():
            return None
    except smtplib.SMTPAuthenticationError as e:
        logger.error("SMTP login refused: %s", e)
        return "the mail server refused the login; check SMTP_USER and SMTP_PASS"
    except Exception as e:
        logger.error("SMTP connection failed: %r", e)
        return (f"cannot reach the mail server on port {config.SMTP_PORT}; "
                "Render's free plan blocks this, see EMAIL_SETUP.md")


def _one_line(value: str) -> str:
    """Header values must be a single line (long subjects arrive folded)."""
    return " ".join(value.split())


def send_email(to: str, body: str, subject: str | None = None,
               in_reply_to: str | None = None, references: str | None = None) -> bool:
    """Send a plain-text email. Returns False (without raising) if email is
    not configured or the send fails."""
    if not is_configured():
        logger.warning("Email not sent to %s (email not configured)", to)
        return False

    subject = _one_line(subject or f"Re: your message to {config.BUSINESS_NAME}")
    if _uses_script():
        return _send_via_script(to, subject, body, in_reply_to)

    try:
        msg = EmailMessage()
        msg["From"] = config.EMAIL_FROM
        msg["To"] = to
        msg["Subject"] = subject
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
