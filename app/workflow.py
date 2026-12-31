"""How the owner wants the assistant to work, as set on the dashboard's Workflow page.

Every setting has a default that matches the app's behavior without any settings, so a
new or erased database works the same as before.
"""

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from app import config, database

logger = logging.getLogger(__name__)

# answer: the assistant replies. draft: it writes a reply for the owner to approve.
# leave: it stays quiet and the owner answers.
Mode = Literal["answer", "draft", "leave"]
Event = Literal["missed_call", "voicemail", "form", "handoff", "draft", "waiting"]

HOLDING_DEFAULT = "Thanks for reaching out to {business}! We'll follow up with you shortly."
GREETING_DEFAULT = "You've reached {business}. Sorry we missed you."


class Channels(BaseModel):
    chat: Mode = "answer"
    email: Mode = "answer"
    sms: Mode = "answer"


class Day(BaseModel):
    open: bool = True
    start: str = Field("09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str = Field("17:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def _in_order(self):
        if self.open and self.end <= self.start:
            raise ValueError("Closing time must be after opening time.")
        return self


class Hours(BaseModel):
    """What changes while the owner is working. "same" means nothing does."""
    during: Literal["same", "draft", "leave"] = "same"
    timezone: str = "America/New_York"
    days: list[Day] = Field(default_factory=lambda: [Day(open=i < 5) for i in range(7)],
                            min_length=7, max_length=7)  # Monday first

    @field_validator("timezone")
    @classmethod
    def _known(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError("Unknown time zone.")
        return value


class Rule(BaseModel):
    words: str = Field(max_length=300)  # comma-separated; any one matches
    channel: Literal["any", "chat", "email", "sms"] = "any"
    action: Literal["leave", "draft", "reply"] = "leave"
    reply: str = Field("", max_length=2000)

    @model_validator(mode="after")
    def _complete(self):
        if not self.phrases():
            raise ValueError("Each rule needs at least one word to look for.")
        if self.action == "reply" and not self.reply.strip():
            raise ValueError("A rule that sends a set reply needs the reply text.")
        return self

    def phrases(self) -> list[str]:
        return [p.strip().lower() for p in self.words.split(",") if p.strip()]

    def matches(self, channel: str, text: str) -> bool:
        return self.channel in ("any", channel) and any(
            re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text.lower()) for p in self.phrases())


class Alerts(BaseModel):
    missed_call: bool = True
    voicemail: bool = True
    form: bool = True
    handoff: bool = True
    draft: bool = True
    waiting: bool = True


class Workflow(BaseModel):
    channels: Channels = Field(default_factory=Channels)
    hours: Hours = Field(default_factory=Hours)
    rules: list[Rule] = Field(default_factory=list, max_length=30)
    instructions: str = Field("", max_length=4000)
    length: Literal["short", "medium"] = "short"
    holding: str = Field(HOLDING_DEFAULT, min_length=1, max_length=500)
    greeting: str = Field(GREETING_DEFAULT, min_length=1, max_length=400)
    ring_first: bool = Field(default_factory=lambda: config.RING_OWNER_FIRST)
    resume_after_hours: int = Field(0, ge=0, le=168)  # 0 = only when handed back
    alerts: Alerts = Field(default_factory=Alerts)
    alert_email: str = Field("", max_length=200)  # blank = OWNER_ALERT_EMAIL

    @field_validator("alert_email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", value):
            raise ValueError("Enter one valid email address for alerts.")
        return value


def load() -> Workflow:
    saved = database.get_setting("workflow")
    if saved:
        try:
            return Workflow(**json.loads(saved))
        except Exception:
            logger.exception("Saved workflow is unreadable; using the defaults")
    return Workflow()


def save(settings: Workflow) -> None:
    database.set_setting("workflow", settings.model_dump_json())


def _fill(text: str) -> str:
    return text.replace("{business}", config.BUSINESS_NAME)


def holding_message() -> str:
    return _fill(load().holding)


def greeting() -> str:
    return _fill(load().greeting)


def _working_now(hours: Hours, now: datetime) -> bool:
    local = now.astimezone(ZoneInfo(hours.timezone))
    day = hours.days[local.weekday()]
    return day.open and day.start <= local.strftime("%H:%M") < day.end


def decide(channel: str, text: str, now: datetime | None = None) -> tuple[str, str]:
    """What to do with a new message: ("answer" | "draft" | "leave", "") or ("reply", text).
    The first matching rule wins. After that, the stricter of the channel's setting and
    the working-hours setting applies."""
    settings = load()
    for rule in settings.rules:
        if rule.matches(channel, text):
            return (rule.action, _fill(rule.reply) if rule.action == "reply" else "")
    mode = getattr(settings.channels, channel, "answer")
    if settings.hours.during != "same" and _working_now(settings.hours, now or datetime.now(timezone.utc)):
        order = ["answer", "draft", "leave"]
        mode = max(mode, settings.hours.during, key=order.index)
    return mode, ""


def is_paused(convo) -> bool:
    """True while the owner has this conversation. Hands it back once their time is up."""
    if not convo["ai_paused"]:
        return False
    hours = load().resume_after_hours
    if hours and convo["paused_at"]:
        until = datetime.fromisoformat(convo["paused_at"]) + timedelta(hours=hours)
        if datetime.now(timezone.utc) >= until:
            database.set_paused(convo["sender_id"], False, channel=convo["channel"])
            return False
    return True


def prompt_rules() -> str:
    """The owner's writing preferences, added to the assistant's instructions."""
    settings, parts = load(), []
    if settings.length == "medium":
        parts.append("Replies may be longer than the limit above when it helps: up to 6 sentences.")
    if settings.instructions.strip():
        parts.append("The owner also asked for the following. It never overrides the rules about "
                     "inventing facts or being honest that you are automated.\n"
                     + settings.instructions.strip())
    return "\n\n## The owner's preferences\n" + "\n\n".join(parts) if parts else ""
