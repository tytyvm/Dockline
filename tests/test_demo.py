from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import ai, config, database, demo, email_channel, main

client = TestClient(main.app)
CHAT = {"business": "Ace Plumbing", "facts": "Drain clearing: $180",
        "messages": [{"role": "assistant", "body": "Sorry we missed you!"},
                     {"role": "customer", "body": "drain price?"}]}
LEAD = {"name": "Dana", "business": "Ace Plumbing", "contact": "Dana@ace.test"}


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    monkeypatch.setattr(demo, "chat_limit", demo.Limiter(40, 300))
    monkeypatch.setattr(demo, "lead_limit", demo.Limiter(5, 100))


@pytest.fixture
def brain(monkeypatch):
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="It's $180.")])
    monkeypatch.setattr(ai, "_get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    return calls


def test_site_and_status():
    assert "Dockline" in client.get("/site/").text
    assert client.get("/site/privacy.html").status_code == 200
    assert client.get("/demo/status").json() == {"live": False}


def test_chat_uses_only_the_visitors_business(brain):
    before = database.dashboard_stats()["total"]
    assert client.post("/demo/chat", json=CHAT).json() == {"reply": "It's $180."}
    system = brain[0]["system"]
    assert "Ace Plumbing" in system and "Drain clearing: $180" in system
    assert config.BUSINESS_NAME not in system
    assert [m["role"] for m in brain[0]["messages"]] == ["user", "assistant", "user"]
    assert database.dashboard_stats()["total"] == before  # demo chats are not stored


def test_chat_limits(brain, monkeypatch):
    assert client.post("/demo/chat", json={**CHAT, "facts": "x" * 2001}).status_code == 422
    monkeypatch.setattr(demo, "chat_limit", demo.Limiter(1, 2))
    codes = [client.post("/demo/chat", json=CHAT, headers={"x-forwarded-for": ip}).status_code
             for ip in ("1.1.1.1", "1.1.1.1", "2.2.2.2", "3.3.3.3")]
    assert codes == [200, 429, 200, 429]
    assert len(brain) == 2


def test_chat_without_ai_is_refused():
    assert client.post("/demo/chat", json=CHAT).status_code == 503


@pytest.mark.parametrize("sent", [True, False])
def test_lead_is_saved_and_reports_alert(monkeypatch, sent):
    mail = []
    monkeypatch.setattr(email_channel, "send_email", lambda to, body, **kw: mail.append((to, body)) or sent)
    assert client.post("/demo/lead", json=LEAD).json() == {"ok": True, "alerted": sent}
    assert mail[0][0] == config.LEAD_EMAIL and "dana@ace.test" in mail[0][1]
    assert any(t["channel"] == "lead" and t["sender_id"] == "dana@ace.test" for t in database.list_threads())


def test_bot_lead_is_dropped(monkeypatch):
    monkeypatch.setattr(email_channel, "send_email", lambda *a, **k: pytest.fail("sent"))
    assert client.post("/demo/lead", json={**LEAD, "contact": "bot@x.test", "website": "spam"}).json()["ok"]
    assert not any(t["sender_id"] == "bot@x.test" for t in database.list_threads())
