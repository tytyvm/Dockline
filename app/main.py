"""Missed-Call AI — multi-channel responder (Phase 2)

The AI brain (ai.generate_reply) and the store (database) are channel-agnostic.
Each channel is a thin adapter:

  inbound   webhook/endpoint  ->  normalize to (channel, sender_id, body)
                              ->  handle_inbound()  ->  ai.generate_reply()
  outbound  send_reply(channel, recipient, text)  ->  the right sender

Channels: sms (Twilio, live), chat (website widget, live), email + fb (stubs).

OWNER COMMANDS (texted from OWNER_PHONE_NUMBER to the Twilio number):
  PAUSE +15551234567            -> AI stops replying to that customer
  RESUME +15551234567           -> AI resumes
  REPLY +15551234567 <message>  -> send <message> to that customer as the business
  HELP                          -> list commands
"""

import asyncio
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse
from twilio.twiml.messaging_response import MessagingResponse

from app import ai, config, database, sms, email_channel, email_poller, workflow

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Missed-Call AI — Multi-Channel")

# The web chat widget runs on mmfreediving.com and calls /chat cross-origin.
# For production, replace ["*"] with ["https://mmfreediving.com"].
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS,
    allow_methods=["POST", "GET", "OPTIONS"],
    allow_headers=["*"],
)

database.init_db()

_validator = RequestValidator(config.TWILIO_AUTH_TOKEN)

_security = HTTPBasic(auto_error=True)


def _require_login(creds: HTTPBasicCredentials = Depends(_security)) -> str:
    """Gate the dashboard and email endpoints behind a single owner login (constant-time compare).
    If DASHBOARD_PASS is blank, the dashboard is locked entirely."""
    if not config.DASHBOARD_PASS:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Dashboard disabled (set DASHBOARD_PASS).")
    user_ok = secrets.compare_digest(creds.username, config.DASHBOARD_USER)
    pass_ok = secrets.compare_digest(creds.password, config.DASHBOARD_PASS)
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return creds.username

STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
START_WORDS = {"start", "unstop", "yes"}


@app.on_event("startup")
async def startup() -> None:
    for p in config.validate():
        logger.warning("CONFIG PROBLEM: %s", p)
    # Start the inbound-email poller loop if configured. It runs while the
    # service is awake; a keep-alive ping keeps it alive on a free tier.
    if email_poller.is_configured():
        asyncio.create_task(_email_poll_loop())
        logger.info("Email poller started (every %ss).", config.EMAIL_POLL_INTERVAL)


async def _email_poll_loop() -> None:
    while True:
        try:
            # imaplib is blocking, so run it off the event loop.
            result = await asyncio.to_thread(email_poller.poll_once)
            if result.get("processed") or result.get("failed") or result.get("error"):
                logger.info("Email poll: %s", result)
        except Exception:
            logger.exception("Email poll loop iteration failed")
        await asyncio.sleep(config.EMAIL_POLL_INTERVAL)


async def _verify_twilio(request: Request, form: dict) -> bool:
    signature = request.headers.get("X-Twilio-Signature", "")
    url = f"{config.PUBLIC_BASE_URL}{request.url.path}"
    if request.url.query:
        url += f"?{request.url.query}"
    return _validator.validate(url, form, signature)


# ===========================================================================
# CORE: one inbound funnel, one outbound dispatcher (channel-agnostic)
# ===========================================================================

