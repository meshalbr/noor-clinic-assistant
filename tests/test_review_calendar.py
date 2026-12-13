"""REVIEW-1 package B: calendar and booking integrity. A slot on a closed day (clinic, branch or doctor closure, Eid,
leave) is never offered, booked, reopened by a cancel, offered by the waiting list or reminded about; staff still see
and handle those visits (P0-2, P1-6). Desk rules for staff (P2-5), the must-move list on the desk (P2-6), a moved
visit's confirmation (P2-7), one no-show count (P2-8), and my_appointments (P2-11)."""

import dataclasses
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.clinic_setup import top_up_slots
from assistant.clinic_tools import calendar, calendar_changes
from assistant.clinic_tools.tools import (Book, NoArgs, Reschedule, SearchSlots, ToolError, check_book,
                                          execute_reschedule, my_appointments, search_slots)
from assistant.clinic_tools.search import tapped_slot
from assistant.core.store import now_riyadh
from conftest import FakeLLM, start
from test_calendar import work_day
from test_reception import add_user, appointment, grid, login, post, slot

ME = "0500000009"            # the owner's test phone (CODE_TEST_NUMBERS): demo mode may message it
DERM = 1                     # demo doctor 1: dermatology, no weekly schedule


@pytest.fixture()
def clinic(tmp_path, monkeypatch):
    """The demo clinic with WhatsApp simulated (reminders and offers land in `sent`) and a reception login."""
    monkeypatch.setenv("CODE_TEST_NUMBERS", ME)
    app = create_app(db_path=tmp_path / "c.db", llm=FakeLLM())
    client = TestClient(app)
    wa = app.state.whatsapp
    wa.enabled, wa.phone_number_id, wa.app_secret = True, "123", "s3cret"
    sent = []
    wa.send = sent.append
    r = app.state.reminders
    r.reminder_template, r.waitlist_template = "appointment_reminder", "slot_available"
    r.quiet = None                                     # the test must not depend on the hour it runs at
    add_user(app, "rec", "reception")
    h = login(client, "rec")
    with app.state.store.db() as c:
        me = c.execute("SELECT id FROM patients WHERE national_id='1999999999'").fetchone()[0]
    return app, client, h, sent, me


def close(app, day, scope="clinic", ref=None, reason="اليوم الوطني"):
    return calendar_changes.add_closure(app.state.store, {"date_from": day.isoformat(), "date_to": day.isoformat(),
                                                           "scope": scope, "ref": ref, "reason": reason}, "test")


def free_on(app, doctor_id, day):
    with app.state.store.db() as c:
        return c.execute("SELECT id, start FROM slots WHERE doctor_id=? AND booked=0 AND substr(start,1,10)=? ORDER BY start",
                         (doctor_id, day.isoformat())).fetchall()


def wait_for(app, patient_id, specialty="dermatology"):
    with app.state.store.db() as c:
        c.execute("INSERT INTO waitlist(patient_id, specialty, created_at) VALUES (?,?,?)", (patient_id, specialty, time.time()))


def patient_ctx(app, client, patient_id):
    bot = app.state.bot
    ctx = bot._ctx(bot._load(start(client)))
    return dataclasses.replace(ctx, verified_patient_id=patient_id, allowed_ids=[patient_id])


def offers(sent):
    return [m for m in sent if m.get("type") == "template" and m["template"]["name"] == "slot_available"]


# ------------------------------------------------------------------------------------------------ P0-2
def test_a_cancel_on_a_closed_day_never_puts_the_slot_back_on_sale(clinic):
    app, client, h, sent, me = clinic
    day = work_day(3)
    sid = free_on(app, DERM, day)[0]["id"]
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": sid})["appointment_id"]
    close(app, day)
    wait_for(app, me)
    post(client, h, f"/appointments/{aid}/cancel")                        # reception phoned the patient and cancelled
    assert appointment(app, aid)["status"] == "cancelled" and slot(app, sid)["booked"] == 1
    ctx = patient_ctx(app, client, 2)
    assert search_slots(ctx, SearchSlots(specialty="dermatology", date=day.isoformat()))["slots"] == []
    assert tapped_slot(ctx, sid) is None
    with pytest.raises(ToolError):                                       # taken: never bookable
        check_book(ctx, Book(patient_id=2, slot_id=sid, reason="x"))
    assert app.state.reminders.offer_freed_slots() == 0 and not offers(sent)
    top_up_slots(app.state.store)                                        # the daily top-up keeps it closed
    assert slot(app, sid)["booked"] == 1
    post(client, h, "/book", {"patient_id": 4, "slot_id": sid}, code=409)
    with app.state.store.db() as c:                                     # the day opens again: the slot is back
        cid = c.execute("SELECT id FROM closures").fetchone()[0]
    calendar_changes.delete_closure(app.state.store, cid, "test")
    assert slot(app, sid)["booked"] == 0
    assert sid in [s["slot_id"] for s in search_slots(ctx, SearchSlots(specialty="dermatology", date=day.isoformat()))["slots"]]


