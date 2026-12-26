"""Inbound email via IMAP polling (for Gmail and any IMAP mailbox).

Gmail has no inbound webhook, so instead of a provider pushing mail to us, we
pull: log into the inbox, read UNSEEN messages, run each through the shared AI
brain, reply via SMTP, and mark it seen. Dedup state (seen/unseen) lives in the
mailbox itself, so it survives redeploys even on an ephemeral free-tier disk.

Fully guarded: if IMAP isn't configured or a poll fails, it logs and returns 0.
Nothing here can crash the app or the other channels.

Two ways it runs:
  - a background loop started in main.py (every EMAIL_POLL_INTERVAL seconds), and
  - a manual POST /email/poll endpoint for on-demand checks / external cron.
"""

import email
import imaplib
import logging
from email.header import decode_header, make_header
from email.utils import parseaddr

from app import ai, config, database, email_channel, sms

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    """Inbound polling needs the SMTP (Gmail) login + an IMAP host + email on."""
    return bool(
        config.EMAIL_POLL_ENABLED
        and config.IMAP_HOST
        and config.SMTP_USER
        and config.SMTP_PASS
        and email_channel.is_configured()
    )


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _extract_body(msg: email.message.Message) -> str:
    """Prefer text/plain; fall back to stripped text/html."""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(
                part.get("Content-Disposition", "")
            ):
                payload = part.get_payload(decode=True)
                if payload:
                    return payload.decode(part.get_content_charset() or "utf-8", "replace").strip()
        # fallback: first text/html
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True)
                if payload:
                    import re
                    html = payload.decode(part.get_content_charset() or "utf-8", "replace")
                    return re.sub(r"<[^>]+>", " ", html).strip()
        return ""
    payload = msg.get_payload(decode=True)
    if payload:
        return payload.decode(msg.get_content_charset() or "utf-8", "replace").strip()
    return ""


def _looks_automated(from_addr: str, msg: email.message.Message) -> bool:
    """Skip no-reply addresses and auto-responders to avoid reply loops."""
    if msg.get("Auto-Submitted", "no").lower() not in ("no", ""):
        return True
    if msg.get("X-Auto-Response-Suppress"):
        return True
    low = from_addr.lower()
    return any(k in low for k in ("no-reply", "noreply", "do-not-reply", "donotreply", "mailer-daemon"))


def _process_one(sender: str, subject: str, body: str) -> None:
    """Run one inbound email through the same pipeline the other channels use."""
    convo = database.get_or_create_conversation(sender, channel="email")
    if convo["opted_out"]:
        return
    database.add_message(sender, "customer", f"(subject: {subject})\n{body}" if subject else body, channel="email")

    if convo["ai_paused"]:
        sms.notify_owner(f"📧 Email from {sender} (AI paused): \"{body[:200]}\"")
        return

    reply = ai.generate_reply(sender, channel="email")
    if not reply:
        reply = (f"Thanks for emailing {config.BUSINESS_NAME}! We got your message "
                 "and will follow up with you shortly.")
        sms.notify_owner(f"⚠️ AI couldn't answer an email from {sender} — please follow up.")
    subj = f"Re: {subject}" if subject else None
    if email_channel.send_email(sender, reply, subject=subj):
        database.add_message(sender, "assistant", reply, channel="email")
        sms.notify_owner(f"📧 New email lead from {sender}. I replied — watch this thread.")


def poll_once() -> dict:
    """Read and process all UNSEEN inbox messages. Returns a summary dict.
    Never raises — returns an 'error' key instead."""
    if not is_configured():
        return {"configured": False, "processed": 0}

    processed, skipped = 0, 0
    try:
        imap = imaplib.IMAP4_SSL(config.IMAP_HOST, config.IMAP_PORT, timeout=30)
    except Exception as e:
        logger.exception("IMAP connect failed")
        return {"configured": True, "processed": 0, "error": f"connect: {e}"}

    try:
        imap.login(config.SMTP_USER, config.SMTP_PASS)
        imap.select("INBOX")
        typ, data = imap.search(None, "UNSEEN")
        if typ != "OK":
            return {"configured": True, "processed": 0, "error": "search failed"}
        ids = data[0].split()
        for num in ids:
            try:
                # PEEK so a mid-process failure leaves it unseen for a retry next poll
                typ, msg_data = imap.fetch(num, "(BODY.PEEK[])")
                if typ != "OK" or not msg_data or not msg_data[0]:
                    continue
                msg = email.message_from_bytes(msg_data[0][1])
                from_name, from_addr = parseaddr(msg.get("From", ""))
                from_addr = (from_addr or "").lower()
                subject = _decode(msg.get("Subject"))
                body = _extract_body(msg)

                # guards: valid sender, not us, not an auto-responder, has content
                self_addr = config.SMTP_USER.lower()
                if (not from_addr or from_addr == self_addr
                        or _looks_automated(from_addr, msg) or not body):
                    skipped += 1
                else:
                    _process_one(from_addr, subject, body)
                    processed += 1
                # mark seen only after we've handled (or deliberately skipped) it
                imap.store(num, "+FLAGS", "\\Seen")
            except Exception:
                logger.exception("Failed processing one email; leaving it unseen")
        return {"configured": True, "processed": processed, "skipped": skipped}
    except Exception as e:
        logger.exception("IMAP poll failed")
        return {"configured": True, "processed": processed, "error": str(e)}
    finally:
        try:
            imap.logout()
        except Exception:
            pass
