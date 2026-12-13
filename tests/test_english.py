"""English for patients who write in English (ai/i18n.py): the model is told, and the code's fixed replies follow."""

import json

from assistant.ai.i18n import language_of
from assistant.ai.safety import HELD_UNGROUNDED
from conftest import send, start, verify_as
from test_whatsapp import ABDULLAH_WA, deliver, text, wa  # noqa: F401  (WhatsApp helpers and fixture)

NOURA = "1098765432"


def test_language_detection():
    assert language_of("Hi, I need a dentist appointment") == "en"
    assert language_of("أبي موعد أسنان") == "ar"
    assert language_of("484820") is None and language_of("👍") is None
    assert language_of("I'd like the appointment on Thursday 2026-12-03 at 20:00 with د. منى الحربي") == "en"


def test_the_model_is_told_to_answer_in_the_patients_language(env):
    app, client, llm = env
    llm.say("Hello! How can I help?")
    send(client, start(client), "Hello, do you have a dentist?")
    assert "English" in llm.calls[-1][0]["content"]


def test_fixed_replies_are_in_english_for_an_english_conversation(env):
    app, client, llm = env
    llm.say("The checkup is 99 SAR").say("The checkup is 99 riyal")          # invented: held, in English
    out = send(client, start(client), "How much is a checkup?")
    assert out["reply"] != HELD_UNGROUNDED and out["reply"].startswith("I can't confirm")


def test_booking_card_and_confirmation_in_english(env):
    app, client, llm = env
    cid = start(client)
    llm.say("Hi!")
    send(client, cid, "Hello, I need help")
    verify_as(client, llm, cid, NOURA)
    with app.state.store.db() as c:
        slot = c.execute("SELECT s.id FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.specialty='orthopedics' AND s.booked=0 "
                         "AND s.start > datetime('now','+2 day') ORDER BY s.start LIMIT 1").fetchone()[0]
    llm.call("book_appointment", patient_id=2, slot_id=slot, reason="knee pain").say("Please press Confirm.")
    out = send(client, cid, "Please book this slot for me")
    assert out["ui"]["action"]["summary"].startswith("Book an orthopedics appointment with")
    done = client.post(f"/api/chat/{cid}/actions/{out['ui']['action']['id']}", json={"accept": True}).json()
    assert done["reply"].startswith("Your appointment is booked ✅") and "Please arrive 15 minutes early" in done["reply"]


def test_wrong_code_message_in_english_and_arabic_conversations_stay_arabic(env):
    app, client, llm = env
    cid = start(client)
    llm.call("start_verification", national_id=NOURA).say("Type the code in the box.")
    send(client, cid, f"My ID is {NOURA}, I want my appointments")
    assert client.post(f"/api/chat/{cid}/verify", json={"code": "000000"}).json()["message"].startswith("Wrong code.")
    cid2 = start(client)
    llm.call("start_verification", national_id=NOURA).say("اكتب الرمز.")
    send(client, cid2, f"هويتي {NOURA}")
    assert client.post(f"/api/chat/{cid2}/verify", json={"code": "000000"}).json()["message"].startswith("الرمز غير صحيح")


def test_switching_back_to_arabic(env):
    app, client, llm = env
    cid = start(client)
    llm.say("Hi").say("هلا").say("ما أقدر").say("ما أقدر")
    send(client, cid, "Hello there")
    send(client, cid, "طيب أبي أكمل بالعربي")
    with app.state.store.db() as c:
        assert c.execute("SELECT lang FROM conversations WHERE id=?", (cid,)).fetchone()[0] == "ar"


def test_whatsapp_in_english_and_a_slot_tap_keeps_the_language(wa):
    app, client, llm, w, sent = wa
    llm.call("search_slots", specialty="dentistry").say("Here are the times.")
    deliver(client, ABDULLAH_WA, text("Hi, I need a dentist please"))
    assert sent[0]["text"]["body"].startswith("🤖 This is")
    lst = next(m for m in sent if m.get("type") == "interactive")
    assert lst["interactive"]["action"]["button"] == "Available times"
    row = lst["interactive"]["action"]["sections"][0]["rows"][0]
    llm.say("Great, I need your ID number.")
    deliver(client, ABDULLAH_WA, {"type": "interactive", "interactive": {"type": "list_reply", "list_reply": {"id": row["id"], "title": row["title"]}}})
    assert llm.calls[-1][-1]["content"].startswith("I'd like the appointment on")
    assert f"slot_id {row['id'].split('|')[1]} " in llm.calls[-1][-2]["content"]   # the exact slot, in a note
    with app.state.store.db() as c:
        assert c.execute("SELECT lang FROM conversations WHERE channel='whatsapp'").fetchone()[0] == "en"


def test_a_long_english_answer_is_not_mistaken_for_garbage_and_the_model_is_told_each_turn(env):
    """Seen live: the model answered an English message in Arabic; and the garbled-reply check would have thrown away
    any English answer longer than a line (it treated 'mostly Latin letters' as garbage)."""
    app, client, llm = env
    long_en = ("Welcome! We have two dentists, and you can pick any time that suits you from the cards on your screen. "
               "Tell me which day works best and I will help you book it.")
    llm.say(long_en)
    out = send(client, start(client), "Hi, I need a dentist appointment please")
    assert out["reply"] == long_en
    assert "Your reply MUST be in English" in json.dumps(llm.calls[-1], ensure_ascii=False)


def test_arabic_conversations_still_catch_english_garbage(env):
    app, client, llm = env
    junk = "Oops sorry something went wrong with the reply, please try again later or contact support thanks"
    llm.say(junk).say(junk)
    out = send(client, start(client), "أبي أعرف الدوام")
    assert out["reply"] != junk