def handle_inbound(channel: str, sender_id: str, body: str,
                   display_name: str | None = None,
                   background: BackgroundTasks | None = None) -> str | None:
    """Normalize an inbound message from any channel into the shared pipeline.

    Synchronous channels (chat) get the reply text returned directly.
    Asynchronous channels (sms/email/fb) return None and send via background task.
    """
    body = (body or "").strip()
    if not body:
        return None

    # STOP/START keywords are an SMS/carrier concept; don't hijack the word
    # "stop" mid-sentence on chat or email.
    if channel == "sms":
        lowered = body.lower()
        if lowered in STOP_WORDS:
            database.set_opted_out(sender_id, True, channel=channel)
            return None
        if lowered in START_WORDS:
            database.set_opted_out(sender_id, False, channel=channel)

    convo = database.get_or_create_conversation(sender_id, channel=channel, display_name=display_name)
    if convo["opted_out"]:
        return None

    database.add_message(sender_id, "customer", body, channel=channel)

    if workflow.is_paused(convo):
        database.set_needs_owner(sender_id, "New message for you", channel=channel)
        alert = (f"New {channel} message from {sender_id}",
                 f"💬 {channel}:{sender_id} (AI paused): \"{body[:280]}\"", "waiting")
        _run(background, sms.alert_owner, *alert)
        return None

    action, set_reply = workflow.decide(channel, body)
    if action == "leave":
        database.set_needs_owner(sender_id, "Left for you", channel=channel)
        _run(background, sms.alert_owner, f"New {channel} message for you",
             f"💬 {sender_id}: \"{body[:280]}\"\n\nYour workflow leaves this one for you.", "waiting")
        return None
    if action == "draft":
        _run(background, email_poller.draft_reply, channel, sender_id)
        return None
    if action == "reply" and channel != "chat":
        _run(background, send_reply, channel, sender_id, set_reply)
        return None
    if action == "reply":
        database.add_message(sender_id, "assistant", set_reply, channel=channel)
        return set_reply

    if channel == "chat":
        # Synchronous: the browser is waiting on this HTTP response.
        reply = ai.generate_reply(sender_id, channel=channel)
        if reply:
            database.add_message(sender_id, "assistant", reply, channel=channel)
        return reply

    # Asynchronous channels: do the work off the request thread.
    if background is not None:
        background.add_task(send_ai_reply, channel, sender_id)
    return None


def _run(background: BackgroundTasks | None, task, *args) -> None:
    """Do slow work after the response is sent, where the caller allows it."""
    if background is not None:
        background.add_task(task, *args)
    else:
        task(*args)


def send_ai_reply(channel: str, sender_id: str) -> None:
    """Background worker for async channels: generate and dispatch a reply."""
    reply = ai.generate_reply(sender_id, channel=channel)
    if reply:
        send_reply(channel, sender_id, reply)
    else:
        database.set_needs_owner(sender_id, "Assistant couldn't answer", channel=channel)
        send_reply(channel, sender_id, workflow.holding_message())
        sms.alert_owner(f"Please reply to {sender_id}",
                        f"⚠️ AI failed to reply to {channel}:{sender_id} — please follow up manually.")


def send_owner_reply(convo: dict, text: str) -> bool:
    """Send what the owner typed on the dashboard, and record it as theirs."""
    channel, recipient = convo["channel"], convo["sender_id"]
    if channel == "sms":
        return sms.send_sms(recipient, text, record_as="owner")
    if channel == "email":
        subject = convo["email_subject"]
        if subject and not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        if not email_channel.send_email(recipient, text, subject=subject or None,
                                        in_reply_to=convo["email_message_id"]):
            return False
    # On chat, the visitor's widget picks it up from /chat/updates.
    database.add_message(recipient, "owner", text, channel=channel)
    return True


def why_no_reply(convo: dict) -> str | None:
    """Why the owner can't answer this conversation from the dashboard, or None if they can."""
    channel = convo["channel"]
    if convo["opted_out"]:
        return "This person opted out of messages."
    if channel == "email":
        return None if email_channel.is_configured() else "Email isn't set up yet."
    if channel == "sms":
        if not config.TEXTING_LIVE:
            return "Texting isn't switched on yet, so please call them back."
        if not database.may_text(convo["sender_id"]):
            return "They haven't agreed to texts, so please call them back."
        return None
    if channel == "chat":
        return None if convo["chat_seen_at"] else (
            "This visitor's chat window can't receive replies from you. "
            "It needs the latest chat widget on your website.")
    return "Replies aren't available for this channel yet."