def test_a_move_off_a_doctors_leave_does_not_reopen_the_old_slot(clinic):
    app, client, h, sent, me = clinic
    day, later = work_day(3), work_day(5)
    old = free_on(app, DERM, day)[0]["id"]
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": old})["appointment_id"]
    close(app, day, scope="doctor", ref=str(DERM), reason="إجازة الطبيب")
    wait_for(app, me)
    new = free_on(app, DERM, later)[0]["id"]
    post(client, h, f"/appointments/{aid}/move", {"new_slot_id": new})
    assert appointment(app, aid)["slot_id"] == new and slot(app, old)["booked"] == 1
    assert app.state.reminders.offer_freed_slots() == 0
    assert aid not in [m["appointment_id"] for m in calendar.affected_appointments(app.state.store)]   # moved: off the staff list


def test_a_slot_that_leaked_free_on_a_closed_day_is_never_offered_and_the_top_up_closes_it(clinic):
    """Data from before release_slot: a closed-day slot with booked=0 and queued for the waiting list."""
    app, client, h, sent, me = clinic
    day = work_day(3)
    sid = free_on(app, DERM, day)[0]["id"]
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": sid})["appointment_id"]
    close(app, day)
    with app.state.store.db() as c:
        c.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (aid,))
        c.execute("UPDATE slots SET booked=0 WHERE id=?", (sid,))
        c.execute("INSERT INTO freed_slots(slot_id, at) VALUES (?,?)", (sid, time.time()))
    wait_for(app, me)
    ctx = patient_ctx(app, client, 2)
    assert search_slots(ctx, SearchSlots(specialty="dermatology", date=day.isoformat()))["slots"] == []
    assert tapped_slot(ctx, sid) is None
    with pytest.raises(ToolError) as e:
        check_book(ctx, Book(patient_id=2, slot_id=sid, reason="x"))
    assert e.value.code == "slot_closed"
    post(client, h, "/book", {"patient_id": 4, "slot_id": sid}, code=409)   # staff too, unless they force it
    assert app.state.reminders.offer_freed_slots() == 0 and not offers(sent)
    with app.state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM freed_slots WHERE slot_id=?", (sid,)).fetchone()[0] == 0
    top_up_slots(app.state.store)
    assert slot(app, sid)["booked"] == 1


def test_the_desk_cannot_reopen_or_add_a_slot_on_a_closed_day_without_force(clinic):
    app, client, h, sent, me = clinic
    day = work_day(3)
    sid = free_on(app, DERM, day)[0]["id"]
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": sid})["appointment_id"]
    close(app, day, reason="عيد")
    post(client, h, f"/appointments/{aid}/cancel")
    r = client.post(f"/api/staff/desk/slots/{sid}/unblock", json={}, headers=h)
    assert r.status_code == 409 and "عيد" in r.json()["detail"] and slot(app, sid)["booked"] == 1
    at = f"{day.isoformat()} 10:07"
    r = client.post("/api/staff/desk/slots", json={"doctor_id": DERM, "start": at}, headers=h)
    assert r.status_code == 409 and "تتجاوز" in r.json()["detail"]
    with app.state.store.db() as c:
        assert not c.execute("SELECT 1 FROM slots WHERE doctor_id=? AND start=?", (DERM, at)).fetchone()
    walk = {"doctor_id": DERM, "start": at, "patient_id": 4, "arrived": False}
    post(client, h, "/slots", walk, code=409)
    # the doctor sees this patient anyway: staff force it, and it is not a visit that must move
    r = post(client, h, "/slots", {**walk, "force": True})
    assert appointment(app, r["appointment_id"])["status"] == "booked"
    assert r["appointment_id"] not in [m["appointment_id"] for m in calendar.affected_appointments(app.state.store)]
    ctx = patient_ctx(app, client, 2)
    assert search_slots(ctx, SearchSlots(specialty="dermatology", date=day.isoformat()))["slots"] == []
    # forced onto a calendar-blocked slot: it is reused for that one visit
    r = post(client, h, "/slots", {"doctor_id": DERM, "start": slot(app, sid)["start"], "patient_id": 2, "arrived": False,
                                    "force": True})
    assert r["slot_id"] == sid


