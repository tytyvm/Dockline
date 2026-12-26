"""Central configuration. Everything comes from environment variables (.env file)."""

import os
from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER", "")

OWNER_PHONE_NUMBER = os.getenv("OWNER_PHONE_NUMBER", "")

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
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
EMAIL_FROM = os.getenv("EMAIL_FROM", "")  # e.g. "MM Freediving <hello@mmfreediving.com>"

# --- Inbound email polling (IMAP). Reuses the SMTP_USER/SMTP_PASS login. ---
# The poller reads unseen mail, runs it through the AI, and replies. On a
# sleeping free tier it runs whenever the service is awake; a keep-alive ping
# (see EMAIL_SETUP.md) keeps it running 24/7.
IMAP_HOST = os.getenv("IMAP_HOST", "imap.gmail.com")
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
EMAIL_POLL_ENABLED = os.getenv("EMAIL_POLL_ENABLED", "true").lower() in ("1", "true", "yes", "on")
EMAIL_POLL_INTERVAL = int(os.getenv("EMAIL_POLL_INTERVAL", "120"))  # seconds between polls

# How many seconds the owner's forwarded phone rings before voicemail kicks in
# (only relevant if you use Option A / <Dial> forwarding — see README)
RING_TIMEOUT_SECONDS = 20

# Max length of a voicemail recording in seconds
MAX_VOICEMAIL_SECONDS = 120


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