def send_reply(channel: str, recipient: str, text: str, record: bool = True) -> bool:
    """Outbound dispatcher: route a reply to the correct channel sender."""
    if channel == "sms":
        return sms.send_sms(recipient, text)  # send_sms already logs as 'assistant'
    if channel == "chat":
        if record:
            database.add_message(recipient, "assistant", text, channel="chat")
        return True
    if channel == "email":
        ok = email_channel.send_email(recipient, text)
        if ok and record:
            database.add_message(recipient, "assistant", text, channel="email")
        return ok
    if channel == "fb":
        # TODO: wire app/messenger.py -> send_messenger(recipient, text)
        if record:
            database.add_message(recipient, "assistant", text, channel="fb")
        logger.warning("Messenger channel not wired yet; reply not delivered to %s", recipient)
        return False
    logger.error("send_reply: unknown channel %s", channel)
    return False


# ===========================================================================
# CHANNEL: Website chat widget  (synchronous request/response, no gatekeepers)
# ===========================================================================

@app.post("/chat")
async def inbound_chat(request: Request, background: BackgroundTasks) -> dict:
    fallback = workflow.holding_message()
    try:
        data = await request.json()
        session_id = (data.get("session_id") or "").strip()
        body = (data.get("message") or "").strip()
        if not session_id or not body:
            return {"reply": ""}
        # Off the event loop, because the AI takes seconds and other requests must not wait.
        reply = await asyncio.to_thread(handle_inbound, "chat", session_id, body, None, background)
        if reply is None and data.get("live") and database.owner_chat_messages(session_id, 0):
            return {"reply": ""}  # the owner is answering this chat themselves
        return {"reply": reply or fallback}
    except Exception:
        # A failure in one channel must never 500 the widget — degrade gracefully.
        logger.exception("Chat handler error")
        return {"reply": fallback}


@app.get("/chat/updates")
def chat_updates(session_id: str, after: int = 0) -> dict:
    """The chat widget asks here for messages the owner typed on the dashboard."""
    return {"messages": database.owner_chat_messages(session_id, after)}


# ===========================================================================
# Website contact form (mmfreediving.com/sms.html). Agreeing to texts is optional.
# ===========================================================================

@app.post("/contact")
async def contact(request: Request, background: BackgroundTasks) -> dict:
    try:
        data = await request.json()
        name, email, phone, question = (
            str(data.get(k) or "").strip()[:limit]
            for k, limit in (("name", 100), ("email", 200), ("phone", 30), ("question", 2000)))
        agreed = data.get("agree_texts") is True
    except Exception:
        raise HTTPException(400, "Invalid form")
    if data.get("website"):  # hidden field that only bots fill in
        return {"ok": True}

    digits = re.sub(r"\D", "", phone)
    number = f"+1{digits[-10:]}" if re.fullmatch(r"1?\d{10}", digits) else ""
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(422, "Please enter a valid email address.")
    if agreed and not number:
        raise HTTPException(422, "Please enter a US mobile number, or untick the text box.")
    if database.count_forms_today() >= config.CONTACT_DAILY_LIMIT:
        raise HTTPException(429, "Too many messages today")

    database.get_or_create_conversation(email, channel="email", display_name=name or None)
    if phone:
        database.add_message(email, "system", f"[Phone: {number or phone}]", channel="email")
    database.add_message(email, "customer", f"{database.FORM_NOTE} {name}] {question}", channel="email")
    database.set_needs_owner(email, "Website form", channel="email")
    background.add_task(handle_contact, name, email, number or phone, question, agreed)
    return {"ok": True}


def handle_contact(name: str, email: str, phone: str, question: str, agreed: bool) -> None:
    if agreed:
        is_new = not database.may_text(phone)
        database.record_text_consent(phone, "on the website form")
        if is_new and config.TEXTING_LIVE and database.may_text(phone):
            sms.send_sms(
                phone,
                f"{config.BUSINESS_NAME}: You're signed up for texts about courses, scheduling and "
                "bookings. Msg frequency varies. Msg & data rates may apply. "
                "Reply HELP for help, STOP to opt out.",
            )
    sms.alert_owner(
        f"Website message from {name or email}",
        f"✉️ {name or 'Someone'} filled in the website form.\n\nEmail: {email}\n"
        f"Phone: {phone or 'not given'}\nAgreed to texts: {'yes' if agreed else 'no'}\n\n"
        f"{question or '(no question)'}",
        "form",
    )


