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

import logging

from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse
from twilio.twiml.messaging_response import MessagingResponse

from app import ai, config, database, sms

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

STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
START_WORDS = {"start", "unstop", "yes"}


@app.on_event("startup")
def startup() -> None:
    for p in config.validate():
        logger.warning("CONFIG PROBLEM: %s", p)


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
        # TODO: wire app/email.py -> send_email(recipient, text)
        if record:
            database.add_message(recipient, "assistant", text, channel="email")
        logger.warning("Email channel not wired yet; reply not delivered to %s", recipient)
        return False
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
    data = await request.json()
    session_id = (data.get("session_id") or "").strip()
    body = (data.get("message") or "").strip()
    if not session_id or not body:
        return {"reply": ""}
    reply = handle_inbound("chat", session_id, body)
    if not reply:
        reply = f"Thanks for reaching out to {config.BUSINESS_NAME}! We'll follow up with you shortly."
    return {"reply": reply}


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
# Health check
# ===========================================================================

@app.get("/")
def health() -> dict:
    return {"status": "ok", "business": config.BUSINESS_NAME, "config_problems": config.validate()}
