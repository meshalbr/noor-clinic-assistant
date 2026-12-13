"""WhatsApp channel: Meta's webhook simulated end to end (signed deliveries in, captured Cloud API messages out)."""

import hashlib
import hmac
import json

import pytest

from conftest import FakeLLM  # noqa: F401  (fixture types)

SECRET = "test-app-secret"
NUMBER_ID = "1234567890"
ABDULLAH, ABDULLAH_WA = "1012345678", "966551234567"      # demo patient 1, phone 0551234567 on the file
STRANGER_WA = "966500000001"                               # not the phone of any file


@pytest.fixture()
def wa(env):
    app, client, llm = env
    w = app.state.whatsapp
    w.enabled, w.phone_number_id, w.app_secret, w.verify_token = True, NUMBER_ID, SECRET, "hello-token"
    sent = []
    w.send = sent.append
    return app, client, llm, w, sent


_n = [0]


def deliver(client, sender, msg: dict, *, secret=SECRET, number=NUMBER_ID, msg_id=None):
    _n[0] += 1
    msg = {"from": sender, "id": msg_id or f"wamid.{_n[0]}", "timestamp": "1796300000", **msg}
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "x", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": number}, "messages": [msg]}}]}]}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/api/whatsapp/webhook", content=body, headers={"x-hub-signature-256": sig, "content-type": "application/json"})


def text(t):
    return {"type": "text", "text": {"body": t}}


def bodies(sent):
    return [m.get("text", {}).get("body") or m.get("interactive", {}).get("body", {}).get("text") for m in sent]


def test_unsigned_or_forged_deliveries_are_ignored(wa):
    """Without Meta's signature anyone could post 'a message from patient X's number'."""
    app, client, llm, w, sent = wa
    assert deliver(client, ABDULLAH_WA, text("هلا"), secret="wrong").status_code == 401
    r = client.post("/api/whatsapp/webhook", content=b"{}", headers={"content-type": "application/json"})
    assert r.status_code == 401
    assert sent == [] and llm.calls == []


def test_no_app_secret_means_nothing_is_accepted(wa):
    app, client, llm, w, sent = wa
    w.app_secret = ""
    assert deliver(client, ABDULLAH_WA, text("هلا"), secret="").status_code == 401


def test_handshake_needs_the_verify_token(wa):
    app, client, llm, w, sent = wa
    ok = client.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "hello-token", "hub.challenge": "42"})
    assert ok.status_code == 200 and ok.text == "42"
    assert client.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "guess", "hub.challenge": "42"}).status_code == 403


def test_reply_starts_with_the_ai_disclosure_and_duplicates_are_answered_once(wa):
    app, client, llm, w, sent = wa
    llm.say("هلا والله، كيف أقدر أخدمك؟")
    assert deliver(client, STRANGER_WA, text("السلام عليكم"), msg_id="wamid.same").status_code == 200
    assert deliver(client, STRANGER_WA, text("السلام عليكم"), msg_id="wamid.same").status_code == 200   # Meta retried
    assert len(llm.calls) == 1 and len(sent) == 1
    assert sent[0]["to"] == STRANGER_WA and "المساعد الذكي" in sent[0]["text"]["body"] and "997" in sent[0]["text"]["body"]
    llm.say("تمام")
    deliver(client, STRANGER_WA, text("شكرًا"))
    assert "المساعد الذكي" not in sent[-1]["text"]["body"]          # only the first reply carries the disclosure


def test_other_numbers_payloads_are_ignored(wa):
    app, client, llm, w, sent = wa
    deliver(client, STRANGER_WA, text("هلا"), number="999")
    assert sent == [] and llm.calls == []


def test_slots_become_a_list_within_whatsapp_limits_and_a_tap_books_like_the_web(wa):
    app, client, llm, w, sent = wa
    llm.call("search_slots", specialty="dentistry").say("هذي المواعيد المتاحة.")
    deliver(client, STRANGER_WA, text("أبي موعد أسنان"))
    lists = [m for m in sent if m.get("type") == "interactive" and m["interactive"]["type"] == "list"]
    assert len(lists) == 1
    rows = lists[0]["interactive"]["action"]["sections"][0]["rows"]
    assert 1 <= len(rows) <= 10
    assert all(len(r["title"]) <= 24 and len(r["description"]) <= 72 and len(r["id"]) <= 200 for r in rows)
    assert len(lists[0]["interactive"]["action"]["button"]) <= 20
    llm.say("تمام، عشان أحجز أحتاج رقم هويتك.")
    deliver(client, STRANGER_WA, {"type": "interactive", "interactive": {"type": "list_reply", "list_reply": {"id": rows[0]["id"], "title": rows[0]["title"]}}})
    slot_id = rows[0]["id"].split("|")[1]                           # the tap carries the slot itself
    assert llm.calls[-1][-1]["content"].startswith("أبي موعد ")       # the same message the web chat sends on a tap
    assert f"slot_id {slot_id} " in json.dumps(llm.calls[-1][-2], ensure_ascii=False)