# ===========================================================================
# CHANNEL: Email  (inbound-parse webhook -> AI -> reply by email)
# ===========================================================================

@app.post("/email")
async def inbound_email(request: Request, background: BackgroundTasks,
                        _: str = Depends(_require_login)) -> dict:
    """Accepts the webhook an inbound-email provider (SendGrid Inbound Parse,
    Mailgun, Postmark) POSTs when a customer emails your address. Parses the
    sender + body defensively across provider formats, then runs the shared
    pipeline and replies by email in the background.

    Login-protected, because it emails whatever address it is given. Give a
    provider the URL as https://user:pass@host/email (the dashboard login)."""
    try:
        ctype = request.headers.get("content-type", "")
        if "application/json" in ctype:
            data = dict(await request.json())
        else:
            data = dict((await request.form()).items())

        raw_from = str(data.get("from") or data.get("sender") or data.get("From") or "")
        body = str(
            data.get("text") or data.get("body-plain") or data.get("TextBody")
            or data.get("stripped-text") or data.get("plain") or ""
        ).strip()

        m = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", raw_from)
        sender_email = m.group(0).lower() if m else ""
        if not sender_email or not body:
            logger.warning("Inbound email missing sender or body; ignoring.")
            return {"status": "ignored"}

        handle_inbound("email", sender_email, body, background=background)
        return {"status": "ok"}
    except Exception:
        logger.exception("Email handler error")
        return {"status": "error"}


# ===========================================================================
# CHANNEL: Voice  (rings the owner first; Dockline takes the calls they miss)
# ===========================================================================

@app.post("/voice")
async def voice(request: Request, background: BackgroundTasks) -> Response:
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)

    caller = form.get("From", "")
    # ForwardedFrom means the call already rang the owner's phone, and ringing it
    # again could send the call round in circles.
    if (workflow.load().ring_first and config.OWNER_PHONE_NUMBER
            and caller != config.OWNER_PHONE_NUMBER and form.get("ForwardedFrom", "") in ("", form.get("To", ""))):
        vr = VoiceResponse()
        dial = vr.dial(
            answer_on_bridge=True,  # the caller hears ringing until the owner accepts
            timeout=config.RING_TIMEOUT_SECONDS,
            action=f"{config.PUBLIC_BASE_URL}/voice/dialed",
            # Show the customer's number, or ours if theirs is hidden.
            caller_id=caller if _is_us_number(caller) else config.TWILIO_PHONE_NUMBER,
        )
        dial.number(config.OWNER_PHONE_NUMBER, url=f"{config.PUBLIC_BASE_URL}/voice/screen")
        return Response(content=str(vr), media_type="application/xml")
    return _answer_missed_call(caller, background)


@app.post("/voice/screen")
async def voice_screen(request: Request) -> Response:
    """Played to the owner only, before they are connected. Their mobile voicemail can't
    press a key, so it never takes the customer's call."""
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    vr = VoiceResponse()
    gather = vr.gather(num_digits=1, timeout=4, action=f"{config.PUBLIC_BASE_URL}/voice/accept")
    for _ in range(2):
        gather.say(f"Call for {config.BUSINESS_NAME}. Press any key to answer.", voice="Polly.Matthew")
        gather.pause(length=1)
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")


@app.post("/voice/accept")
async def voice_accept(request: Request) -> Response:
    """The owner pressed a key. An empty answer lets Twilio connect the two."""
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    return Response(content=str(VoiceResponse()), media_type="application/xml")


