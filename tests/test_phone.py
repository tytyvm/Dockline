"""Calls, voicemail and texting, with Twilio, Claude and email faked."""

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app import ai, config, database, email_channel, main, sms

CALLER = "+15615550001"
OWNER = "+15615550199"
BASE = "https://dockline.test"


@pytest.fixture
def phone(monkeypatch):
    """Yields (post, texts, alerts): a signed Twilio request and what was sent."""
    monkeypatch.setattr(config, "DATABASE_PATH", config.DATABASE_PATH + ".phone")
    database.init_db()
    with database.get_db() as db:
        db.execute("DELETE FROM messages")
        db.execute("DELETE FROM conversations")
    texts, alerts = [], []

    class FakeTwilio:
        class messages:
            create = staticmethod(lambda **kw: texts.append(kw))

    monkeypatch.setattr(sms, "_twilio", FakeTwilio)
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", BASE)
    monkeypatch.setattr(config, "OWNER_PHONE_NUMBER", OWNER)
    monkeypatch.setattr(config, "TWILIO_PHONE_NUMBER", "+15615550100")
    monkeypatch.setattr(config, "RING_OWNER_FIRST", False)
    monkeypatch.setattr(config, "TEXTING_LIVE", True)
    monkeypatch.setattr(email_channel, "send_email",
                        lambda to, body, subject=None, **kw: alerts.append((subject, body)) or True)
    monkeypatch.setattr(ai, "generate_reply", lambda *a, **k: "AI reply")
    validator = RequestValidator("token")
    monkeypatch.setattr(main, "_validator", validator)
    client = TestClient(main.app)

    def post(path, **form):
        form = {"From": CALLER, **form}
        signature = validator.compute_signature(BASE + path, form)
        return client.post(path, data=form, headers={"X-Twilio-Signature": signature})

    return post, texts, alerts


def to_customer(texts):
    return [t["body"] for t in texts if t["to"] == CALLER]


def test_only_callers_who_press_1_are_texted(phone):
    post, texts, alerts = phone
    answer = post("/voice").text
    assert f'action="{BASE}/voice/done"' in answer  # otherwise Twilio loops back to /voice
    assert "press 1" in answer and "Texts are optional" in answer
    assert not to_customer(texts) and "Missed call" in alerts[0][0]
    assert "<Record" in post("/voice/keys", Digits="2").text
    assert not to_customer(texts)
    assert "<Record" in post("/voice/keys", Digits="1").text  # a message is still possible
    post("/voice/keys", Digits="1")
    assert len(to_customer(texts)) == 1
    assert texts[-1]["to"] == OWNER or texts[-1]["status_callback"] == f"{BASE}/sms/status"


def test_after_the_recording_the_call_ends(phone):
    post, texts, _ = phone
    answer = post("/voice/done", RecordingUrl="https://r")
    assert "<Hangup" in answer.text and "<Record" not in answer.text
    assert not texts


def test_before_approval_nothing_is_texted_or_promised(phone, monkeypatch):
    post, texts, alerts = phone
    monkeypatch.setattr(config, "TEXTING_LIVE", False)
    assert "text" not in post("/voice").text.split("<Record")[0]
    post("/voice/keys", Digits="1")
    post("/voice/transcription", TranscriptionStatus="completed", TranscriptionText="Level 1?")
    assert not texts
    assert "call them back" in alerts[0][1] and "Level 1?" in alerts[1][1]


def test_voicemail_gets_an_ai_text_only_with_consent(phone):
    post, texts, alerts = phone
    post("/voice/transcription", TranscriptionStatus="completed", TranscriptionText="Hello")
    assert not to_customer(texts)
    alerts.clear()
    database.record_text_consent(CALLER, "by pressing 1 on a call")
    post("/voice/transcription", TranscriptionStatus="completed", TranscriptionText="Level 1?")
    assert to_customer(texts) == ["AI reply"]
    assert "Level 1?" in alerts[0][1]


def test_failed_transcription_still_alerts(phone):
    post, texts, alerts = phone
    post("/voice/transcription", TranscriptionStatus="failed", RecordingUrl="https://r")
    assert not to_customer(texts)
    assert "https://r" in alerts[0][1]


@pytest.mark.parametrize("flag", ["set_opted_out", "set_paused"])
def test_opted_out_or_paused_voicemail_is_not_texted(phone, flag):
    post, texts, alerts = phone
    database.record_text_consent(CALLER, "by pressing 1 on a call")
    getattr(database, flag)(CALLER, True)
    post("/voice/transcription", TranscriptionStatus="completed", TranscriptionText="Hi")
    assert not to_customer(texts) and alerts


def test_hidden_number_alerts_without_texting(phone):
    post, texts, alerts = phone
    post("/voice", From="anonymous")
    assert all(t["to"] == OWNER for t in texts) and len(alerts) == 1


