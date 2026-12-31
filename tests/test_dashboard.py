"""The owner dashboard: who needs a person, and replying, pausing and handing back."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import ai, config, database, email_channel, email_poller, main, sms, workflow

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
    client, emails = dash
    replies = iter(["The owner will call you.\n[OWNER]", "It's $500."])

    class FakeClaude:
        class messages:
            @staticmethod
            def create(**kw):
                assert "[OWNER]" in kw["system"]
                block = type("B", (), {"type": "text", "text": next(replies)})
                return type("R", (), {"content": [block]})

    monkeypatch.setattr(ai, "_in_background", lambda task, *args: task(*args))
    monkeypatch.setattr(ai, "_client", FakeClaude)
    for sender in ("web_1", "web_2"):
        database.add_message(sender, "customer", "Hi", channel="chat")
    assert ai.generate_reply("web_1", channel="chat") == "The owner will call you."
    assert ai.generate_reply("web_2", channel="chat") == "It's $500."
    flagged = [t["sender_id"] for t in client.get("/api/threads").json()["threads"] if t["needs_owner"]]
    assert flagged == ["web_1"]
    assert len(emails) == 1 and "The owner will call you." in emails[0][1]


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


# --- The assistant's document and workflow ---

def set_workflow(client, **changes):
    settings = client.get("/api/assistant").json()["workflow"] | changes
    return client.put("/api/workflow", json=settings)


def test_saved_document_is_what_the_assistant_reads(dash):
    client, _ = dash
    start = client.get("/api/assistant").json()
    assert start["document"] == start["original"] and start["versions"] == []
    client.put("/api/document", json={"body": "## Prices\nLevel 1 is $550."})
    client.put("/api/document", json={"body": "## Prices\nLevel 1 is $550."})  # no change, no version
    assert len(client.get("/api/assistant").json()["versions"]) == 1
    text = client.get("/api/instructions?channel=email").json()["text"]
    assert "$550" in text and start["original"][:200] not in text
    assert client.put("/api/document", json={"body": "  "}).status_code == 422


@pytest.mark.parametrize("mode, sent, flag", [
    ("answer", "AI reply", None), ("draft", "follow up", "Draft ready"), ("leave", "follow up", "Left for you")])
def test_channel_modes_on_chat(dash, monkeypatch, mode, sent, flag):
    client, _ = dash
    monkeypatch.setattr(ai, "generate_reply", lambda *a, **k: "AI reply")
    set_workflow(client, channels={"chat": mode})
    assert sent in client.post("/chat", json={"session_id": "web_1", "message": "Hi"}).json()["reply"]
    t = only_thread(client)
    assert t["needs_owner"] == flag
    draft = client.get(f"/api/threads/{t['id']}").json()["thread"]["draft"]
    assert draft == ("AI reply" if mode == "draft" else None)


def test_approving_a_draft_sends_it_and_keeps_the_assistant_on(dash, monkeypatch):
    client, emails = dash
    monkeypatch.setattr(ai, "generate_reply", lambda *a, **k: "Draft text")
    database.add_message(ANN, "customer", "Hi", channel="email")
    email_poller.draft_reply("email", ANN)
    assert "Draft text" in emails[0][1]  # the alert to the owner
    t = only_thread(client)
    client.post(f"/api/threads/{t['id']}/reply", json={"text": "Draft text, edited"})
    assert emails[1][:2] == (ANN, "Draft text, edited")
    thread = client.get(f"/api/threads/{t['id']}").json()["thread"]
    assert not thread["draft"] and not thread["ai_paused"] and not thread["needs_owner"]


def test_first_matching_rule_wins_over_the_channel(dash):
    client, _ = dash
    set_workflow(client, channels={"chat": "leave"}, rules=[
        {"words": "refund, hurt", "action": "leave"},
        {"words": "price", "channel": "chat", "action": "reply", "reply": "{business}: $500"},
        {"words": "refund", "action": "draft"}])
    assert workflow.decide("chat", "I want a REFUND, what price?") == ("leave", "")
    assert workflow.decide("chat", "price?") == ("reply", f"{config.BUSINESS_NAME}: $500")
    assert workflow.decide("email", "price?") == ("answer", "")
    assert workflow.decide("email", "priceless refunds") == ("answer", "")  # whole words only


def test_working_hours_only_make_a_channel_stricter(dash):
    client, _ = dash
    hours = client.get("/api/assistant").json()["workflow"]["hours"] | {"during": "draft"}
    set_workflow(client, hours=hours, channels={"email": "leave"})
    monday_noon = datetime(2027, 1, 4, 17, tzinfo=timezone.utc)  # 12:00 in New York
    assert workflow.decide("chat", "Hi", monday_noon)[0] == "draft"
    assert workflow.decide("email", "Hi", monday_noon)[0] == "leave"
    assert workflow.decide("chat", "Hi", monday_noon + timedelta(hours=5))[0] == "answer"  # 17:00
    assert workflow.decide("chat", "Hi", monday_noon - timedelta(days=1))[0] == "answer"  # Sunday


def test_assistant_takes_over_again_when_the_time_is_up(dash):
    client, _ = dash
    database.set_paused(CALLER, True)
    past = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    with database.get_db() as db:
        db.execute("UPDATE conversations SET paused_at = ?", (past,))
    paused = lambda: workflow.is_paused(database.get_or_create_conversation(CALLER))
    assert paused()
    set_workflow(client, resume_after_hours=24)
    assert paused()
    set_workflow(client, resume_after_hours=4)
    assert not paused() and not only_thread(client)["ai_paused"]


def test_alerts_can_be_turned_off_and_redirected(dash):
    client, emails = dash
    set_workflow(client, alerts={"missed_call": False}, alert_email="me@example.com")
    main.handle_missed_call(CALLER)
    assert not emails
    main.handle_voicemail(CALLER, "Hi", "")
    assert emails[0][0] == "me@example.com"


def test_bad_workflow_is_refused_with_a_reason(dash):
    client, _ = dash
    for bad, reason in (({"rules": [{"words": " , "}]}, "at least one word"),
                        ({"rules": [{"words": "a", "action": "reply"}]}, "reply text"),
                        ({"alert_email": "a@b.co, c@d.co"}, "valid email")):
        answer = set_workflow(client, **bad)
        assert answer.status_code == 422 and reason in answer.json()["detail"][0]["msg"]


def test_owner_instructions_and_test_box(dash, monkeypatch):
    client, _ = dash
    set_workflow(client, instructions="Always mention the reef.")
    seen = {}

    class FakeClaude:
        class messages:
            @staticmethod
            def create(**kw):
                seen.update(kw)
                block = type("B", (), {"type": "text", "text": "I'll have the owner call.\n[OWNER]"})
                return type("R", (), {"content": [block]})

    monkeypatch.setattr(ai, "_client", FakeClaude)
    test = {"question": "Gear?", "channel": "sms", "document": "Unsaved facts"}
    assert client.post("/api/test", json=test).json() == {"reply": "I'll have the owner call.", "handed_off": True}
    assert "Unsaved facts" in seen["system"] and "reef" in seen["system"]
    assert client.get("/api/threads").json()["threads"] == []  # nothing recorded


def test_document_and_workflow_changes_need_the_dashboard(dash):
    other_site = TestClient(main.app)
    other_site.auth = ("owner", "secret")
    for method, path in (("PUT", "/api/document"), ("PUT", "/api/workflow"), ("POST", "/api/test")):
        assert other_site.request(method, path, json={"body": "x"}).status_code == 403
    assert TestClient(main.app).get("/api/assistant").status_code == 401