@app.post("/voice/dialed")
async def voice_dialed(request: Request, background: BackgroundTasks) -> Response:
    """Ringing the owner is over: either they talked, or Dockline takes the call."""
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    # DialCallStatus also says "completed" when only the owner's voicemail picked up.
    if form.get("DialBridged", "").lower() == "true":
        vr = VoiceResponse()
        vr.hangup()
        return Response(content=str(vr), media_type="application/xml")
    return _answer_missed_call(form.get("From", ""), background)


def _answer_missed_call(caller: str, background: BackgroundTasks) -> Response:
    logger.info("Missed call from %s", caller)
    if caller != config.OWNER_PHONE_NUMBER:
        background.add_task(handle_missed_call, caller)

    vr = VoiceResponse()
    vr.say(workflow.greeting(), voice="Polly.Matthew")
    if config.TEXTING_LIVE:
        # Texts are optional: only callers who press 1 get one. The campaign
        # registration (CAMPAIGN.md) quotes this, so change the two together.
        gather = vr.gather(num_digits=1, timeout=3, action=f"{config.PUBLIC_BASE_URL}/voice/keys")
        gather.say(TEXT_OFFER, voice="Polly.Matthew")
    _take_message(vr)
    return Response(content=str(vr), media_type="application/xml")


TEXT_OFFER = (
    "If you'd like our automated assistant to text you at this number about your call, press 1. "
    "Message frequency varies. Message and data rates may apply. "
    "Reply stop at any time to opt out, or help for help. "
    "Texts are optional. To leave a message instead, stay on the line."
)


def _take_message(vr: VoiceResponse) -> None:
    vr.say("This call may be recorded. Please leave your name, number and a message after the "
           "tone, and we'll get back to you.", voice="Polly.Matthew")
    vr.record(
        # Without an action Twilio requests this page again after the recording, which
        # replays the greeting and counts as a second missed call.
        action=f"{config.PUBLIC_BASE_URL}/voice/done",
        max_length=config.MAX_VOICEMAIL_SECONDS,
        play_beep=True,
        transcribe=True,
        transcribe_callback=f"{config.PUBLIC_BASE_URL}/voice/transcription",
    )
    vr.hangup()


@app.post("/voice/keys")
async def voice_keys(request: Request, background: BackgroundTasks) -> Response:
    """The caller pressed a key after the greeting: 1 means they want a text."""
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    vr = VoiceResponse()
    caller = form.get("From", "")
    if form.get("Digits") == "1" and config.TEXTING_LIVE and _is_us_number(caller):
        background.add_task(text_caller_back, caller)
        vr.say("Thanks, we'll text you now. You can hang up, or leave a message too.",
               voice="Polly.Matthew")
    _take_message(vr)
    return Response(content=str(vr), media_type="application/xml")


@app.post("/voice/done")
async def voice_done(request: Request) -> Response:
    """Twilio asks what to do next once the voicemail is recorded: end the call."""
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    vr = VoiceResponse()
    vr.say("Thanks, we got your message. Goodbye.", voice="Polly.Matthew")
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")


def _is_us_number(number: str) -> bool:
    """False for withheld caller ID ("anonymous"), which can't be texted."""
    return bool(re.fullmatch(r"\+1\d{10}", number))


def handle_missed_call(caller: str) -> None:
    subject = f"Missed call from {caller or 'a hidden number'}"
    if _is_us_number(caller):
        database.add_message(caller, "system", "[Missed call received]")
        database.set_needs_owner(caller, "Missed call")
    sms.alert_owner(subject, f"📞 {subject}. You'll get another email if they ask for a text "
                             "or leave a voicemail. Otherwise, please call them back.", "missed_call")