def test_owner_call_is_skipped(phone):
    post, texts, alerts = phone
    post("/voice", From=OWNER)
    assert not texts and not alerts


def test_blocked_text_alerts_with_reason(phone):
    post, _, alerts = phone
    post("/sms/status", MessageStatus="delivered", To=CALLER)
    assert not alerts
    post("/sms/status", MessageStatus="undelivered", To=CALLER, ErrorCode="30034")
    assert "30034" in alerts[0][1]


def test_unsigned_requests_are_refused(phone):
    client = TestClient(main.app)
    for path in ("/voice", "/voice/done", "/voice/keys", "/voice/screen", "/voice/accept", "/voice/dialed", "/voice/transcription", "/sms", "/sms/status"):
        assert client.post(path, data={"From": CALLER}).status_code == 403


def test_voicemail_prompt_ends_with_a_user_turn(phone, monkeypatch):
    monkeypatch.undo()
    sent = {}

    class FakeClaude:
        class messages:
            @staticmethod
            def create(**kw):
                sent.update(kw)
                return type("R", (), {"content": []})

    monkeypatch.setattr(ai, "_client", FakeClaude)
    database.add_message(CALLER, "assistant", "Sorry we missed your call!")
    database.set_voicemail(CALLER, "Level 1?")
    ai.generate_reply(CALLER)
    assert sent["messages"][-1]["role"] == "user"
    assert "Level 1?" in sent["system"]


FORM = {"name": "Ann", "email": "ann@example.com", "phone": "", "question": "Dates?"}


def test_contact_form_works_without_agreeing_to_texts(phone):
    _, texts, alerts = phone
    client = TestClient(main.app)
    for number in ("", "(561) 555-0001"):
        assert client.post("/contact", json={**FORM, "phone": number}).json() == {"ok": True}
    assert not to_customer(texts) and not database.may_text(CALLER)
    assert "Dates?" in alerts[0][1] and "Agreed to texts: no" in alerts[1][1]


def test_contact_form_with_consent_sends_one_confirmation(phone):
    _, texts, alerts = phone
    client = TestClient(main.app)
    for _ in range(2):
        client.post("/contact", json={**FORM, "phone": "561-555-0001", "agree_texts": True})
    assert len(to_customer(texts)) == 1 and "STOP" in to_customer(texts)[0]
    assert "Agreed to texts: yes" in alerts[0][1]


def test_contact_form_refuses_bad_input_and_floods(phone, monkeypatch):
    client = TestClient(main.app)
    assert client.post("/contact", json={**FORM, "email": "nope"}).status_code == 422
    assert client.post("/contact", json={**FORM, "agree_texts": True}).status_code == 422
    client.post("/contact", json={**FORM, "website": "spam"})
    assert not phone[2]
    monkeypatch.setattr(config, "CONTACT_DAILY_LIMIT", 0)
    assert client.post("/contact", json=FORM).status_code == 429


@pytest.fixture
def ring_first(phone, monkeypatch):
    monkeypatch.setattr(config, "RING_OWNER_FIRST", True)
    return phone


def test_owner_cell_rings_before_dockline_answers(ring_first):
    post, _, alerts = ring_first
    answer = post("/voice").text
    assert f">{OWNER}</Number>" in answer and f'callerId="{CALLER}"' in answer
    assert "<Record" not in answer and not alerts
    assert 'callerId="+15615550100"' in post("/voice", From="anonymous").text


def test_owner_must_press_a_key_to_be_connected(ring_first):
    post, _, _ = ring_first
    screen = post("/voice/screen", To=OWNER).text
    assert "/voice/accept" in screen and screen.index("</Gather>") < screen.index("<Hangup")
    assert "Hangup" not in post("/voice/accept", To=OWNER, Digits="1").text


def test_answered_call_ends_without_alerts(ring_first):
    post, _, alerts = ring_first
    answer = post("/voice/dialed", DialCallStatus="completed", DialBridged="true").text
    assert "<Record" not in answer and "<Hangup" in answer and not alerts


@pytest.mark.parametrize("status", ["no-answer", "busy", "failed", "completed"])
def test_unanswered_call_goes_to_dockline(ring_first, status):
    post, _, alerts = ring_first  # "completed" but not bridged: the owner's voicemail
    assert "<Record" in post("/voice/dialed", DialCallStatus=status, DialBridged="false").text
    assert "Missed call" in alerts[0][0]


def test_calls_that_would_loop_skip_the_ringing(ring_first):
    post, _, _ = ring_first
    assert "<Dial" not in post("/voice", From=OWNER).text
    assert "<Dial" not in post("/voice", ForwardedFrom=OWNER).text