def test_the_desk_grid_shows_the_closed_doctor_and_their_visits(clinic):
    app, client, h, sent, me = clinic
    day = work_day(3)
    sid = free_on(app, DERM, day)[0]["id"]
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": sid})["appointment_id"]
    close(app, day, scope="doctor", ref=str(DERM), reason="إجازة")
    g = grid(client, day.isoformat())
    docs = {d["id"]: d for d in g["doctors"]}
    assert docs[DERM]["closed"] == "إجازة" and docs[2]["closed"] is None
    assert any(s["appointment_id"] == aid for s in g["slots"])           # staff still see and handle it


# ------------------------------------------------------------------------------------------------ P1-6
def test_no_reminder_for_a_visit_on_a_closed_day_until_staff_keep_it(clinic):
    app, client, h, sent, me = clinic
    store = app.state.store
    at = (now_riyadh() + timedelta(hours=30)).replace(minute=11)
    with store.db() as c:
        sid = c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (?,?,1)", (DERM, at.strftime("%Y-%m-%d %H:%M"))).lastrowid
        aid = c.execute("INSERT INTO appointments(patient_id, slot_id, status) VALUES (?,?, 'booked')", (me, sid)).lastrowid
    close(app, at.date(), scope="doctor", ref=str(DERM), reason="إجازة")
    rem = app.state.reminders
    assert rem.send_reminders() == 0 and not [m for m in sent if m.get("type") == "template"]
    assert [m["appointment_id"] for m in calendar.affected_appointments(store)] == [aid]
    calendar.keep(store, aid, "manager")                                 # the doctor sees them anyway
    assert rem.send_reminders() == 1


# ------------------------------------------------------------------------------------------------ P2-5
def test_staff_are_stopped_by_a_same_time_visit_and_an_inactive_file_unless_they_force(clinic):
    app, client, h, sent, me = clinic
    day = work_day(4)
    a, b = free_on(app, DERM, day)[0], None
    with app.state.store.db() as c:                                      # another doctor at the same minute
        b = c.execute("SELECT id FROM slots WHERE doctor_id!=? AND start=? AND booked=0", (DERM, a["start"])).fetchone()
        if b is None:
            b = (c.execute("INSERT INTO slots(doctor_id, start) VALUES (2, ?)", (a["start"],)).lastrowid,)
    post(client, h, "/book", {"patient_id": 3, "slot_id": a["id"]})
    r = client.post("/api/staff/desk/book", json={"patient_id": 3, "slot_id": b[0]}, headers=h)
    assert r.status_code == 409 and "نفس الوقت" in r.json()["detail"] and "تتجاوز" in r.json()["detail"]
    post(client, h, "/book", {"patient_id": 3, "slot_id": b[0], "force": True})
    with app.state.store.db() as c:
        c.execute("UPDATE patients SET status='inactive' WHERE id=4")
    other = free_on(app, DERM, day)[0]["id"]
    r = client.post("/api/staff/desk/book", json={"patient_id": 4, "slot_id": other}, headers=h)
    assert r.status_code == 409 and "موقوف" in r.json()["detail"]
    post(client, h, "/book", {"patient_id": 4, "slot_id": other, "force": True})


