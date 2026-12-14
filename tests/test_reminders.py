"""WhatsApp reminders and the waiting list (assistant/reminders.py), with WhatsApp simulated."""

import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.core.store import now_riyadh
from conftest import FakeLLM

ME, ME_WA = "0500000009", "966500000009"      # owner's test phone (CODE_TEST_NUMBERS); demo file 1999999999
OTHER_WA = "966500000777"
SECRET, NUMBER = "s3cret", "123"


@pytest.fixture()
def rem(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_TEST_NUMBERS", ME)
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "r.db", llm=llm)
    wa = app.state.whatsapp
    wa.enabled, wa.phone_number_id, wa.app_secret = True, NUMBER, SECRET
    out = []
    wa.send = out.append
    r = app.state.reminders
    r.reminder_template, r.waitlist_template = "appointment_reminder", "slot_available"
    store = app.state.store
    with store.db() as c:
        me_id = c.execute("SELECT id FROM patients WHERE national_id='1999999999'").fetchone()[0]
    return app, TestClient(app), llm, out, store, me_id


def book(store, patient_id, hours_ahead, specialty="dentistry"):
    when = now_riyadh() + timedelta(hours=hours_ahead)
    with store.db() as c:
        doc = c.execute("SELECT id FROM doctors WHERE specialty=? LIMIT 1", (specialty,)).fetchone()[0]
        while c.execute("SELECT 1 FROM slots WHERE doctor_id=? AND start=?", (doc, when.strftime("%Y-%m-%d %H:%M"))).fetchone():
            when += timedelta(minutes=1)   # the demo already has a slot then (it fills whole hours): take the next free minute
        start = when.strftime("%Y-%m-%d %H:%M")
        sid = c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (?,?,1)", (doc, start)).lastrowid
        aid = c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason) VALUES (?,?, 'booked', 'فحص')", (patient_id, sid)).lastrowid
    return aid, sid


_n = [0]


def tap(client, sender, payload=None, button_reply=None):
    _n[0] += 1
    msg = {"from": sender, "id": f"wamid.r{_n[0]}", "timestamp": "1"}
    msg.update({"type": "button", "button": {"payload": payload, "text": "زر"}} if payload else
               {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": button_reply}})
    body = json.dumps({"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": NUMBER}, "messages": [msg]}}]}]}).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert client.post("/api/whatsapp/webhook", content=body, headers={"x-hub-signature-256": sig}).status_code == 200


def test_reminder_goes_once_to_the_patients_own_phone_with_two_buttons(rem):
    app, client, llm, out, store, me = rem
    aid, _ = book(store, me, 30)
    book(store, 1, 30, "orthopedics")                  # a seed patient with a made-up number: never messaged in demo
    assert app.state.reminders.run_once()["reminders"] == 1
    t = out[-1]
    assert t["to"] == ME_WA and t["template"]["name"] == "appointment_reminder"
    payloads = [c["parameters"][0]["payload"] for c in t["template"]["components"] if c["type"] == "button"]
    assert payloads == [f"rem|{aid}|yes", f"rem|{aid}|no"]
    assert app.state.reminders.run_once()["reminders"] == 0   # once only


def test_no_reminder_too_early_or_too_late(rem):
    app, client, llm, out, store, me = rem
    book(store, me, 60)                                 # too far ahead
    book(store, me, 20)                                 # under 24 h: cancelling is no longer allowed anyway
    assert app.state.reminders.run_once()["reminders"] == 0


def test_confirm_attendance_button(rem):
    app, client, llm, out, store, me = rem
    aid, _ = book(store, me, 30)
    tap(client, ME_WA, f"rem|{aid}|yes")
    with store.db() as c:
        assert c.execute("SELECT confirmed_at FROM appointments WHERE id=?", (aid,)).fetchone()[0]
    assert "تم تأكيد حضورك" in out[-1]["text"]["body"]