def test_writing_from_the_registered_phone_verifies_without_a_code(wa):
    app, client, llm, w, sent = wa
    llm.call("start_verification", national_id=ABDULLAH).say("تم التحقق يا عبدالله، وش تحتاج؟")
    deliver(client, ABDULLAH_WA, text(f"رقم هويتي {ABDULLAH}"))
    with app.state.store.db() as c:
        conv = c.execute("SELECT verified_patient_id, otp_hash, channel FROM conversations WHERE channel='whatsapp'").fetchone()
        events = [r[0] for r in c.execute("SELECT event FROM audit")]
    assert conv["verified_patient_id"] == 1 and conv["otp_hash"] is None and conv["channel"] == "whatsapp"
    assert "verified_by_channel_phone" in events and "otp_sent" not in events
    assert not any("رمز" in (b or "") and "6 أرقام" in (b or "") for b in bodies(sent))


def test_from_another_number_the_code_is_needed_and_the_model_never_sees_it(wa):
    app, client, llm, w, sent = wa
    llm.call("start_verification", national_id=ABDULLAH).say("اكتب الرمز اللي وصلك.")
    deliver(client, STRANGER_WA, text(f"أنا عبدالله ورقم هويتي {ABDULLAH}"))
    code_msg = next(b for b in bodies(sent) if b and "نسخة تجريبية" in b)
    code = code_msg.split("الرمز هو ")[1].strip()
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations").fetchone()[0] is None
    arabic = code.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))   # typed on an Arabic keyboard
    llm.say("أهلًا عبدالله، كيف أخدمك؟")
    deliver(client, STRANGER_WA, text(arabic))
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations").fetchone()[0] == 1
    assert any((b or "").startswith("✅ تم التحقق") for b in bodies(sent))
    seen = json.dumps(llm.calls, ensure_ascii=False)
    assert code not in seen and arabic not in seen                    # the code never reached the model


def test_wrong_code_counts_as_an_attempt_and_is_not_sent_to_the_model(wa):
    app, client, llm, w, sent = wa
    llm.call("start_verification", national_id=ABDULLAH).say("اكتب الرمز.")
    deliver(client, STRANGER_WA, text(f"هويتي {ABDULLAH}"))
    calls = len(llm.calls)
    deliver(client, STRANGER_WA, text("000000"))
    assert len(llm.calls) == calls and "غير صحيح" in sent[-1]["text"]["body"]