def test_a_walk_in_who_is_already_here_may_start_now(clinic):
    app, client, h, sent, me = clinic
    now = (now_riyadh() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
    r = post(client, h, "/slots", {"doctor_id": 6, "start": now, "patient_id": 4})
    assert appointment(app, r["appointment_id"])["status"] == "arrived"
    long_ago = (now_riyadh() - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
    post(client, h, "/slots", {"doctor_id": 6, "start": long_ago, "patient_id": 3}, code=400)
    earlier = (now_riyadh() - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M")
    post(client, h, "/slots", {"doctor_id": 6, "start": earlier, "patient_id": 3, "arrived": False}, code=400)
    post(client, h, "/slots", {"doctor_id": 6, "start": earlier}, code=400)   # an empty slot: from now on


# ------------------------------------------------------------------------------------------------ P2-6
def test_reception_reads_the_must_move_list_on_the_desk(clinic):
    app, client, h, sent, me = clinic
    day = work_day(3)
    sid = free_on(app, DERM, day)[0]["id"]
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": sid})["appointment_id"]
    assert client.get("/api/staff/desk/must-move").json() == []
    close(app, day, reason="عيد الأضحى")
    rows = client.get("/api/staff/desk/must-move").json()
    mine = [r for r in rows if r["appointment_id"] == aid]                # (a demo visit may fall on that day too)
    assert mine and "عيد الأضحى" in mine[0]["why"] and mine[0]["phone"]
    assert client.get("/api/staff/calendar").status_code == 403         # managing the calendar stays with the manager
    add_user(app, "hr1", "hr")
    login(client, "hr1")
    assert client.get("/api/staff/desk/must-move").status_code == 403


# ------------------------------------------------------------------------------------------------ P2-7
def test_a_moved_visit_is_no_longer_confirmed_or_reminded(clinic):
    app, client, h, sent, me = clinic
    day, later = work_day(3), work_day(5)
    aid = post(client, h, "/book", {"patient_id": 3, "slot_id": free_on(app, DERM, day)[0]["id"]})["appointment_id"]
    with app.state.store.db() as c:
        c.execute("UPDATE appointments SET confirmed_at=?, reminder_sent=? WHERE id=?", (time.time(), time.time(), aid))
    bot = app.state.bot
    ctx = dataclasses.replace(bot._ctx(bot._load(start(client))), staff=True)
    with app.state.store.tx() as c:
        execute_reschedule(c, ctx, Reschedule(appointment_id=aid, new_slot_id=free_on(app, DERM, later)[0]["id"]))
    a = appointment(app, aid)
    assert a["confirmed_at"] is None and a["reminder_sent"] is None


# ------------------------------------------------------------------------------------------------ P2-8
def test_the_grid_and_the_patient_search_count_no_shows_the_same_way(clinic):
    app, client, h, sent, me = clinic
    store = app.state.store
    with store.db() as c:
        for days_ago in (10, 200):                                       # one inside the 90-day window, one long ago
            t = (now_riyadh() - timedelta(days=days_ago)).strftime("%Y-%m-%d 09:13")
            s = c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (6, ?, 1)", (t,)).lastrowid
            c.execute("INSERT INTO appointments(patient_id, slot_id, status) VALUES (3, ?, 'no_show')", (s,))
    day = work_day(3)
    post(client, h, "/book", {"patient_id": 3, "slot_id": free_on(app, DERM, day)[0]["id"]})
    row = next(s for s in grid(client, day.isoformat())["slots"] if s["patient_id"] == 3)
    found = next(p for p in client.get("/api/staff/desk/patients?q=أحمد حسن").json() if p["id"] == 3)
    assert row["no_shows"] == found["no_shows"] == 1


# ------------------------------------------------------------------------------------------------ P2-11
def test_my_appointments_lists_only_visits_that_still_stand(clinic):
    app, client, h, sent, me = clinic
    day = work_day(3)
    keep_id = post(client, h, "/book", {"patient_id": 3, "slot_id": free_on(app, DERM, day)[0]["id"]})["appointment_id"]
    gone = post(client, h, "/book", {"patient_id": 3, "slot_id": free_on(app, 6, day)[0]["id"]})["appointment_id"]
    post(client, h, f"/appointments/{gone}/cancel")
    ctx = patient_ctx(app, client, 3)
    ids = [a["appointment_id"] for a in my_appointments(ctx, NoArgs())["appointments"]]
    assert keep_id in ids and gone not in ids
