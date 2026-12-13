"""Instagram and Messenger DMs (channels/meta_dm.py), with Meta simulated."""

import hashlib
import hmac
import json

import pytest

SECRET, PAGE, IG = "meta-secret", "PAGE1", "IG1"
ABDULLAH = "1012345678"


@pytest.fixture()
def dm(env):
    app, client, llm = env
    m = app.state.meta
    m.ids, m.app_secret = {PAGE: "messenger", IG: "instagram"}, SECRET
    out = []
    m.send = lambda channel, account, recipient, message: out.append((channel, account, recipient, message))
    return app, client, llm, m, out


_n = [0]


def deliver(client, obj, account, sender, message=None, postback=None, secret=SECRET, mid=None):
    _n[0] += 1
    ev = {"sender": {"id": sender}, "recipient": {"id": account}, "timestamp": _n[0]}
    if message is not None:
        ev["message"] = {"mid": mid or f"m.{_n[0]}", **message}
    if postback is not None:
        ev["postback"] = {"mid": mid or f"p.{_n[0]}", **postback}
    body = json.dumps({"object": obj, "entry": [{"id": account, "time": 1, "messaging": [ev]}]}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/api/meta/webhook", content=body, headers={"x-hub-signature-256": sig})


def test_unsigned_messages_are_refused(dm):
    app, client, llm, m, out = dm
    assert deliver(client, "page", PAGE, "u1", {"text": "هلا"}, secret="wrong").status_code == 401
    assert out == [] and llm.calls == []


def test_messenger_and_instagram_answer_with_the_ai_disclosure(dm):
    app, client, llm, m, out = dm
    llm.say("هلا والله").say("هلا فيك")
    deliver(client, "page", PAGE, "u1", {"text": "السلام عليكم"})
    deliver(client, "instagram", IG, "ig7", {"text": "السلام عليكم"})
    assert [(c, a, r) for c, a, r, _ in out] == [("messenger", PAGE, "u1"), ("instagram", IG, "ig7")]
    assert all("المساعد الذكي" in msg["text"] for *_, msg in out)


def test_echoes_other_pages_and_duplicates_are_ignored(dm):
    app, client, llm, m, out = dm
    llm.say("هلا")
    deliver(client, "page", PAGE, "u1", {"text": "هلا", "is_echo": True})
    deliver(client, "page", "SOMEONE_ELSE", "u1", {"text": "هلا"})
    deliver(client, "page", PAGE, "u1", {"text": "هلا"}, mid="same")
    deliver(client, "page", PAGE, "u1", {"text": "هلا"}, mid="same")
    assert len(llm.calls) == 1 and len(out) == 1


def test_slots_become_quick_replies_within_meta_limits_and_a_tap_books_like_the_web(dm):
    app, client, llm, m, out = dm
    llm.call("search_slots", specialty="dentistry").say("هذي المواعيد.")
    deliver(client, "page", PAGE, "u1", {"text": "أبي موعد أسنان"})
    qr = out[-1][3]["quick_replies"]
    assert 1 <= len(qr) <= 13 and all(len(q["title"]) <= 20 for q in qr)
    llm.say("تمام، أحتاج رقم هويتك.")
    deliver(client, "page", PAGE, "u1", {"text": qr[0]["title"], "quick_reply": {"payload": qr[0]["payload"]}})
    slot_id = qr[0]["payload"].split("|")[1]                          # the tap carries the slot itself
    assert llm.calls[-1][-1]["content"].startswith("أبي موعد ")
    assert f"slot_id {slot_id} " in json.dumps(llm.calls[-1][-2], ensure_ascii=False)


def test_identity_needs_the_code_and_the_model_never_sees_it(dm):
    app, client, llm, m, out = dm
    llm.call("start_verification", national_id=ABDULLAH).say("اكتب الرمز اللي وصلك.")
    deliver(client, "instagram", IG, "ig9", {"text": f"هويتي {ABDULLAH}"})
    text = out[-1][3]["text"]
    code = text.split("الرمز هو ")[1].strip()[:6]
    llm.say("أهلًا عبدالله.")
    deliver(client, "instagram", IG, "ig9", {"text": f"الرمز {code}"})
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations WHERE channel='instagram'").fetchone()[0] == 1
    assert code not in json.dumps(llm.calls, ensure_ascii=False)


def test_confirm_quick_reply_from_another_sender_changes_nothing(dm):
    app, client, llm, m, out = dm
    llm.call("start_verification", national_id=ABDULLAH).say("اكتب الرمز.")
    deliver(client, "page", PAGE, "u1", {"text": f"هويتي {ABDULLAH}"})
    code = out[-1][3]["text"].split("الرمز هو ")[1].strip()[:6]
    llm.say("تم.")
    deliver(client, "page", PAGE, "u1", {"text": code})
    with app.state.store.db() as c:
        slot = c.execute("SELECT s.id FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.specialty='orthopedics' AND s.booked=0 "
                         "AND s.start > datetime('now','+2 day') ORDER BY s.start LIMIT 1").fetchone()[0]
    llm.call("book_appointment", patient_id=1, slot_id=slot, reason="ألم").say("اضغط تأكيد.")
    deliver(client, "page", PAGE, "u1", {"text": "احجز"})
    yes = [q for q in out[-1][3]["quick_replies"] if q["title"] == "تأكيد"][0]
    deliver(client, "page", PAGE, "intruder", {"text": "تأكيد", "quick_reply": {"payload": yes["payload"]}})
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 0
    deliver(client, "page", PAGE, "u1", {"text": "تأكيد", "quick_reply": {"payload": yes["payload"]}})
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 1


def test_voice_messages_are_heard(dm):
    app, client, llm, m, out = dm
    m.http.get = lambda url: type("R", (), {"status_code": 200, "content": b"audio", "headers": {"content-type": "audio/mp4"}})()
    m.transcribe = lambda audio, mime: "بكم الكشف"
    llm.say("الكشف 250 ريال.")
    deliver(client, "page", PAGE, "u1", {"attachments": [{"type": "audio", "payload": {"url": "https://cdn.example.com/a.mp4"}}]})
    assert "🎤 سمعت: «بكم الكشف»" in out[-1][3]["text"] and llm.calls[-1][-1]["content"] == "بكم الكشف"
