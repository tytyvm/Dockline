"""Outbound SMS helpers."""

import logging

from twilio.rest import Client

from app import config, database

logger = logging.getLogger(__name__)

_twilio = Client(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)


def send_sms(to: str, body: str, record_as: str | None = "assistant") -> bool:
    """Send an SMS from the business number. Optionally log it to the conversation."""
    try:
        _twilio.messages.create(
            from_=config.TWILIO_PHONE_NUMBER,
            to=to,
            body=body,
        )
        if record_as:
            database.add_message(to, record_as, body)
        return True
    except Exception:
        logger.exception("Failed to send SMS to %s", to)
        return False


def notify_owner(body: str) -> None:
    """Send a notification text to the business owner (not logged to any customer thread)."""
    try:
        _twilio.messages.create(
            from_=config.TWILIO_PHONE_NUMBER,
            to=config.OWNER_PHONE_NUMBER,
            body=body,
        )
    except Exception:
        logger.exception("Failed to notify owner")
