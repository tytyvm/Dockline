"""Inbound email via IMAP polling (for Gmail and any IMAP mailbox).

Gmail has no inbound webhook, so instead of a provider pushing mail to us, we
pull: log into the inbox, look at recent UNSEEN messages, run each real customer
email through the shared AI brain, reply via SMTP, and only then mark it seen.

What the inbox shows afterwards:
  - read            : answered by the AI
  - unread + starred: needs a person (the AI failed, is paused, or hit its limit)
  - unread          : not touched (old, bulk or automated mail), or the reply
                      could not be sent yet and will be retried

Which mail was answered is recorded in the mailbox itself, so it survives
redeploys even on an ephemeral free-tier disk.

Fully guarded: if IMAP isn't configured or a poll fails, it logs and reports the
error. Nothing here can crash the app or the other channels.

Two ways it runs:
  - a background loop started in main.py (every EMAIL_POLL_INTERVAL seconds), and
  - a manual POST /email/poll endpoint for on-demand checks / external cron.
"""

import email
import html
import imaplib
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr

from app import ai, config, database, email_channel, sms, workflow

logger = logging.getLogger(__name__)

MAX_BODY_CHARS = 8000

_AUTOMATED_SENDERS = ("no-reply", "noreply", "no_reply", "do-not-reply", "donotreply",
                      "do_not_reply", "mailer-daemon", "postmaster@")

# The background loop and the manual endpoint must not answer the same mail twice.
_lock = threading.Lock()
# In-memory notes for this process, all keyed by the message's IMAP UID.
_ignored: set[bytes] = set()       # not a customer email: don't fetch it again
_answered: dict[bytes, str] = {}   # reply sent -> flag to set in the mailbox
_drafts: dict[bytes, tuple[str, bool]] = {}  # written but not sent: (reply, needs a person)
_sending_ok = False
_last_error: str | None = None
_has_polled = False


def is_configured() -> bool:
    """Inbound polling needs the SMTP (Gmail) login + an IMAP host + email on."""
    return bool(
        config.EMAIL_POLL_ENABLED
        and config.IMAP_HOST
        and config.SMTP_USER
        and config.SMTP_PASS
        and email_channel.is_configured()
    )


def status() -> str:
    """One line for the public health page, based on the last real check."""
    if not is_configured():
        return "off"
    if _last_error:
        return f"error: {_last_error}"
    return "on" if _has_polled else "starting (first check not finished)"


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        value = str(make_header(decode_header(value)))
    except Exception:
        pass
    return " ".join(value.split())


def _part_text(part: Message) -> str:
    payload = part.get_payload(decode=True) or b""
    try:
        return payload.decode(part.get_content_charset() or "utf-8", "replace")
    except LookupError:  # unknown charset name
        return payload.decode("utf-8", "replace")


def _html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li)>", "\n", markup)
    return html.unescape(re.sub(r"<[^>]+>", " ", markup))


def _strip_quoted(text: str) -> str:
    """Drop the quoted earlier emails."""
    kept = text.replace("\r\n", "\n")
    kept = re.split(r"(?m)^-{2,}\s*Original Message\s*-{2,}", kept)[0]
    kept = re.sub(r"(?m)^On [^\n]{5,200}(\n[^\n]{0,200})?wrote:[ \t]*$", "", kept)
    kept = "\n".join(l for l in kept.split("\n") if not l.startswith(">"))
    return kept.strip() or text.strip()


def _extract_body(msg: Message, keep_quoted: bool) -> str:
    """Prefer text/plain; fall back to stripped text/html."""
    for wanted in ("text/plain", "text/html"):
        for part in msg.walk():
            if (part.get_content_type() != wanted
                    or part.get_content_disposition() == "attachment"):
                continue
            text = _part_text(part)
            if wanted == "text/html":
                text = _html_to_text(text)
            text = text.strip() if keep_quoted else _strip_quoted(text)
            if text:
                return text[:MAX_BODY_CHARS]
    return ""


def _looks_automated(from_addr: str, msg: Message) -> bool:
    """Newsletters, notifications, bounces and auto-responders. Replying to
    these is pointless at best and an endless loop at worst."""
    if msg.get("Auto-Submitted", "no").strip().lower() not in ("no", ""):
        return True
    if msg.get("Precedence", "").strip().lower() in ("bulk", "list", "junk", "auto_reply"):
        return True
    if any(msg.get(h) for h in ("List-Id", "List-Unsubscribe", "X-Auto-Response-Suppress",
                                "X-Autoreply", "X-Autorespond")):
        return True
    if msg.get("Return-Path", "").strip() == "<>":
        return True
    return any(k in from_addr for k in _AUTOMATED_SENDERS)


