"""The owner dashboard: who needs a person, and replying, pausing and handing back."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import ai, config, database, email_channel, main, sms

ANN = "ann@example.com"
CALLER = "+15615550001"


@pytest.fixture
def dash(monkeypatch, tmp_path):
    """Yields (client, emails): a signed-in dashboard and what was emailed."""
    monkeypatch.setattr(config, "DATABASE_PATH", str(tmp_path / "dash.db"))
    database.init_db()
    emails = []
    monkeypatch.setattr(email_channel, "send_email",
                        lambda to, body, **kw: emails.append((to, body, kw)) or True)
    client = TestClient(main.app, headers={"X-Dockline": "dashboard"})
    client.auth = ("owner", "secret")
    return client, emails


def only_thread(client):
    [thread] = client.get("/api/threads").json()["threads"]
    return thread


def test_email_reply_lands_in_the_customers_thread_and_pauses_the_ai(dash):
    client, emails = dash
    database.add_message(ANN, "customer", "Can I bring my dad?", channel="email")
    database.set_email_thread(ANN, "<abc@mail>", "Level 1")
    database.set_needs_owner(ANN, "Assistant promised you'd follow up", channel="email")
    t = only_thread(client)
    assert client.post(f"/api/threads/{t['id']}/reply", json={"text": " Sure! "}).status_code == 200
    assert emails == [(ANN, "Sure!", {"subject": "Re: Level 1", "in_reply_to": "<abc@mail>"})]
    t = only_thread(client)
    assert t["ai_paused"] and not t["needs_owner"] and t["last_role"] == "owner"
    client.post(f"/api/threads/{t['id']}/assistant", json={"paused": False})
    assert not only_thread(client)["ai_paused"]


def test_failed_reply_is_not_recorded_or_paused(dash, monkeypatch):
    client, _ = dash
    monkeypatch.setattr(email_channel, "send_email", lambda *a, **k: False)
    database.add_message(ANN, "customer", "Hi", channel="email")
    t = only_thread(client)
    assert client.post(f"/api/threads/{t['id']}/reply", json={"text": "Yo"}).status_code == 502
    t = only_thread(client)
    assert t["last_role"] == "customer" and not t["ai_paused"]


def test_texts_only_go_to_people_who_agreed_once_texting_is_live(dash, monkeypatch):
    client, _ = dash
    sent = []
    monkeypatch.setattr(sms, "send_sms", lambda *a, **k: sent.append((a, k)) or True)
    main.handle_missed_call(CALLER)
    t = only_thread(client)
    assert t["needs_owner"] == "Missed call"
    url = f"/api/threads/{t['id']}/reply"
    monkeypatch.setattr(config, "TEXTING_LIVE", False)
    assert "switched on" in client.post(url, json={"text": "Hi"}).json()["detail"]
    monkeypatch.setattr(config, "TEXTING_LIVE", True)
    assert "agreed" in client.post(url, json={"text": "Hi"}).json()["detail"]
    assert not sent
    database.record_text_consent(CALLER, "by pressing 1 on a call")
    assert client.post(url, json={"text": "Hi"}).status_code == 200 and len(sent) == 1


def test_chat_visitor_gets_the_owners_reply_once(dash, monkeypatch):
    client, _ = dash
    monkeypatch.setattr(ai, "generate_reply", lambda *a, **k: "AI reply")
    chat = {"session_id": "web_1", "message": "Hi", "live": True}
    assert client.post("/chat", json=chat).json() == {"reply": "AI reply"}
    url = f"/api/threads/{only_thread(client)['id']}/reply"
    assert client.post(url, json={"text": "It's Jarvis"}).status_code == 409  # old widget
    assert client.get("/chat/updates?session_id=web_1").json() == {"messages": []}
    assert client.post(url, json={"text": "It's Jarvis"}).status_code == 200
    [message] = client.get("/chat/updates?session_id=web_1").json()["messages"]
    assert message["body"] == "It's Jarvis"
    assert client.get(f"/chat/updates?session_id=web_1&after={message['id']}").json() == {"messages": []}
    assert client.post("/chat", json=chat).json() == {"reply": ""}  # the owner has it now
    assert only_thread(client)["needs_owner"] == "New message for you"
    client.get("/chat/updates?session_id=stranger")
    assert only_thread(client)


def test_handoff_marker_is_hidden_and_flags_the_conversation(dash, monkeypatch):
    client, _ = dash
    replies = iter(["The owner will call you.\n[OWNER]", "It's $500."])

    class FakeClaude:
        class messages:
            @staticmethod
            def create(**kw):
                assert "[OWNER]" in kw["system"]
                block = type("B", (), {"type": "text", "text": next(replies)})
                return type("R", (), {"content": [block]})

    monkeypatch.setattr(ai, "_client", FakeClaude)
    for sender in ("web_1", "web_2"):
        database.add_message(sender, "customer", "Hi", channel="chat")
    assert ai.generate_reply("web_1", channel="chat") == "The owner will call you."
    assert ai.generate_reply("web_2", channel="chat") == "It's $500."
    flagged = [t["sender_id"] for t in client.get("/api/threads").json()["threads"] if t["needs_owner"]]
    assert flagged == ["web_1"]


def test_website_form_waits_for_the_owner_until_done(dash):
    client, _ = dash
    client.post("/contact", json={"name": "Ann", "email": ANN, "phone": "561-555-0001", "question": "Dates?"})
    t = only_thread(client)
    assert (t["display_name"], t["needs_owner"]) == ("Ann", "Website form")
    messages = client.get(f"/api/threads/{t['id']}").json()["messages"]
    assert messages[0]["body"] == f"[Phone: {CALLER}]"
    client.post(f"/api/threads/{t['id']}/done")
    assert client.get("/api/threads").json()["stats"]["needs_you"] == 0


def test_changes_need_the_login_and_the_dashboard_itself(dash):
    client, emails = dash
    database.add_message(ANN, "customer", "Hi", channel="email")
    base = f"/api/threads/{only_thread(client)['id']}"
    for path, body in (("reply", {"text": "x"}), ("assistant", {"paused": True}), ("done", {})):
        stranger = TestClient(main.app, headers={"X-Dockline": "dashboard"})
        assert stranger.post(f"{base}/{path}", json=body).status_code == 401
        other_site = TestClient(main.app)
        other_site.auth = ("owner", "secret")
        assert other_site.post(f"{base}/{path}", json=body).status_code == 403
    assert not emails


def test_existing_database_gets_the_new_columns(monkeypatch, tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY, channel TEXT, sender_id TEXT, "
               "display_name TEXT, ai_paused INTEGER DEFAULT 0, opted_out INTEGER DEFAULT 0, "
               "voicemail_text TEXT, created_at TEXT, updated_at TEXT)")
    db.commit()
    db.close()
    monkeypatch.setattr(config, "DATABASE_PATH", path)
    for _ in range(2):
        database.init_db()
    database.add_message(CALLER, "customer", "Hi")
    database.set_needs_owner(CALLER, "Voicemail")
    assert database.list_threads()[0]["needs_owner"] == "Voicemail"