def test_cancel_button_shows_the_review_card_and_only_confirm_cancels(rem):
    app, client, llm, out, store, me = rem
    aid, sid = book(store, me, 30)
    tap(client, ME_WA, f"rem|{aid}|no")
    card = next(m for m in reversed(out) if m.get("type") == "interactive")
    with store.db() as c:
        assert c.execute("SELECT status FROM appointments WHERE id=?", (aid,)).fetchone()[0] == "booked"   # not yet
    yes = card["interactive"]["action"]["buttons"][0]["reply"]
    tap(client, ME_WA, button_reply=yes)
    with store.db() as c:
        assert c.execute("SELECT status FROM appointments WHERE id=?", (aid,)).fetchone()[0] == "cancelled"
        assert c.execute("SELECT COUNT(*) FROM freed_slots WHERE slot_id=?", (sid,)).fetchone()[0] == 1


def test_buttons_work_only_from_the_patients_own_phone(rem):
    app, client, llm, out, store, me = rem
    aid, _ = book(store, me, 30)
    tap(client, OTHER_WA, f"rem|{aid}|yes")
    tap(client, OTHER_WA, f"rem|{aid}|no")
    with store.db() as c:
        a = c.execute("SELECT confirmed_at, status FROM appointments WHERE id=?", (aid,)).fetchone()
    assert a["confirmed_at"] is None and a["status"] == "booked"
    assert "رقم الجوال المسجل" in out[-1]["text"]["body"]


def test_a_cancelled_slot_is_offered_to_the_waiting_list_and_taken_with_confirm(rem):
    app, client, llm, out, store, me = rem
    _, freed = book(store, 2, 50)                       # someone else's appointment, later cancelled
    with store.db() as c:
        c.execute("INSERT INTO waitlist(patient_id, specialty, created_at) VALUES (?, 'dentistry', ?)", (me, time.time()))
        c.execute("UPDATE slots SET booked=0 WHERE id=?", (freed,))
        c.execute("UPDATE appointments SET status='cancelled' WHERE slot_id=?", (freed,))
        c.execute("INSERT INTO freed_slots(slot_id, at) VALUES (?,?)", (freed, time.time()))
    assert app.state.reminders.run_once()["offers"] == 1
    offer = out[-1]
    assert offer["template"]["name"] == "slot_available" and offer["to"] == ME_WA
    payload = [c for c in offer["template"]["components"] if c["type"] == "button"][0]["parameters"][0]["payload"]
    tap(client, ME_WA, payload)
    card = next(m for m in reversed(out) if m.get("type") == "interactive")
    tap(client, ME_WA, button_reply=card["interactive"]["action"]["buttons"][0]["reply"])
    with store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (freed,)).fetchone()[0] == 1
        assert c.execute("SELECT patient_id FROM appointments WHERE slot_id=? AND status='booked'", (freed,)).fetchone()[0] == me
        assert c.execute("SELECT status FROM waitlist WHERE patient_id=?", (me,)).fetchone()[0] == "done"


def test_an_offer_not_taken_in_time_expires(rem):
    app, client, llm, out, store, me = rem
    _, freed = book(store, 2, 50)
    with store.db() as c:
        eid = c.execute("INSERT INTO waitlist(patient_id, specialty, created_at, status, offered_slot, offered_at) "
                        "VALUES (?, 'dentistry', ?, 'offered', ?, ?)", (me, time.time(), freed, time.time() - 3 * 3600)).lastrowid
        c.execute("INSERT INTO waitlist_offers(entry_id, slot_id, at) VALUES (?,?,?)", (eid, freed, time.time() - 3 * 3600))
        c.execute("UPDATE slots SET booked=0 WHERE id=?", (freed,))
    app.state.reminders.run_once()
    with store.db() as c:
        assert c.execute("SELECT status FROM waitlist WHERE id=?", (eid,)).fetchone()[0] == "waiting"
    tap(client, ME_WA, f"wl|{eid}|{freed}")             # the old button no longer books anything
    assert "انتهى هذا العرض" in out[-1]["text"]["body"]


def test_join_waitlist_tool_needs_verification_and_ownership(rem):
    app, client, llm, out, store, me = rem
    from conftest import send, start
    cid = start(client)
    llm.call("join_waitlist", patient_id=me, specialty="dentistry").say("تمام.")
    send(client, cid, "حطني في قائمة الانتظار")
    assert "join_waitlist" not in llm.tools_seen[-1]      # not even offered before verification
    with store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 0