def _record_customer_message(sender: str, text: str) -> None:
    """Log the email once, even if a restart makes us process it again."""
    last = database.get_messages(sender, limit=1, channel="email")
    if last and last[0]["role"] == "customer" and last[0]["body"] == text:
        return
    database.add_message(sender, "customer", text, channel="email")


def draft_reply(channel: str, sender_id: str) -> None:
    """Write a reply for the owner to approve on the dashboard, instead of sending it."""
    draft = ai.generate_reply(sender_id, channel=channel, flag=False)
    database.set_draft(sender_id, draft, channel=channel)
    database.set_needs_owner(sender_id, "Draft ready" if draft else "Assistant couldn't answer",
                             channel=channel)
    who = "a website visitor" if channel == "chat" else sender_id
    sms.alert_owner(f"Reply to {who} is waiting for you",
                    (f"Suggested reply:\n\n{draft}" if draft else "The assistant couldn't write a draft.")
                    + f"\n\nReview it: {config.PUBLIC_BASE_URL}/dashboard", "draft")


def _process_one(uid: bytes, sender: str, msg: Message, body: str) -> str:
    """Answer one customer email. Returns 'replied', 'needs_person', 'ignored'
    or 'failed' (not sent; try again next poll)."""
    subject = _decode(msg.get("Subject"))

    if uid not in _drafts:
        convo = database.get_or_create_conversation(sender, channel="email")
        if convo["opted_out"]:
            return "ignored"
        _record_customer_message(sender, f"(subject: {subject})\n{body}" if subject else body)
        database.set_email_thread(sender, msg.get("Message-ID"), subject)

        if workflow.is_paused(convo):
            database.set_needs_owner(sender, "New message for you", channel="email")
            sms.alert_owner(f"{sender} emailed you again",
                            f"📧 {sender} (assistant paused): \"{body[:500]}\"", "waiting")
            return "needs_person"

        action, set_reply = workflow.decide("email", f"{subject}\n{body}")
        if action == "leave":
            database.set_needs_owner(sender, "Left for you", channel="email")
            sms.alert_owner(f"{sender} emailed", f"📧 {sender}: \"{body[:500]}\"\n\n"
                            "Your workflow leaves this one for you.", "waiting")
            return "needs_person"
        if action == "draft":
            draft_reply("email", sender)
            return "needs_person"

        day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        sent = database.count_messages_since(sender, "assistant", day_ago, channel="email")
        if sent >= config.EMAIL_MAX_REPLIES_PER_DAY:
            database.set_needs_owner(sender, "Daily reply limit reached", channel="email")
            sms.notify_owner(f"⚠️ {sender} reached today's AI email limit — please check that thread.")
            return "needs_person"

        reply = set_reply or ai.generate_reply(sender, channel="email")
        _drafts[uid] = (reply or workflow.holding_message(), not reply)

    # Kept until it is sent, so a retry doesn't pay for a second AI reply.
    reply, ai_failed = _drafts[uid]
    if subject and not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    if not email_channel.send_email(sender, reply, subject=subject or None,
                                    in_reply_to=msg.get("Message-ID"),
                                    references=msg.get("References")):
        return "failed"

    # From here on the customer has the reply, so nothing may cause a resend.
    _answered[uid] = "\\Flagged" if ai_failed else "\\Seen"
    del _drafts[uid]
    database.add_message(sender, "assistant", reply, channel="email")
    if ai_failed:
        database.set_needs_owner(sender, "Assistant couldn't answer", channel="email")
        sms.notify_owner(f"⚠️ AI couldn't answer an email from {sender} — please follow up.")
        return "needs_person"
    sms.notify_owner(f"📧 New email lead from {sender}. I replied — watch this thread.")
    return "replied"


def _set_flag(imap: imaplib.IMAP4, uid: bytes, flag: str) -> None:
    typ, _ = imap.uid("STORE", uid, "+FLAGS", f"({flag})")
    if typ != "OK":
        raise RuntimeError(f"could not set {flag} on message {uid!r}")


