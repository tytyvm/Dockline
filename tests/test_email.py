import importlib
import json
import smtplib
import threading
import time
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from app import ai, config, database, email_channel, email_poller, main, prompts


class FakeMailbox:
    """Just enough of imaplib.IMAP4_SSL, with flags that persist like Gmail's."""

    def __init__(self):
        self.mail = {}  # uid -> [raw bytes, received timestamp, flags]
        self.store_ok = True
        self.fetched = []

    def __call__(self, *a, **k):
        return self

    def add(self, sender="ann@example.com", body="how much is level 1?",
            subject="Question", age_hours=0, html=None, **headers):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = sender, "biz@gmail.com", subject
        for k, v in headers.items():
            m[k.replace("_", "-")] = v
        m.set_content(body)
        if html:
            m.set_content(html, subtype="html")
        uid = str(len(self.mail) + 1).encode()
        self.mail[uid] = [m.as_bytes(), time.time() - age_hours * 3600, set()]
        return uid

    def flags(self, uid):
        return self.mail[uid][2]

    def login(self, *a): pass
    def select(self, *a): pass
    def logout(self): pass

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            hits = [u for u, m in self.mail.items() if not m[2] & {"\\Seen", "\\Flagged"}]
            return "OK", [b" ".join(hits)]
        raw, received, flags = self.mail[args[0]]
        if cmd == "FETCH":
            self.fetched.append(args[0])
            date = time.strftime('"%d-%b-%Y %H:%M:%S +0000"', time.gmtime(received))
            return "OK", [(b"1 (UID 1 INTERNALDATE " + date.encode() + b" BODY[] {9}", raw), b")"]
        if not self.store_ok:
            return "NO", [b""]
        flags.add(args[2].strip("()"))
        return "OK", [b""]


class FakeSMTP:
    def __init__(self):
        self.sent, self.fail, self.unreachable = [], None, False

    def __call__(self, *a, **k):
        if self.unreachable:
            raise OSError(101, "Network is unreachable")
        return self

    def __enter__(self): return self
    def __exit__(self, *a): pass
    def starttls(self): pass
    def login(self, *a): pass
    def close(self): pass

    def send_message(self, msg):
        if self.fail:
            raise self.fail
        self.sent.append(msg)


@pytest.fixture
def env(monkeypatch):
    with database.get_db() as db:
        db.execute("DELETE FROM messages")
        db.execute("DELETE FROM conversations")
    for store in (email_poller._ignored, email_poller._answered, email_poller._drafts):
        store.clear()
    monkeypatch.setattr(email_poller, "_sending_ok", False)
    monkeypatch.setattr(email_poller, "_last_error", None)
    monkeypatch.setattr(email_poller, "_has_polled", False)
    box, smtp = FakeMailbox(), FakeSMTP()
    monkeypatch.setattr(email_poller.imaplib, "IMAP4_SSL", box)
    monkeypatch.setattr(smtplib, "SMTP", smtp)
    calls = []
    monkeypatch.setattr(ai, "generate_reply",
                        lambda sender, channel, flag=True: calls.append(sender) or "Level 1 is $500.")
    box.smtp, box.ai_calls = smtp, calls
    return box


def test_customer_email_gets_one_threaded_reply(env):
    uid = env.add(Message_ID="<abc@example.com>")
    assert email_poller.poll_once()["replied"] == 1
    assert email_poller.poll_once()["replied"] == 0
    [reply] = env.smtp.sent
    assert reply["To"] == "ann@example.com"
    assert reply["Subject"] == "Re: Question"
    assert reply["In-Reply-To"] == "<abc@example.com>"
    assert "$500" in reply.get_content()
    assert env.flags(uid) == {"\\Seen"}
    assert email_poller.status() == "on"


