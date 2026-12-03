"""The AI brain: takes a conversation history and produces the next SMS reply."""

import logging

import anthropic

from app import config, database, prompts

logger = logging.getLogger(__name__)

_client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)


def _load_knowledge() -> str:
    try:
        with open(config.KNOWLEDGE_FILE, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        logger.error("Knowledge file not found: %s", config.KNOWLEDGE_FILE)
        return "(No business knowledge available — escalate all questions to the owner.)"


def generate_reply(sender_id: str, channel: str = "sms") -> str | None:
    """Generate the assistant's next reply for this customer's thread.

    Returns None if generation fails (caller decides the fallback behavior).
    """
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

    system_prompt = prompts.build_system_prompt(
        knowledge=_load_knowledge(),
        voicemail_text=convo["voicemail_text"],
    )

    try:
        response = _client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=300,
            system=system_prompt,
            messages=merged,
        )
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        return text or None
    except Exception:
        logger.exception("Claude API call failed for %s:%s", channel, sender_id)
        return None
