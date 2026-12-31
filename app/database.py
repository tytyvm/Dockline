"""SQLite storage for conversations and messages.

Now multi-channel: a conversation is identified by (channel, sender_id):
  - sms   : sender_id is the phone number (+1...)
  - chat  : sender_id is a per-browser session id
  - email : sender_id is the email address
  - fb    : sender_id is the Messenger page-scoped user id

Every function keeps channel='sms' as the default, so the existing SMS/voice
code keeps working unchanged while new channels pass channel= explicitly.
"""

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from app import config


def _ensure_dir() -> None:
    db_dir = os.path.dirname(config.DATABASE_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)


@contextmanager
def get_db():
    _ensure_dir()
    conn = sqlite3.connect(config.DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_NEW_CONVERSATIONS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel TEXT NOT NULL DEFAULT 'sms',
        sender_id TEXT NOT NULL,
        display_name TEXT,
        ai_paused INTEGER NOT NULL DEFAULT 0,
        opted_out INTEGER NOT NULL DEFAULT 0,
        voicemail_text TEXT,
        needs_owner TEXT,
        email_message_id TEXT,
        email_subject TEXT,
        chat_seen_at TEXT,
        paused_at TEXT,
        draft TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(channel, sender_id)
    );
"""


def init_db() -> None:
    with get_db() as db:
        db.executescript(
            _NEW_CONVERSATIONS_SCHEMA
            + """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id),
                role TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            -- Every saved version of the assistant's document. The newest is in use.
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_conversation
                ON messages(conversation_id, id);
            """
        )
    _migrate_legacy_schema()
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Columns added after the first release, for databases created before them."""
    with get_db() as db:
        have = {r["name"] for r in db.execute("PRAGMA table_info(conversations)").fetchall()}
        for column in ("needs_owner", "email_message_id", "email_subject", "chat_seen_at",
                       "paused_at", "draft"):
            if column not in have:
                db.execute(f"ALTER TABLE conversations ADD COLUMN {column} TEXT")


def _migrate_legacy_schema() -> None:
    """Upgrade an older DB that still has a `customer_phone` column to the new
    (channel, sender_id) layout. Safe to run repeatedly and a no-op on fresh DBs."""
    with get_db() as db:
        cols = [r["name"] for r in db.execute("PRAGMA table_info(conversations)").fetchall()]
        if "customer_phone" not in cols:
            return  # already on the new schema (or brand new)

        legacy = db.execute("SELECT * FROM conversations").fetchall()
        db.executescript(
            "ALTER TABLE conversations RENAME TO conversations_old;"
            + _NEW_CONVERSATIONS_SCHEMA
        )
        for r in legacy:
            db.execute(
                "INSERT INTO conversations "
                "(id, channel, sender_id, ai_paused, opted_out, voicemail_text, created_at, updated_at) "
                "VALUES (?, 'sms', ?, ?, ?, ?, ?, ?)",
                (
                    r["id"], r["customer_phone"], r["ai_paused"], r["opted_out"],
                    r["voicemail_text"], r["created_at"], r["updated_at"],
                ),
            )
        db.execute("DROP TABLE conversations_old")


def get_or_create_conversation(sender_id: str, channel: str = "sms",
                               display_name: str | None = None) -> sqlite3.Row:
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM conversations WHERE channel = ? AND sender_id = ?",
            (channel, sender_id),
        ).fetchone()
        if row:
            if display_name and not row["display_name"]:
                db.execute(
                    "UPDATE conversations SET display_name = ? WHERE id = ?",
                    (display_name, row["id"]),
                )
            return row
        db.execute(
            "INSERT INTO conversations (channel, sender_id, display_name, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (channel, sender_id, display_name, _now(), _now()),
        )
        return db.execute(
            "SELECT * FROM conversations WHERE channel = ? AND sender_id = ?",
            (channel, sender_id),
        ).fetchone()


def add_message(sender_id: str, role: str, body: str, channel: str = "sms") -> None:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        db.execute(
            "INSERT INTO messages (conversation_id, role, body, created_at) VALUES (?, ?, ?, ?)",
            (convo["id"], role, body, _now()),
        )
        db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), convo["id"]))
        if role == "owner":  # they answered, so it no longer waits for them
            db.execute("UPDATE conversations SET needs_owner = NULL WHERE id = ?", (convo["id"],))
        if role in ("owner", "assistant"):  # answered, so a waiting draft is out of date
            db.execute("UPDATE conversations SET draft = NULL WHERE id = ?", (convo["id"],))


def get_messages(sender_id: str, limit: int = 40, channel: str = "sms") -> list[sqlite3.Row]:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (convo["id"], limit),
        ).fetchall()
    return list(reversed(rows))


def count_messages_since(sender_id: str, role: str, since_iso: str, channel: str = "sms") -> int:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        return db.execute(
            "SELECT COUNT(*) AS n FROM messages "
            "WHERE conversation_id = ? AND role = ? AND created_at >= ?",
            (convo["id"], role, since_iso),
        ).fetchone()["n"]


FORM_NOTE = "[Website form from"


def count_forms_today() -> int:
    with get_db() as db:
        return db.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE substr(body, 1, ?) = ? "
            "AND substr(created_at, 1, 10) = substr(?, 1, 10)",
            (len(FORM_NOTE), FORM_NOTE, _now()),
        ).fetchone()["n"]


CONSENT_NOTE = "[Agreed to texts"


def record_text_consent(phone: str, how: str) -> None:
    add_message(phone, "system", f"{CONSENT_NOTE} {how}]")