@pytest.mark.parametrize("kwargs", [
    {"age_hours": 25},
    {"sender": "biz@gmail.com"},
    {"sender": "no-reply@shop.com"},
    {"List_Unsubscribe": "<https://x.test/u>"},
    {"List_Id": "news <news.x.test>"},
    {"Precedence": "bulk"},
    {"Auto_Submitted": "auto-replied"},
    {"Return_Path": "<>"},
])
def test_old_bulk_and_automated_mail_is_left_untouched(env, kwargs):
    uid = env.add(**kwargs)
    assert email_poller.poll_once()["ignored"] == 1
    assert not env.smtp.sent and not env.ai_calls
    assert env.flags(uid) == set()
    email_poller.poll_once()
    assert env.fetched.count(uid) == 1  # not downloaded again every two minutes


def test_failed_send_stays_unread_and_is_retried_without_a_second_ai_call(env):
    uid = env.add()
    env.smtp.fail = smtplib.SMTPServerDisconnected("dropped")
    result = email_poller.poll_once()
    assert result["failed"] == 1 and "error" in result
    assert env.flags(uid) == set()
    assert [m["role"] for m in database.get_messages("ann@example.com", channel="email")] == ["customer"]
    env.smtp.fail = None
    assert email_poller.poll_once()["replied"] == 1
    assert len(env.smtp.sent) == 1 and len(env.ai_calls) == 1
    assert env.flags(uid) == {"\\Seen"}


def test_no_duplicate_reply_when_marking_read_fails(env):
    uid = env.add()
    env.store_ok = False
    email_poller.poll_once()
    env.store_ok = True
    email_poller.poll_once()
    assert len(env.smtp.sent) == 1
    assert env.flags(uid) == {"\\Seen"}


def test_blocked_smtp_is_reported_before_any_ai_call(env):
    env.add()
    env.smtp.unreachable = True
    assert "Render's free plan" in email_poller.poll_once()["error"]
    assert not env.ai_calls
    health = TestClient(main.app).get("/").json()
    assert health["channels"]["email_inbound_poll"].startswith("error:")


def test_ai_failure_sends_holding_reply_and_stars_the_email(env, monkeypatch):
    monkeypatch.setattr(ai, "generate_reply", lambda *a, **k: None)
    uid = env.add()
    assert email_poller.poll_once()["needs_person"] == 1
    assert "follow up" in env.smtp.sent[0].get_content()
    assert env.flags(uid) == {"\\Flagged"}


@pytest.mark.parametrize("mode, flag", [("draft", "Draft ready"), ("leave", "Left for you")])
def test_workflow_can_hold_email_for_the_owner(env, monkeypatch, mode, flag):
    box, smtp = env, env.smtp
    monkeypatch.setattr(email_poller.workflow, "decide", lambda *a: (mode, ""))
    uid = box.add()
    email_poller.poll_once()
    assert box.flags(uid) == {"\\Flagged"}
    assert all(m["To"] != "ann@example.com" for m in smtp.sent)
    assert database.list_threads()[0]["needs_owner"] == flag


def test_daily_limit_stops_a_reply_loop(env, monkeypatch):
    monkeypatch.setattr(config, "EMAIL_MAX_REPLIES_PER_DAY", 2)
    for _ in range(4):
        env.add()
    result = email_poller.poll_once()
    assert result["replied"] == 2 and result["needs_person"] == 2
    assert len(env.smtp.sent) == 2


def test_long_folded_subject_can_be_answered(env):
    env.add(subject="Question about the freediving course " * 5)
    assert email_poller.poll_once()["replied"] == 1


def test_quoted_history_is_dropped_only_when_we_have_the_thread(env):
    reply = "Saturday works\n\nOn Mon, Dec 28, 2026 Biz <biz@gmail.com> wrote:\n> Which day?\n"
    env.add(body=reply)
    email_poller.poll_once()
    env.add(body=reply)
    email_poller.poll_once()
    first, second = [m["body"] for m in database.get_messages("ann@example.com", channel="email")
                     if m["role"] == "customer"]
    assert "Which day?" in first
    assert "Saturday works" in second and "Which day?" not in second


