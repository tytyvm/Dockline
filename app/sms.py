"""Outbound SMS helpers.

The Twilio client is created lazily and guarded: missing or invalid Twilio
credentials can never crash the app at import time. If SMS isn't configured,
send_sms / notify_owner just log and return False — chat and email keep working.
"""

import logging

from app import config, database, email_channel, workflow

logger = logging.getLogger(__name__)

_twilio = None
_twilio_tried = False


def _get_client():
    global _twilio, _twilio_tried
    if _twilio is not None:
        return _twilio
    if _twilio_tried:
        return None
    _twilio_tried = True
    if not (config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN):
        logger.warning("Twilio not configured; SMS/voice sending is disabled.")
        return None
    try:
        from twilio.rest import Client
        _twilio = Client(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
    except Exception:
        logger.exception("Could not initialize Twilio client; SMS disabled.")
        return None
    return _twilio


def is_configured() -> bool:
    return bool(config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN and config.TWILIO_PHONE_NUMBER)


def send_sms(to: str, body: str, record_as: str | None = "assistant") -> bool:
    """Send an SMS from the business number. Optionally log it to the conversation."""
    client = _get_client()
    if client is None:
        logger.warning("SMS not sent to %s (Twilio unavailable)", to)
        return False
    try:
        extra = {}
        if config.PUBLIC_BASE_URL.startswith("https://"):
            # Twilio accepts a text before the carrier does; /sms/status hears if it was blocked.
            extra["status_callback"] = f"{config.PUBLIC_BASE_URL}/sms/status"
        client.messages.create(from_=config.TWILIO_PHONE_NUMBER, to=to, body=body, **extra)
        if record_as:
            database.add_message(to, record_as, body)
        return True
    except Exception:
        logger.exception("Failed to send SMS to %s", to)
        return False


def notify_owner(body: str) -> None:
    """Send a notification text to the business owner (not logged to any thread)."""
    client = _get_client()
    if client is None or not config.OWNER_PHONE_NUMBER:
        logger.info("Owner notification skipped (Twilio/owner number unavailable): %s", body[:80])
        return
    try:
        client.messages.create(from_=config.TWILIO_PHONE_NUMBER, to=config.OWNER_PHONE_NUMBER, body=body)
    except Exception:
        logger.exception("Failed to notify owner")


def alert_owner(subject: str, body: str, event: str | None = None) -> None:
    """Tell the owner about a call, voicemail or text: by email, and by text too
    once texting is live. Sending email can be slow, so call this from a background task.
    event names the alert on the Workflow page, where the owner can turn it off."""
    settings = workflow.load()
    if event and not getattr(settings.alerts, event):
        return
    to = settings.alert_email or config.OWNER_ALERT_EMAIL
    if config.TEXTING_LIVE:
        notify_owner(body)
    if not (to and email_channel.send_email(to, body, subject=subject)):
        logger.error("Owner alert email was not sent: %s", subject)