def _fetch(imap: imaplib.IMAP4, uid: bytes, what: str) -> tuple[bytes, bytes] | None:
    """Fetch without marking the mail as read. Returns (server info, content)."""
    typ, data = imap.uid("FETCH", uid, f"(INTERNALDATE BODY.PEEK[{what}])")
    if typ == "OK":
        # INTERNALDATE can come before or after the content, so keep both sides.
        info = b" ".join(i[0] if isinstance(i, tuple) else i for i in data if i)
        for item in data:
            if isinstance(item, tuple):
                return info, item[1]
    return None


def _handle_uid(imap: imaplib.IMAP4, uid: bytes, oldest: float) -> str:
    if uid in _answered:
        # Already replied, but the mailbox wasn't updated last time.
        _set_flag(imap, uid, _answered[uid])
        return "ignored"

    head = _fetch(imap, uid, "HEADER")
    if head is None:
        return "failed"
    received = imaplib.Internaldate2tuple(head[0])
    headers = email.message_from_bytes(head[1])
    sender = parseaddr(headers.get("From", ""))[1].lower()
    if (received is None or time.mktime(received) < oldest
            or "@" not in sender or sender == config.SMTP_USER.lower()
            or _looks_automated(sender, headers)):
        return "ignored"

    full = _fetch(imap, uid, "")
    if full is None:
        return "failed"
    msg = email.message_from_bytes(full[1])
    # The quoted history is only useful when we don't have the thread ourselves
    # (a first contact, or the database was reset by a redeploy).
    known = bool(database.get_messages(sender, limit=1, channel="email"))
    body = _extract_body(msg, keep_quoted=not known)
    if not body:
        return "ignored"

    outcome = _process_one(uid, sender, msg, body)
    if outcome in ("replied", "needs_person"):
        flag = _answered.setdefault(uid, "\\Flagged")
        _set_flag(imap, uid, flag)
    return outcome


def _poll() -> dict:
    global _sending_ok
    # Check sending first: with no way to reply there is no point in paying for
    # AI answers, and the health page should say so before a customer writes.
    if not _sending_ok:
        problem = email_channel.check_connection()
        if problem:
            return {"error": problem}
        _sending_ok = True

    counts = {"replied": 0, "needs_person": 0, "ignored": 0, "failed": 0}
    try:
        imap = imaplib.IMAP4_SSL(config.IMAP_HOST, config.IMAP_PORT, timeout=30)
    except Exception as e:
        logger.error("IMAP connect failed: %r", e)
        return {"error": "cannot reach the mail server to read the inbox"}

    try:
        try:
            imap.login(config.SMTP_USER, config.SMTP_PASS)
        except imaplib.IMAP4.error as e:
            logger.error("IMAP login failed: %s", e)
            return {"error": "the inbox login was refused; check SMTP_USER and SMTP_PASS"}
        imap.select("INBOX")

        oldest = time.time() - config.EMAIL_MAX_AGE_HOURS * 3600
        # SINCE only knows whole days in the server's time zone, so ask for one
        # extra day here and check the exact time per message.
        since = time.strftime("%d-%b-%Y", time.gmtime(oldest - 86400))
        typ, data = imap.uid("SEARCH", None, "UNSEEN", "UNFLAGGED", "SINCE", since)
        if typ != "OK":
            return {"error": "the inbox search failed"}

        for uid in (data[0] or b"").split():
            if uid in _ignored:
                continue
            try:
                outcome = _handle_uid(imap, uid, oldest)
            except Exception:
                logger.exception("Failed processing one email; it will be retried")
                outcome = "failed"
            if outcome == "ignored" and uid not in _answered:
                _ignored.add(uid)
            if outcome == "failed":
                _sending_ok = False  # re-check the connection before retrying
            counts[outcome] += 1
        if counts["failed"]:
            counts["error"] = f"{counts['failed']} email(s) could not be answered yet; retrying"
        return counts
    except Exception:
        logger.exception("IMAP poll failed")
        return {**counts, "error": "the inbox check stopped early; see the logs"}
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def poll_once() -> dict:
    """Answer new customer emails. Returns a summary dict.
    Never raises — returns an 'error' key instead."""
    global _last_error, _has_polled
    if not is_configured():
        return {"configured": False, "processed": 0}
    with _lock:
        result = _poll()
        _last_error = result.get("error")
        _has_polled = True
    return {"configured": True,
            "processed": result.get("replied", 0) + result.get("needs_person", 0), **result}