def test_html_only_email_is_read_without_css(env):
    env.add(html="<style>p{color:red}</style><p>Fins &amp; mask included?</p>")
    email_poller.poll_once()
    body = database.get_messages("ann@example.com", channel="email")[0]["body"]
    assert "Fins & mask included?" in body and "color" not in body


def test_email_endpoint_needs_the_login(env):
    client = TestClient(main.app)
    data = {"from": "victim@example.com", "text": "hi"}
    assert client.post("/email", data=data).status_code == 401
    assert not env.smtp.sent
    assert client.post("/email", data=data, auth=("owner", "secret")).json() == {"status": "ok"}
    assert env.smtp.sent[0]["To"] == "victim@example.com"


def test_health_accepts_head():
    assert TestClient(main.app).head("/").status_code == 200


@pytest.mark.parametrize("raw", ["abcd efgh ijkl mnop", "abcdefghijklmnop\n",
                                 "abcd\u00a0efgh\u00a0ijkl\u00a0mnop", '"abcdefghijklmnop"'])
def test_pasted_credentials_are_cleaned(monkeypatch, raw):
    monkeypatch.setenv("SMTP_PASS", raw)
    monkeypatch.setenv("SMTP_USER", "Biz <biz@gmail.com>\n")
    try:
        importlib.reload(config)
        assert config.SMTP_PASS == "abcdefghijklmnop"
        assert config.SMTP_USER == "biz@gmail.com"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_email_prompt_is_not_a_texting_prompt():
    assert "by EMAIL" in prompts.build_system_prompt("k", None, channel="email")
    assert "by EMAIL" not in prompts.build_system_prompt("k", None)


@pytest.fixture
def script(env, monkeypatch):
    """A local stand-in for the Google script, including Google's redirect."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if data.pop("secret") != "s3cret":
                server.answer = b'{"ok": false, "error": "bad secret"}'
            elif not data.get("check"):
                server.requests.append(data)
            self.send_response(302)
            self.send_header("Location", "/result")
            self.end_headers()

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(server.answer)

        def log_message(self, *a): pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.answer = [], b'{"ok": true}'
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(config, "GMAIL_SCRIPT_URL", f"http://127.0.0.1:{server.server_port}/exec")
    monkeypatch.setattr(config, "GMAIL_SCRIPT_SECRET", "s3cret")
    monkeypatch.setattr(config, "SMTP_HOST", "")
    yield server
    server.shutdown()
    server.server_close()


def test_reply_goes_through_the_google_script(env, script):
    uid = env.add(Message_ID="<abc@example.com>")
    assert email_poller.poll_once()["replied"] == 1
    [sent] = script.requests
    assert sent["to"] == "ann@example.com" and sent["subject"] == "Re: Question"
    assert sent["inReplyTo"] == "<abc@example.com>" and sent["name"] == "Biz"
    assert not env.smtp.sent and env.flags(uid) == {"\\Seen"}


def test_script_send_error_is_retried_with_the_same_id(env, script):
    email_poller._sending_ok = True
    uid = env.add(Message_ID="<abc@example.com>")
    script.answer = b'{"ok": false, "error": "quota"}'
    assert email_poller.poll_once()["failed"] == 1
    assert env.flags(uid) == set()
    script.answer = b'{"ok": true}'
    assert email_poller.poll_once()["replied"] == 1
    assert script.requests[0]["id"] == script.requests[1]["id"]


def test_script_setup_mistakes_are_explained(env, script, monkeypatch):
    script.answer = b"<html>Sign in</html>"
    assert "/exec" in email_channel.check_connection()
    monkeypatch.setattr(config, "GMAIL_SCRIPT_SECRET", "wrong")
    assert "GMAIL_SCRIPT_SECRET" in email_channel.check_connection()