def may_text(phone: str) -> bool:
    """True if this person agreed to texts, or texted us first, and hasn't opted out."""
    convo = get_or_create_conversation(phone)
    with get_db() as db:
        agreed = db.execute(
            "SELECT 1 FROM messages WHERE conversation_id = ? AND "
            "(role = 'customer' OR (role = 'system' AND substr(body, 1, ?) = ?)) LIMIT 1",
            (convo["id"], len(CONSENT_NOTE), CONSENT_NOTE),
        ).fetchone()
    return bool(agreed) and not convo["opted_out"]


def set_voicemail(sender_id: str, transcript: str, channel: str = "sms") -> None:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        db.execute(
            "UPDATE conversations SET voicemail_text = ?, updated_at = ? WHERE id = ?",
            (transcript, _now(), convo["id"]),
        )


def set_paused(sender_id: str, paused: bool, channel: str = "sms") -> None:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        db.execute(
            "UPDATE conversations SET ai_paused = ?, paused_at = ? WHERE id = ?",
            (1 if paused else 0, _now() if paused else None, convo["id"]),
        )


def set_needs_owner(sender_id: str, reason: str | None, channel: str = "sms") -> None:
    """Put a conversation on the dashboard's "Needs you" list, or take it off with None."""
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        db.execute("UPDATE conversations SET needs_owner = ? WHERE id = ?", (reason, convo["id"]))


def set_draft(sender_id: str, draft: str | None, channel: str = "sms") -> None:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        db.execute("UPDATE conversations SET draft = ? WHERE id = ?", (draft, convo["id"]))


def get_setting(name: str) -> str | None:
    with get_db() as db:
        row = db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
    return row["value"] if row else None


def set_setting(name: str, value: str) -> None:
    with get_db() as db:
        db.execute("INSERT INTO settings (name, value) VALUES (?, ?) "
                   "ON CONFLICT(name) DO UPDATE SET value = excluded.value", (name, value))


def save_document(body: str) -> None:
    with get_db() as db:
        db.execute("INSERT INTO documents (body, created_at) VALUES (?, ?)", (body, _now()))


def latest_document() -> str | None:
    with get_db() as db:
        row = db.execute("SELECT body FROM documents ORDER BY id DESC LIMIT 1").fetchone()
    return row["body"] if row else None


def list_documents(limit: int = 30) -> list[dict]:
    with get_db() as db:
        rows = db.execute("SELECT * FROM documents ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def set_email_thread(sender_id: str, message_id: str | None, subject: str | None) -> None:
    """Remember the customer's latest email, so the owner's reply lands in the same thread."""
    convo = get_or_create_conversation(sender_id, channel="email")
    with get_db() as db:
        db.execute("UPDATE conversations SET email_message_id = ?, email_subject = ? WHERE id = ?",
                   (message_id, subject, convo["id"]))


def owner_chat_messages(session_id: str, after_id: int) -> list[dict]:
    """The owner's messages a chat visitor hasn't seen yet. Also notes that the visitor's
    chat window can receive them. Never creates a conversation."""
    with get_db() as db:
        db.execute("UPDATE conversations SET chat_seen_at = ? WHERE channel = 'chat' AND sender_id = ?",
                   (_now(), session_id))
        rows = db.execute(
            "SELECT m.id, m.body FROM messages m JOIN conversations c ON c.id = m.conversation_id "
            "WHERE c.channel = 'chat' AND c.sender_id = ? AND m.role = 'owner' AND m.id > ? "
            "ORDER BY m.id",
            (session_id, after_id),
        ).fetchall()
    return [dict(r) for r in rows]


def get_conversation(conversation_id: int) -> dict | None:
    with get_db() as db:
        row = db.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    return dict(row) if row else None


def set_opted_out(sender_id: str, opted_out: bool, channel: str = "sms") -> None:
    convo = get_or_create_conversation(sender_id, channel=channel)
    with get_db() as db:
        db.execute(
            "UPDATE conversations SET opted_out = ?, updated_at = ? WHERE id = ?",
            (1 if opted_out else 0, _now(), convo["id"]),
        )


def recent_conversations(limit: int = 100) -> list[sqlite3.Row]:
    """Most recently active conversations across all channels (for the dashboard)."""
    with get_db() as db:
        return db.execute(
            "SELECT * FROM conversations ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()


def list_threads(limit: int = 200) -> list[dict]:
    """Dashboard feed: every conversation with its last message + message count,
    those waiting for the owner first,
    then newest activity. One row per (channel, sender_id)."""
    with get_db() as db:
        rows = db.execute(
            """
            SELECT c.id, c.channel, c.sender_id, c.display_name,
                   c.ai_paused, c.opted_out, c.needs_owner, c.updated_at,
                   (SELECT body FROM messages m WHERE m.conversation_id = c.id
                      ORDER BY m.id DESC LIMIT 1) AS last_body,
                   (SELECT role FROM messages m WHERE m.conversation_id = c.id
                      ORDER BY m.id DESC LIMIT 1) AS last_role,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS msg_count
            FROM conversations c
            ORDER BY c.needs_owner IS NULL, c.updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def thread_messages(conversation_id: int) -> list[dict]:
    """All messages in one conversation, oldest first, for the thread view."""
    with get_db() as db:
        rows = db.execute(
            "SELECT role, body, created_at FROM messages WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def dashboard_stats(today_start: str, week_start: str) -> dict:
    """Headline counts. The browser sends the start times, since only it knows the
    owner's time zone."""
    with get_db() as db:
        def count(sql: str, *args) -> int:
            return db.execute(f"SELECT COUNT(*) AS n FROM {sql}", args).fetchone()["n"]

        return {
            "needs_you": count("conversations WHERE needs_owner IS NOT NULL"),
            "new_today": count("conversations WHERE created_at >= ?", today_start),
            "ai_replies_week": count("messages WHERE role = 'assistant' AND created_at >= ?", week_start),
        }