def text_caller_back(caller: str) -> None:
    """The caller asked for a text by pressing 1."""
    since = (datetime.now(timezone.utc)
             - timedelta(minutes=config.MISSED_CALL_QUIET_MINUTES)).isoformat()
    texted_recently = database.count_messages_since(caller, "assistant", since) > 0
    database.record_text_consent(caller, "by pressing 1 on a call")
    if texted_recently:
        return
    if not database.may_text(caller):
        outcome = "They opted out of texts earlier, so please call them back."
    elif sms.send_sms(
        caller,
        f"Hi, this is the automated assistant for {config.BUSINESS_NAME}. Sorry we missed "
        "your call! Are you looking to book, or do you have a question I can help with? "
        "Msg frequency varies. Msg & data rates may apply. Reply HELP for help, STOP to opt out.",
    ):
        outcome = "I'm texting them now."
    else:
        outcome = "My text to them failed, so please call them back."
    sms.alert_owner(f"{caller} asked for a text", f"📱 {caller} pressed 1 to get a text. {outcome}")


@app.post("/voice/transcription")
async def transcription(request: Request, background: BackgroundTasks) -> Response:
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    text = (form.get("TranscriptionText") or "").strip()
    if form.get("TranscriptionStatus") != "completed":
        text = ""
    background.add_task(handle_voicemail, form.get("From", ""), text, form.get("RecordingUrl", ""))
    return Response(status_code=204)


def handle_voicemail(caller: str, text: str, recording_url: str) -> None:
    said = f'"{text}"' if text else "I couldn't turn it into text, so please listen to it."
    sms.alert_owner(
        f"Voicemail from {caller or 'a hidden number'}",
        f"🎙 Voicemail from {caller or 'a hidden number'}: {said}\n\nRecording: {recording_url}",
        "voicemail",
    )
    if not _is_us_number(caller):
        return
    database.set_needs_owner(caller, "Voicemail")
    if recording_url:
        database.add_message(caller, "system", f"[Voicemail recording: {recording_url}]")
    if not text:
        return
    logger.info("Voicemail transcript from %s: %s", caller, text[:120])
    database.set_voicemail(caller, text)
    database.add_message(caller, "system", f"[Voicemail transcript: {text}]")
    convo = database.get_or_create_conversation(caller)
    if config.TEXTING_LIVE and database.may_text(caller) and not workflow.is_paused(convo):
        action, set_reply = workflow.decide("sms", text)
        if action == "answer":
            send_ai_reply("sms", caller)
        elif action == "draft":
            email_poller.draft_reply("sms", caller)
        elif action == "reply":
            send_reply("sms", caller, set_reply)


# ===========================================================================
# CHANNEL: Inbound SMS  (customer messages + owner commands share one webhook)
# ===========================================================================

@app.post("/sms")
async def inbound_sms(request: Request, background: BackgroundTasks) -> Response:
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)

    sender = form.get("From", "")
    body = (form.get("Body") or "").strip()
    logger.info("SMS from %s: %s", sender, body[:120])

    if sender == config.OWNER_PHONE_NUMBER:
        handle_owner_command(body)
        return Response(content=str(MessagingResponse()), media_type="application/xml")

    handle_inbound("sms", sender, body, background=background)
    return Response(content=str(MessagingResponse()), media_type="application/xml")


@app.post("/sms/status")
async def sms_status(request: Request, background: BackgroundTasks) -> Response:
    """Twilio reports what became of a text we sent to a customer."""
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)
    if form.get("MessageStatus") in ("failed", "undelivered"):
        to, code = form.get("To", ""), form.get("ErrorCode", "unknown")
        if to != config.OWNER_PHONE_NUMBER:
            database.set_needs_owner(to, "Text not delivered")
        logger.error("Text to %s was not delivered (Twilio error %s)", to, code)
        background.add_task(
            sms.alert_owner, f"Text to {to} was not delivered",
            f"⚠️ My text to {to} was not delivered, so please contact them yourself. "
            f"Reason: https://www.twilio.com/docs/api/errors/{code}",
        )
    return Response(status_code=204)


# ===========================================================================
# Owner commands (SMS only)
# ===========================================================================

