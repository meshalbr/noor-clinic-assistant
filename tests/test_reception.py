"""Reception desk (api/reception.py): the desk and the chat share one calendar and one set of rules."""

import json
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.core.store import now_riyadh
from conftest import FakeLLM, send, start, verify_as

PASSWORD = "Correct-Horse-Battery-9"
NOURA = "1098765432"          # patient 2: one dental appointment, no dermatology
AHMED = 3                     # patient 3: no appointments in the demo
ME = "0500000009"             # the owner's test phone (CODE_TEST_NUMBERS): the waiting list may message it


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_TEST_NUMBERS", ME)
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "d.db", llm=llm)
    client = TestClient(app)
    add_user(app, "rec", "reception")
    return app, client, llm, login(client, "rec")


def add_user(app, username, role):
    from assistant.api.security import hash_password
    with app.state.store.db() as c:
        c.execute("INSERT INTO admins(username, pw_hash, role, created_at) VALUES (?,?,?,0)", (username, hash_password(PASSWORD), role))


def login(client, username):
    r = client.post("/api/staff/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"x-csrf-token": r.json()["csrf"]}


def post(client, h, path, body=None, code=200):
    r = client.post("/api/staff/desk" + path, json=body or {}, headers=h)
    assert r.status_code == code, r.text
    return r.json()


def grid(client, day, doctor=None):
    r = client.get(f"/api/staff/desk/day?day={day}" + (f"&doctor={doctor}" if doctor else ""))
    assert r.status_code == 200, r.text
    return r.json()


def slot(app, sid):
    with app.state.store.db() as c:
        return dict(c.execute("SELECT * FROM slots WHERE id=?", (sid,)).fetchone())


def appointment(app, aid):
    with app.state.store.db() as c:
        return dict(c.execute("SELECT * FROM appointments WHERE id=?", (aid,)).fetchone())


def free_slot(app, specialty, after=None):
    """The first free slot of a specialty after `after` (default: 30 hours from now, outside the cancel window)."""
    after = after or (now_riyadh() + timedelta(hours=30)).strftime("%Y-%m-%d %H:%M")
    with app.state.store.db() as c:
        return c.execute("SELECT s.id, s.start FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.specialty=? AND s.booked=0 "
                         "AND s.start>? ORDER BY s.start LIMIT 1", (specialty, after)).fetchone()


def tool_result(llm, name):
    for msgs in reversed(llm.calls):
        for m in reversed(msgs):
            if m["role"] == "tool" and m.get("name") == name:
                return json.loads(m["content"])
    raise AssertionError(f"no result for {name}")


def chat_slots(client, llm, cid, specialty):
    llm.call("search_slots", specialty=specialty).say("هذي المواعيد المتاحة.")
    send(client, cid, "أبي موعد")
    return [s["slot_id"] for s in tool_result(llm, "search_slots")["slots"]]


def soon(minutes_ahead=60, minute=7):
    """A time ahead of now on an odd minute, so it never meets a demo slot (those are on the hour)."""
    return (now_riyadh() + timedelta(minutes=minutes_ahead)).replace(minute=minute).strftime("%Y-%m-%d %H:%M")


def test_a_slot_booked_by_reception_is_no_longer_offered_in_the_chat(desk):
    app, client, llm, h = desk
    cid = start(client)
    first = chat_slots(client, llm, cid, "dermatology")[0]
    r = post(client, h, "/book", {"patient_id": AHMED, "slot_id": first, "reason": "حكة", "note": "اتصل بالهاتف"})
    assert first not in chat_slots(client, llm, cid, "dermatology")
    a = appointment(app, r["appointment_id"])
    assert a["source"] == "reception" and a["note"] == "اتصل بالهاتف" and slot(app, first)["booked"] == 1
    row = next(s for s in grid(client, slot(app, first)["start"][:10])["slots"] if s["slot_id"] == first)
    assert row["state"] == "booked" and row["patient_id"] == AHMED and row["source"] == "reception"
    post(client, h, "/book", {"patient_id": 4, "slot_id": first}, code=409)   # the same slot twice: refused


def test_block_and_unblock(desk):
    app, client, llm, h = desk
    cid = start(client)
    sid = chat_slots(client, llm, cid, "ophthalmology")[0]
    day = slot(app, sid)["start"][:10]
    post(client, h, f"/slots/{sid}/block")
    assert sid not in chat_slots(client, llm, cid, "ophthalmology")
    assert next(s for s in grid(client, day)["slots"] if s["slot_id"] == sid)["state"] == "blocked"
    post(client, h, f"/slots/{sid}/block", code=409)                          # already closed
    post(client, h, "/book", {"patient_id": AHMED, "slot_id": sid}, code=409)  # nobody books a blocked slot
    post(client, h, f"/slots/{sid}/unblock")
    assert sid in chat_slots(client, llm, cid, "ophthalmology")
    assert next(s for s in grid(client, day)["slots"] if s["slot_id"] == sid)["state"] == "free"
    booked = post(client, h, "/book", {"patient_id": AHMED, "slot_id": sid})
    post(client, h, f"/slots/{sid}/unblock", code=409)                        # a patient's slot is not "unblocked"
    assert appointment(app, booked["appointment_id"])["status"] == "booked"


def test_staff_can_cancel_inside_the_window_and_the_patient_cannot(desk):
    app, client, llm, h = desk
    start_at = (now_riyadh() + timedelta(hours=3)).replace(minute=13).strftime("%Y-%m-%d %H:%M")   # 2 to 3 hours ahead
    aid = post(client, h, "/slots", {"doctor_id": 1, "start": start_at, "patient_id": 2, "arrived": False})["appointment_id"]
    cid = start(client)
    verify_as(client, llm, cid, NOURA)
    llm.call("cancel_appointment", appointment_id=aid).say("ما أقدر ألغيه الحين.")
    out = send(client, cid, "الغ موعد الجلدية")
    assert "error" in tool_result(llm, "cancel_appointment") and not (out.get("ui") or {}).get("action")
    assert appointment(app, aid)["status"] == "booked"
    post(client, h, f"/appointments/{aid}/cancel")
    assert appointment(app, aid)["status"] == "cancelled" and slot(app, appointment(app, aid)["slot_id"])["booked"] == 0


def test_arrived_and_no_show(desk):
    app, client, llm, h = desk
    past = (now_riyadh() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    with app.state.store.db() as c:
        sid = c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (6, ?, 1)", (past,)).lastrowid
        aid = c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason) VALUES (?,?, 'booked', 'فحص')", (AHMED, sid)).lastrowid
    post(client, h, f"/appointments/{aid}/status", {"status": "arrived"})
    row = next(s for s in grid(client, past[:10])["slots"] if s["slot_id"] == sid)
    assert row["status"] == "arrived" and row["state"] == "booked"
    post(client, h, f"/appointments/{aid}/status", {"status": "done"})
    post(client, h, f"/appointments/{aid}/status", {"status": "no_show"})
    assert appointment(app, aid)["status"] == "no_show"
    assert next(s for s in grid(client, past[:10])["slots"] if s["slot_id"] == sid)["no_shows"] == 1
    found = client.get("/api/staff/desk/patients?q=أحمد حسن").json()
    assert found[0]["id"] == AHMED and found[0]["no_shows"] == 1 and found[0]["national_id"] == "7890"
    post(client, h, f"/appointments/{aid}/status", {"status": "lost"}, code=400)
    post(client, h, "/appointments/1/status", {"status": "arrived"}, code=409)   # the demo visit is days ahead
    post(client, h, f"/appointments/{aid}/cancel", code=409)                    # a visit that took place is not cancelled


def test_walk_in_slot(desk):
    app, client, llm, h = desk
    at = soon()
    r = post(client, h, "/slots", {"doctor_id": 6, "start": at, "patient_id": AHMED})
    a = appointment(app, r["appointment_id"])
    assert a["status"] == "arrived" and a["source"] == "reception" and slot(app, r["slot_id"])["start"] == at
    row = next(s for s in grid(client, at[:10], doctor=6)["slots"] if s["slot_id"] == r["slot_id"])
    assert row["patient"] and row["status"] == "arrived"
    post(client, h, "/slots", {"doctor_id": 6, "start": at, "patient_id": 4}, code=409)   # the doctor is taken then
    extra = post(client, h, "/slots", {"doctor_id": 6, "start": soon(120, 37)})           # extra capacity, no patient
    assert slot(app, extra["slot_id"])["booked"] == 0
    past = (now_riyadh() - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
    post(client, h, "/slots", {"doctor_id": 6, "start": past, "patient_id": 4, "arrived": False}, code=400)   # REVIEW-1 P2-5: arrived may start now


def test_freed_slot_reaches_the_waiting_list(desk):
    app, client, llm, h = desk
    wa = app.state.whatsapp
    wa.enabled, wa.phone_number_id, wa.app_secret = True, "123", "s3cret"
    sent = []
    wa.send = sent.append
    app.state.reminders.waitlist_template = "slot_available"
    store = app.state.store
    with store.db() as c:
        me = c.execute("SELECT id FROM patients WHERE national_id='1999999999'").fetchone()[0]
        c.execute("INSERT INTO waitlist(patient_id, specialty, created_at) VALUES (?, 'dentistry', ?)", (me, time.time()))
    s = free_slot(app, "dentistry")
    aid = post(client, h, "/book", {"patient_id": AHMED, "slot_id": s["id"]})["appointment_id"]
    post(client, h, f"/appointments/{aid}/cancel")
    assert app.state.reminders.run_once()["offers"] == 1
    payload = [x for x in sent[-1]["template"]["components"] if x["type"] == "button"][0]["parameters"][0]["payload"]
    assert payload.endswith(f"|{s['id']}")


def test_only_roles_with_desk_and_with_csrf(desk):
    app, client, llm, h = desk
    s = free_slot(app, "dentistry")
    day = s["start"][:10]
    assert client.post(f"/api/staff/desk/slots/{s['id']}/block", json={}).status_code == 403     # no CSRF token
    assert slot(app, s["id"])["booked"] == 0
    assert client.get(f"/api/staff/desk/day?day={day}").status_code == 200
    add_user(app, "hr1", "hr")
    h_hr = login(client, "hr1")
    assert client.get(f"/api/staff/desk/day?day={day}").status_code == 403
    assert client.get("/api/staff/desk/patients?q=نورة").status_code == 403
    assert client.post(f"/api/staff/desk/slots/{s['id']}/block", json={}, headers=h_hr).status_code == 403
    client.post("/api/staff/logout", headers=h_hr)
    assert client.get(f"/api/staff/desk/day?day={day}").status_code == 401
    add_user(app, "boss", "manager")
    post(client, login(client, "boss"), f"/slots/{s['id']}/block")


def test_every_desk_change_is_audited(desk):
    app, client, llm, h = desk
    def events():
        with app.state.store.db() as c:
            return [(r["actor"], r["event"]) for r in c.execute("SELECT actor, event FROM audit WHERE event LIKE 'desk_%' ORDER BY id")]
    s1 = free_slot(app, "dentistry")
    s2 = free_slot(app, "dentistry", s1["start"])
    aid = post(client, h, "/book", {"patient_id": AHMED, "slot_id": s1["id"]})["appointment_id"]
    post(client, h, f"/appointments/{aid}/move", {"new_slot_id": s2["id"]})
    post(client, h, f"/appointments/{aid}/cancel")
    post(client, h, f"/slots/{s1['id']}/block")
    post(client, h, f"/slots/{s1['id']}/unblock")
    w = post(client, h, "/slots", {"doctor_id": 6, "start": soon(), "patient_id": AHMED})
    post(client, h, f"/appointments/{w['appointment_id']}/status", {"status": "booked"})   # "not arrived yet" (any day)
    assert events() == [("rec", e) for e in ("desk_booked", "desk_moved", "desk_cancelled", "desk_blocked", "desk_unblocked",
                                             "desk_walk_in", "desk_status")]
    post(client, h, f"/appointments/{aid}/cancel", code=409)    # refused: nothing changed, nothing written
    assert len(events()) == 7
    assert appointment(app, aid)["slot_id"] == s2["id"]
