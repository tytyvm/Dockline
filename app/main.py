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
import secrets
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse
from twilio.twiml.messaging_response import MessagingResponse

from app import ai, config, database, demo, sms, email_channel, email_poller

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

# The Dockline sales site (static files in site/) and the API behind its demo.
app.include_router(demo.router)
app.mount("/site", StaticFiles(directory=Path(__file__).parent.parent / "site", html=True), name="site")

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

    if convo["ai_paused"]:
        sms.notify_owner(f"💬 {channel}:{sender_id} (AI paused): \"{body[:280]}\"")
        return None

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


def send_ai_reply(channel: str, sender_id: str) -> None:
    """Background worker for async channels: generate and dispatch a reply."""
    reply = ai.generate_reply(sender_id, channel=channel)
    if reply:
        send_reply(channel, sender_id, reply)
    else:
        send_reply(
            channel, sender_id,
            f"Thanks for reaching out to {config.BUSINESS_NAME}! The owner will get back to you shortly.",
        )
        sms.notify_owner(f"⚠️ AI failed to reply to {channel}:{sender_id} — please follow up manually.")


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
async def inbound_chat(request: Request) -> dict:
    fallback = f"Thanks for reaching out to {config.BUSINESS_NAME}! We'll follow up with you shortly."
    try:
        data = await request.json()
        session_id = (data.get("session_id") or "").strip()
        body = (data.get("message") or "").strip()
        if not session_id or not body:
            return {"reply": ""}
        reply = handle_inbound("chat", session_id, body)
        return {"reply": reply or fallback}
    except Exception:
        # A failure in one channel must never 500 the widget — degrade gracefully.
        logger.exception("Chat handler error")
        return {"reply": fallback}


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
    import re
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
# CHANNEL: Voice  (every call here is, by definition, a missed call)
# ===========================================================================

@app.post("/voice")
async def voice(request: Request, background: BackgroundTasks) -> Response:
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)

    caller = form.get("From", "")
    logger.info("Missed call from %s", caller)
    if caller and caller != config.OWNER_PHONE_NUMBER:
        background.add_task(handle_missed_call, caller)

    vr = VoiceResponse()
    vr.say(
        f"You've reached {config.BUSINESS_NAME}. We're probably out on the water. "
        "This call may be recorded. Leave a message after the tone, or hang up "
        "and we'll text you right back.",
        voice="Polly.Matthew",
    )
    vr.record(
        max_length=config.MAX_VOICEMAIL_SECONDS,
        play_beep=True,
        transcribe=True,
        transcribe_callback=f"{config.PUBLIC_BASE_URL}/voice/transcription",
    )
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")


def handle_missed_call(caller: str) -> None:
    convo = database.get_or_create_conversation(caller)
    if convo["opted_out"]:
        logger.info("Caller %s has opted out; not texting back.", caller)
        return
    database.add_message(caller, "system", "[Missed call received]")
    sms.send_sms(
        caller,
        f"Hey, this is the booking assistant for {config.BUSINESS_NAME} — sorry we "
        "missed your call! Are you looking to book a trip, or do you have a question "
        "I can help with? (Reply STOP to opt out.)",
    )
    sms.notify_owner(f"📞 Missed call from {caller}. I texted them back — watch this thread.")


@app.post("/voice/transcription")
async def transcription(request: Request, background: BackgroundTasks) -> Response:
    form = dict((await request.form()).items())
    if not await _verify_twilio(request, form):
        return Response(status_code=403)

    caller = form.get("From", "")
    text = (form.get("TranscriptionText") or "").strip()
    status = form.get("TranscriptionStatus", "")

    if caller and status == "completed" and text:
        logger.info("Voicemail transcript from %s: %s", caller, text[:120])
        database.set_voicemail(caller, text)
        database.add_message(caller, "system", f"[Voicemail transcript: {text}]")
        sms.notify_owner(f"🎙 Voicemail from {caller}: \"{text[:300]}\"")
        background.add_task(send_ai_reply, "sms", caller)

    return Response(status_code=204)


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
# Owner dashboard (HTTP Basic auth) — view conversations across all channels
# ===========================================================================

@app.get("/dashboard")
def dashboard_page(_: str = Depends(_require_login)) -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "dashboard.html")


@app.get("/api/threads")
def api_threads(_: str = Depends(_require_login)) -> dict:
    return {"stats": database.dashboard_stats(), "threads": database.list_threads()}


@app.get("/api/threads/{conversation_id}")
def api_thread(conversation_id: int, _: str = Depends(_require_login)) -> dict:
    return {"messages": database.thread_messages(conversation_id)}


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
            "email": "on" if email_channel.is_configured() else "off (SMTP not configured)",
            "email_inbound_poll": email_poller.status(),
            "ai_brain": "on" if ai.is_configured() else "off (ANTHROPIC_API_KEY not set)",
        },
    }