def handle_owner_command(body: str) -> None:
    parts = body.strip().split(maxsplit=2)
    if not parts:
        return
    cmd = parts[0].upper()

    if cmd == "HELP" or len(parts) < 2:
        sms.notify_owner(
            "Commands:\n"
            "PAUSE +1555... — stop AI for that customer\n"
            "RESUME +1555... — restart AI\n"
            "REPLY +1555... your message — text the customer as the business"
        )
        return

    target = parts[1]
    if not target.startswith("+"):
        sms.notify_owner(f"Phone numbers must start with + (you sent: {target})")
        return

    if cmd == "PAUSE":
        database.set_paused(target, True)
        sms.notify_owner(f"✅ AI paused for {target}. Use REPLY {target} <msg> to respond yourself.")
    elif cmd == "RESUME":
        database.set_paused(target, False)
        sms.notify_owner(f"✅ AI resumed for {target}.")
    elif cmd == "REPLY":
        if len(parts) < 3:
            sms.notify_owner("Usage: REPLY +1555xxxxxxx your message here")
            return
        message = parts[2]
        if sms.send_sms(target, message, record_as="owner"):
            database.set_paused(target, True)
            sms.notify_owner(f"✅ Sent to {target}. AI is paused on this thread — text RESUME {target} to hand back.")
    else:
        sms.notify_owner(f"Unknown command: {cmd}. Text HELP for options.")


# ===========================================================================
# Owner dashboard (HTTP Basic auth) — read and answer conversations across all channels
# ===========================================================================

@app.get("/dashboard")
def dashboard_page(_: str = Depends(_require_login)) -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "dashboard.html",
                        headers={"X-Frame-Options": "DENY", "Cache-Control": "no-cache"})


@app.get("/api/threads")
def api_threads(today: str = "", week: str = "", _: str = Depends(_require_login)) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "stats": database.dashboard_stats(today or now.strftime("%Y-%m-%d"),
                                          week or (now - timedelta(days=7)).isoformat()),
        "threads": database.list_threads(),
    }


@app.get("/api/threads/{conversation_id}")
def api_thread(conversation_id: int, _: str = Depends(_require_login)) -> dict:
    convo = _conversation(conversation_id)
    return {"thread": convo, "messages": database.thread_messages(conversation_id),
            "no_reply_reason": why_no_reply(convo)}


def _conversation(conversation_id: int) -> dict:
    convo = database.get_conversation(conversation_id)
    if not convo:
        raise HTTPException(404, "Conversation not found")
    return convo


def _require_dashboard(request: Request, _: str = Depends(_require_login)) -> None:
    """Browsers attach the login to requests from any website, so changes also need a
    header that another site can't add."""
    if request.headers.get("x-dockline") != "dashboard":
        raise HTTPException(403, "Open the dashboard to do this")


class OwnerReply(BaseModel):
    text: str = Field(max_length=5000)


class Assistant(BaseModel):
    paused: bool


@app.post("/api/threads/{conversation_id}/reply", dependencies=[Depends(_require_dashboard)])
def api_reply(conversation_id: int, reply: OwnerReply) -> dict:
    convo, text = _conversation(conversation_id), reply.text.strip()
    if not text:
        raise HTTPException(422, "Write a message first.")
    if reason := why_no_reply(convo):
        raise HTTPException(409, reason)
    # Approving a draft leaves the assistant working. Otherwise the owner takes over: pause
    # first, so the assistant doesn't answer over them while this sends.
    if not convo["draft"]:
        database.set_paused(convo["sender_id"], True, channel=convo["channel"])
    if not send_owner_reply(convo, text):
        database.set_paused(convo["sender_id"], bool(convo["ai_paused"]), channel=convo["channel"])
        raise HTTPException(502, "That didn't send. Your message is still here, so please try again.")
    return {"ok": True}


@app.post("/api/threads/{conversation_id}/assistant", dependencies=[Depends(_require_dashboard)])
def api_assistant(conversation_id: int, assistant: Assistant) -> dict:
    convo = _conversation(conversation_id)
    database.set_paused(convo["sender_id"], assistant.paused, channel=convo["channel"])
    return {"ok": True}