def test_confirm_buttons_change_data_and_a_forged_button_from_another_chat_does_not(wa):
    app, client, llm, w, sent = wa
    with app.state.store.db() as c:
        slot = c.execute("SELECT s.id FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.specialty='orthopedics' "
                         "AND s.booked=0 AND s.start > datetime('now','+2 day') ORDER BY s.start LIMIT 1").fetchone()[0]
    llm.call("start_verification", national_id=ABDULLAH).say("تم التحقق.")
    deliver(client, ABDULLAH_WA, text(f"هويتي {ABDULLAH}"))
    llm.call("book_appointment", patient_id=1, slot_id=slot, reason="ألم في الركبة").say("اضغط تأكيد.")
    deliver(client, ABDULLAH_WA, text("احجز لي هذا الموعد"))
    buttons = next(m for m in sent if m.get("type") == "interactive" and m["interactive"]["type"] == "button")
    yes = buttons["interactive"]["action"]["buttons"][0]["reply"]
    assert yes["title"] == "تأكيد" and all(len(b["reply"]["title"]) <= 20 for b in buttons["interactive"]["action"]["buttons"])
    # someone else replays the button id from their own chat: refused
    deliver(client, STRANGER_WA, {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": yes}})
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 0
    deliver(client, ABDULLAH_WA, {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": yes}})
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 1
    assert sent[-1]["text"]["body"].startswith("تم حجز موعدك ✅") and sent[-1]["text"]["body"].count("✅") == 1


def test_photos_get_a_polite_answer_without_the_model(wa):
    app, client, llm, w, sent = wa
    deliver(client, STRANGER_WA, {"type": "image", "image": {"id": "media1"}})
    assert llm.calls == [] and "المكتوبة" in sent[-1]["text"]["body"]


def test_a_voice_note_is_heard_and_answered_like_a_typed_message(wa):
    app, client, llm, w, sent = wa
    got = {}
    w.download = lambda media_id: (got.setdefault("id", media_id), (b"OggS...", "audio/ogg; codecs=opus"))[1]
    w.transcribe = lambda audio, mime: "أبي موعد أسنان بكرة"
    llm.say("أبشر، هذي المواعيد.")
    deliver(client, STRANGER_WA, {"type": "audio", "audio": {"id": "media-7", "mime_type": "audio/ogg; codecs=opus", "voice": True}})
    assert got["id"] == "media-7"
    assert llm.calls[-1][-1]["content"] == "أبي موعد أسنان بكرة"          # the model got the words, as if typed
    body = sent[-1]["text"]["body"]
    assert "🎤 سمعت: «أبي موعد أسنان بكرة»" in body and "أبشر" in body   # the patient sees what was understood


def test_a_voice_note_that_cannot_be_heard_asks_to_type_without_the_model(wa):
    app, client, llm, w, sent = wa
    w.download = lambda media_id: (b"x", "audio/ogg")
    w.transcribe = lambda audio, mime: None
    deliver(client, STRANGER_WA, {"type": "audio", "audio": {"id": "m"}})
    assert llm.calls == [] and "تكتب" in sent[-1]["text"]["body"]


def test_a_spoken_code_is_checked_by_the_server_not_the_model(wa):
    app, client, llm, w, sent = wa
    llm.call("start_verification", national_id=ABDULLAH).say("اكتب الرمز.")
    deliver(client, STRANGER_WA, text(f"هويتي {ABDULLAH}"))
    code = next(b for b in bodies(sent) if b and "نسخة تجريبية" in b).split("الرمز هو ")[1].strip()
    w.download = lambda media_id: (b"x", "audio/ogg")
    w.transcribe = lambda audio, mime: " ".join(code)               # «٤ ٨ ٤ ...» said digit by digit
    llm.say("أهلًا عبدالله.")
    deliver(client, STRANGER_WA, {"type": "audio", "audio": {"id": "m2"}})
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations").fetchone()[0] == 1
    assert code not in json.dumps(llm.calls, ensure_ascii=False)


def test_sender_number_is_never_stored_in_clear(wa):
    app, client, llm, w, sent = wa
    llm.say("هلا")
    deliver(client, STRANGER_WA, text("هلا"))
    with app.state.store.db() as c:
        dump = "\n".join(str(tuple(r)) for t in ("conversations", "channel_links", "messages", "audit") for r in c.execute(f"SELECT * FROM {t}"))
    assert STRANGER_WA not in dump and STRANGER_WA[3:] not in dump


def test_webhook_only_server_exposes_nothing_else(tmp_path, monkeypatch):
    """The server behind the internet tunnel: the WhatsApp webhook exists, the chat, dashboard and API do not."""
    from fastapi.testclient import TestClient
    from assistant.api.app import create_app
    monkeypatch.setenv("CLINIC_ROUTES", "channels")
    c = TestClient(create_app(db_path=tmp_path / "w.db", llm=FakeLLM()))
    assert c.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x"}).status_code == 403
    for path in ("/", "/embed", "/admin", "/api/config", "/api/staff/me", "/static/chat.js", "/api/health"):
        assert c.get(path).status_code == 404, path
    assert c.post("/api/chat").status_code == 404
    assert c.post("/api/staff/login", json={"username": "owner", "password": "x"}).status_code == 404


def test_code_recognition_covers_how_people_type_and_say_it():
    from assistant.channels.whatsapp import only_code
    for said in ("484820", "٤٨٤٨٢٠", "4 8 4 8 2 0", "4-8-4-8-2-0", "الرمز 484820", "رمزي هو 484820",
                 "أربعة ثمانية أربعة ثمانية اثنين صفر"):
        assert only_code(said) == "484820", said
    for not_code in ("1012345678", "رقمي 484820", "أبي موعد الساعة 1630", "12", ""):
        assert only_code(not_code) is None, not_code
