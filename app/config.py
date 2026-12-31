"""Central configuration. Everything comes from environment variables (.env file)."""

import os
import re
from email.utils import parseaddr

from dotenv import load_dotenv

load_dotenv()


def _squash(value: str) -> str:
    """Remove every space, newline and invisible character, plus wrapping quotes.

    Gmail shows app passwords in four spaced groups, and pasting into a host's
    settings page can add a trailing newline. Either one breaks the IMAP login
    with "Failed to parse your command". App passwords never contain spaces.
    """
    return re.sub(r"[\s\u200b\u2060\ufeff]", "", value).strip("\"'")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER", "")

OWNER_PHONE_NUMBER = os.getenv("OWNER_PHONE_NUMBER", "")

# Set to true only once the carriers approve the texting campaign (A2P 10DLC).
# Until then US carriers block every text, so the greeting doesn't promise one
# and owner alerts go by email.
TEXTING_LIVE = os.getenv("TEXTING_LIVE", "false").strip().lower() in ("1", "true", "yes", "on")

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
BUSINESS_NAME = os.getenv("BUSINESS_NAME", "MM Freediving")
KNOWLEDGE_FILE = os.getenv("KNOWLEDGE_FILE", "app/knowledge/mm_freediving.md")
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/app.db")

# Claude model used for the conversation brain. Override with the CLAUDE_MODEL
# env var without touching code (e.g. bump to a newer Sonnet when you want).
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5")

# Which website origins may call the /chat endpoint (comma-separated env var).
# Lock this to your real site in production; localhost is included for testing.
ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv(
        "ALLOWED_ORIGINS",
        "https://mmfreediving.com,https://www.mmfreediving.com,http://localhost:8000",
    ).split(",") if o.strip()
]

# --- Owner dashboard login (HTTP Basic). Change these before going live. ---
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASS = os.getenv("DASHBOARD_PASS", "")  # blank = dashboard disabled (locked)

# --- Email channel (SMTP). Leave blank to disable email; the app still runs. ---
SMTP_HOST = _squash(os.getenv("SMTP_HOST", ""))
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
_smtp_user = os.getenv("SMTP_USER", "").strip()
# Accept "Name <address>" too, in case EMAIL_FROM's value was pasted here.
SMTP_USER = _squash(parseaddr(_smtp_user)[1] if "<" in _smtp_user else _smtp_user)
SMTP_PASS = _squash(os.getenv("SMTP_PASS", ""))
# Alternative to SMTP for hosts that block it (Render's free plan): a small Google
# script that sends from the Gmail account. Used when both are set. See EMAIL_SETUP.md.
GMAIL_SCRIPT_URL = _squash(os.getenv("GMAIL_SCRIPT_URL", ""))
GMAIL_SCRIPT_SECRET = _squash(os.getenv("GMAIL_SCRIPT_SECRET", ""))
EMAIL_FROM = " ".join(os.getenv("EMAIL_FROM", "").split())  # e.g. "MM Freediving <hello@mmfreediving.com>"

# --- Inbound email polling (IMAP). Reuses the SMTP_USER/SMTP_PASS login. ---
# The poller reads unseen mail, runs it through the AI, and replies. On a
# sleeping free tier it runs whenever the service is awake; a keep-alive ping
# (see EMAIL_SETUP.md) keeps it running 24/7.
IMAP_HOST = _squash(os.getenv("IMAP_HOST", "imap.gmail.com"))
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
EMAIL_POLL_ENABLED = os.getenv("EMAIL_POLL_ENABLED", "true").lower() in ("1", "true", "yes", "on")
EMAIL_POLL_INTERVAL = int(os.getenv("EMAIL_POLL_INTERVAL", "120"))  # seconds between polls
# Mail that arrived longer ago than this is left alone, so switching the poller
# on never answers an old backlog.
EMAIL_MAX_AGE_HOURS = int(os.getenv("EMAIL_MAX_AGE_HOURS", "24"))
# Most AI replies one address can get in 24 hours. Stops two bots emailing forever.
EMAIL_MAX_REPLIES_PER_DAY = int(os.getenv("EMAIL_MAX_REPLIES_PER_DAY", "10"))

# Ring OWNER_PHONE_NUMBER before Dockline answers. Turn off for a business whose own
# phone already forwards its unanswered calls to the Twilio number.
RING_OWNER_FIRST = os.getenv("RING_OWNER_FIRST", "true").strip().lower() in ("1", "true", "yes", "on")
# Twilio adds about 5 seconds, so the phone rings for about 20.
RING_TIMEOUT_SECONDS = 15

# Max length of a voicemail recording in seconds. Twilio only transcribes
# recordings shorter than 120 seconds, so stay under that.
MAX_VOICEMAIL_SECONDS = 110

# Most website contact forms accepted per day, so a bot can't flood the owner.
CONTACT_DAILY_LIMIT = 50

# Someone texted within this many minutes isn't sent the missed-call text again.
MISSED_CALL_QUIET_MINUTES = 30

# Where alerts about calls, voicemails and texts are emailed. Defaults to the business mailbox.
OWNER_ALERT_EMAIL = _squash(os.getenv("OWNER_ALERT_EMAIL", "")) or SMTP_USER


def validate() -> list[str]:
    """Return a list of human-readable problems with the current config."""
    problems = []
    if not ANTHROPIC_API_KEY:
        problems.append("ANTHROPIC_API_KEY is not set")
    if not TWILIO_ACCOUNT_SID or not TWILIO_AUTH_TOKEN:
        problems.append("Twilio credentials (TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN) are not set")
    if not TWILIO_PHONE_NUMBER:
        problems.append("TWILIO_PHONE_NUMBER is not set")
    if not OWNER_PHONE_NUMBER:
        problems.append("OWNER_PHONE_NUMBER is not set")
    return problems
