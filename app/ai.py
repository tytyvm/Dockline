"""The AI brain: takes a conversation history and produces the next SMS reply."""

import logging
import re
import threading

import anthropic

from app import config, database, prompts, sms, workflow

logger = logging.getLogger(__name__)

# The Anthropic client is created lazily and guarded so a missing/invalid
# API key can never crash the app at import time. If it can't be built, the
# brain degrades to None (callers fall back to a safe "owner will follow up").
_client = None


def _get_client():
    global _client
    if _client is not None:
        return _client
    if not config.ANTHROPIC_API_KEY:
        return None
    try:
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    except Exception:
        logger.exception("Could not initialize Anthropic client")
        return None
    return _client


# The model adds this to a reply that hands the customer to the owner. It is removed
# before sending and puts the conversation on the dashboard's "Needs you" list.
_HANDOFF = "[OWNER]"
HANDOFF_REASON = "Assistant promised you'd follow up"
_HANDOFF_RULE = f"""

## Telling the owner
Whenever your reply says the owner or instructor will follow up, call or confirm something, \
put {_HANDOFF} alone on the last line. The customer never sees it. Otherwise never write it."""


def is_configured() -> bool:
    return bool(config.ANTHROPIC_API_KEY)


def original_document() -> str:
    """The document this business was set up with, before any edits on the dashboard."""
    try:
        with open(config.KNOWLEDGE_FILE, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        logger.error("Knowledge file not found: %s", config.KNOWLEDGE_FILE)
        return "(No business knowledge available — escalate all questions to the owner.)"


def current_document() -> str:
    return database.latest_document() or original_document()


def instructions(channel: str, document: str | None = None, voicemail_text: str | None = None) -> str:
    """Everything the assistant is told before it reads the conversation."""
    return prompts.build_system_prompt(
        knowledge=document or current_document(), voicemail_text=voicemail_text, channel=channel,
    ) + workflow.prompt_rules() + _HANDOFF_RULE


def _ask(client, system: str, messages: list[dict], channel: str) -> tuple[str, bool]:
    """Returns the reply and whether it hands the customer to the owner."""
    response = client.messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=600 if channel == "email" else 300,
        system=system,
        messages=messages,
    )
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    reply = re.sub(r"\s*\[OWNER\]", "", text, flags=re.IGNORECASE).strip()
    return reply, reply != text


def try_out(question: str, channel: str, document: str) -> tuple[str, bool] | None:
    """Answer a test question from the dashboard. Nothing is saved or sent."""
    client = _get_client()
    if client is None:
        return None
    try:
        return _ask(client, instructions(channel, document),
                    [{"role": "user", "content": question}], channel)
    except Exception:
        logger.exception("Test question failed")
        return None


def _in_background(task, *args) -> None:
    threading.Thread(target=task, args=args, daemon=True).start()


def _hand_off(sender_id: str, channel: str, already: bool, reply: str) -> None:
    database.set_needs_owner(sender_id, HANDOFF_REASON, channel=channel)
    if not already:
        # A website visitor is waiting for the reply, so don't make them wait for this email.
        _in_background(sms.alert_owner, f"{sender_id} needs you" if channel != "chat"
                       else "A website visitor needs you",
                       f"The assistant said you would follow up.\n\nIts reply: {reply}\n\n"
                       f"Conversation: {config.PUBLIC_BASE_URL}/dashboard", "handoff")


def generate_reply(sender_id: str, channel: str = "sms", flag: bool = True) -> str | None:
    """Generate the assistant's next reply for this customer's thread. With flag off, a
    handoff isn't reported, because the owner is about to read the reply anyway.

    Returns None if generation fails (caller decides the fallback behavior).
    """
    client = _get_client()
    if client is None:
        logger.error("AI brain unavailable (no Anthropic client); returning None")
        return None

    convo = database.get_or_create_conversation(sender_id, channel=channel)
    history = database.get_messages(sender_id, channel=channel)

    # Map our stored roles onto the API's user/assistant roles.
    # Owner messages are folded in as context the assistant can see.
    api_messages = []
    for msg in history:
        if msg["role"] == "customer":
            api_messages.append({"role": "user", "content": msg["body"]})
        elif msg["role"] == "assistant":
            api_messages.append({"role": "assistant", "content": msg["body"]})
        elif msg["role"] == "owner":
            api_messages.append(
                {"role": "user", "content": f"[The business owner replied in this thread: {msg['body']}]"}
            )

    # The API requires the conversation to start with a user message and
    # alternate roles; merge consecutive same-role messages.
    merged: list[dict] = []
    for m in api_messages:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n" + m["content"]
        else:
            merged.append(dict(m))
    if not merged or merged[0]["role"] != "user":
        merged.insert(0, {"role": "user", "content": "[Customer called and was missed.]"})

    if merged[-1]["role"] == "assistant":
        # A voicemail follow-up comes after our own missed-call text. Without a new
        # user turn the model would continue that text instead of writing the next one.
        merged.append({"role": "user", "content": "[The customer left the voicemail quoted above. "
                                                  "Write the next text to them about it.]"})

    try:
        reply, handed_off = _ask(client, instructions(channel, voicemail_text=convo["voicemail_text"]),
                                 merged, channel)
    except Exception:
        logger.exception("Claude API call failed for %s:%s", channel, sender_id)
        return None
    if handed_off and flag:
        _hand_off(sender_id, channel, convo["needs_owner"] == HANDOFF_REASON, reply)
    return reply or None
