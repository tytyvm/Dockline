import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Fixed settings, so tests never use real credentials or a real database.
os.environ.update({
    "DATABASE_PATH": os.path.join(tempfile.mkdtemp(), "test.db"),
    "ANTHROPIC_API_KEY": "", "TWILIO_ACCOUNT_SID": "", "TWILIO_AUTH_TOKEN": "",
    "DASHBOARD_USER": "owner", "DASHBOARD_PASS": "secret",
    "SMTP_HOST": "smtp.test", "SMTP_PORT": "587", "IMAP_HOST": "imap.test",
    "SMTP_USER": "biz@gmail.com", "SMTP_PASS": "abcdefghijklmnop",
    "EMAIL_FROM": "Biz <biz@gmail.com>", "EMAIL_POLL_ENABLED": "true",
    "GMAIL_SCRIPT_URL": "", "GMAIL_SCRIPT_SECRET": "",
})