@app.post("/api/threads/{conversation_id}/done", dependencies=[Depends(_require_dashboard)])
def api_done(conversation_id: int) -> dict:
    convo = _conversation(conversation_id)
    database.set_needs_owner(convo["sender_id"], None, channel=convo["channel"])
    database.set_draft(convo["sender_id"], None, channel=convo["channel"])
    return {"ok": True}


@app.post("/api/threads/{conversation_id}/discard-draft", dependencies=[Depends(_require_dashboard)])
def api_discard_draft(conversation_id: int) -> dict:
    convo = _conversation(conversation_id)
    database.set_draft(convo["sender_id"], None, channel=convo["channel"])
    return {"ok": True}


# --- The assistant's document and workflow ---

class Document(BaseModel):
    body: str = Field(min_length=1, max_length=60000)


class TestQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    channel: Literal["chat", "email", "sms"] = "chat"
    document: str = Field(min_length=1, max_length=60000)


def _storage_lasts() -> bool:
    """False on a Render service with no disk, where every restart erases the database."""
    folder = Path(config.DATABASE_PATH).resolve().parent
    return not os.getenv("RENDER") or any(
        p.is_mount() for p in (folder, *folder.parents) if p != Path("/"))


@app.get("/api/assistant")
def api_get_assistant(_: str = Depends(_require_login)) -> dict:
    return {
        "document": ai.current_document(),
        "original": ai.original_document(),
        "versions": database.list_documents(),
        "workflow": workflow.load().model_dump(),
        "business": config.BUSINESS_NAME,
        "default_alert_email": config.OWNER_ALERT_EMAIL,
        "text_offer": TEXT_OFFER,
        "storage_lasts": _storage_lasts(),
    }


@app.put("/api/document", dependencies=[Depends(_require_dashboard)])
def api_save_document(document: Document) -> dict:
    if not document.body.strip():
        raise HTTPException(422, "The document can't be empty.")
    if document.body != ai.current_document():
        database.save_document(document.body)
    return {"versions": database.list_documents()}


@app.put("/api/workflow", dependencies=[Depends(_require_dashboard)])
def api_save_workflow(settings: workflow.Workflow) -> dict:
    workflow.save(settings)
    return {"workflow": workflow.load().model_dump()}


@app.post("/api/test", dependencies=[Depends(_require_dashboard)])
def api_test(test: TestQuestion) -> dict:
    result = ai.try_out(test.question, test.channel, test.document)
    if result is None:
        raise HTTPException(502, "The assistant couldn't answer just now. Please try again.")
    return {"reply": result[0], "handed_off": result[1]}


@app.get("/api/instructions")
def api_instructions(channel: Literal["chat", "email", "sms"] = "chat",
                     _: str = Depends(_require_login)) -> dict:
    return {"text": ai.instructions(channel)}


@app.post("/email/poll")
async def manual_email_poll(_: str = Depends(_require_login)) -> dict:
    """Trigger one inbound-email poll on demand (for testing or an external cron).
    Login-protected; a cron can call it with: curl -u user:pass -X POST .../email/poll"""
    return await asyncio.to_thread(email_poller.poll_once)


# ===========================================================================
# Health check
# ===========================================================================

# HEAD too: uptime monitors use it, and a 405 makes them report the app as down.
@app.api_route("/", methods=["GET", "HEAD"])
def health() -> dict:
    """Always returns 200 so the app is never 'down' as a whole. Each channel
    reports its own status — one being unconfigured never affects the others."""
    return {
        "status": "ok",
        "business": config.BUSINESS_NAME,
        "channels": {
            "chat": "on",  # always available; depends only on the AI brain
            "sms_voice": "on" if sms.is_configured() else "off (Twilio not configured)",
            "texting": "on" if config.TEXTING_LIVE else "off (set TEXTING_LIVE=true once the campaign is approved)",
            "email": "on" if email_channel.is_configured() else "off (email not configured)",
            "email_inbound_poll": email_poller.status(),
            "ai_brain": "on" if ai.is_configured() else "off (ANTHROPIC_API_KEY not set)",
        },
    }
