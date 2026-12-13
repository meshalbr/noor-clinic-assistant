"""Closures (Eid, a doctor's leave) and special hours (Ramadan): slots follow the calendar, booked patients are never
silently lost (staff list + alert), and the opening hours have periods (midday break)."""

import json
from datetime import date, datetime, timedelta

from assistant import hours, ops
from assistant.clinic_setup import top_up_slots
from assistant.clinic_tools import calendar
from assistant.core.store import now_riyadh
from conftest import send, start
from test_clinic_settings import owner
from test_staff_and_library import login, make_user

EVERY_DAY = {d: [["09:00", "12:00"]] for d in ("sat", "sun", "mon", "tue", "wed", "thu")}


def work_day(n: int) -> date:
    """The n-th day from today that is not a Friday (the demo clinic's closed day)."""
    d = now_riyadh().date()
    while n:
        d += timedelta(days=1)
        n -= d.weekday() != 4
    return d


def add_doctor(client, h, name, specialty="ent", branch="rakah", schedule=None) -> int:
    doc = {"name": name, "specialty": specialty, "branch": branch, "slot_minutes": 30, "schedule": schedule or EVERY_DAY}
    r = client.post("/api/staff/doctors", json={"doctor": doc}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def slots_on(app, doctor_id, day: date, booked=None) -> list[str]:
    q = "SELECT start FROM slots WHERE doctor_id=? AND substr(start,1,10)=?" + ("" if booked is None else f" AND booked={booked}")
    with app.state.store.db() as c:
        return sorted(r[0][11:] for r in c.execute(q, (doctor_id, day.isoformat())))


def book(app, patient_id, doctor_id, day: date) -> int:
    with app.state.store.tx() as c:
        sid, start_s = c.execute("SELECT id, start FROM slots WHERE doctor_id=? AND booked=0 AND substr(start,1,10)=? ORDER BY start",
                                 (doctor_id, day.isoformat())).fetchone()
        c.execute("UPDATE slots SET booked=1 WHERE id=?", (sid,))
        return c.execute("INSERT INTO appointments(patient_id, slot_id, status) VALUES (?,?, 'booked')", (patient_id, sid)).lastrowid


def closure(client, h, day_from: date, day_to: date | None = None, scope="clinic", ref=None, reason="عيد الفطر"):
    body = {"date_from": day_from.isoformat(), "date_to": (day_to or day_from).isoformat(), "scope": scope, "ref": ref, "reason": reason}
    r = client.post("/api/staff/calendar/closures", json={"closure": body}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_no_slots_are_made_or_offered_on_a_closed_day(env):
    app, client, llm = env
    h = owner(app, client)
    did, eid = add_doctor(client, h, "د. ريم"), work_day(3)
    assert slots_on(app, did, eid) and slots_on(app, 1, eid, booked=0)
    out = closure(client, h, eid)
    assert out["removed"] > 0
    assert slots_on(app, did, eid) == [] and slots_on(app, 1, eid, booked=0) == []     # schedule doctors and demo doctors
    top_up_slots(app.state.store)                                                      # the daily top-up obeys it too
    assert slots_on(app, did, eid) == [] and slots_on(app, did, work_day(4))
    llm.call("search_slots", specialty="ent", date=eid.isoformat()).say("ما فيه مواعيد ذاك اليوم.")
    send(client, start(client), f"أبي موعد أنف وأذن يوم {eid}")
    tool = [m for m in llm.calls[-1] if m.get("role") == "tool"][-1]["content"]
    assert json.loads(tool)["slots"] == []
    hits = app.state.library.search("متى الدوام في العيد", {"public"})            # Noor can say why
    assert any(eid.isoformat() in a["text"] and "عيد الفطر" in a["text"] for a in hits)


def test_a_closure_never_deletes_a_booked_slot_and_lists_it_for_staff(env):
    app, client, llm = env
    h = owner(app, client)
    day = work_day(2)
    aid = book(app, 3, 1, day)
    out = closure(client, h, day, reason="اليوم الوطني")
    with app.state.store.db() as c:
        a = c.execute("SELECT a.status, s.booked FROM appointments a JOIN slots s ON s.id=a.slot_id WHERE a.id=?", (aid,)).fetchone()
    assert tuple(a) == ("booked", 1)                                                    # never deleted, never cancelled
    assert [r["appointment_id"] for r in out["must_move"]] == [aid]
    row = client.get("/api/staff/calendar", headers=h).json()["must_move"][0]
    assert row["patient"] == "أحمد حسن علي" and row["phone"] == "0561112233" and "اليوم الوطني" in row["why"]
    alerts = [x for x in ops.open_alerts(app.state.store) if x["kind"] == "closure_conflicts"]
    assert len(alerts) == 1
    calendar.flag_conflicts(app.state.store)                                            # the daily check: no second alert
    with app.state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM alerts WHERE kind='closure_conflicts'").fetchone()[0] == 1
    r = client.post(f"/api/staff/calendar/must-move/{aid}/keep", headers=h)
    assert r.status_code == 200 and r.json()["must_move"] == []
    make_user(app, "rec1", "reception")                                                 # owner and manager only
    assert client.get("/api/staff/calendar", headers=login(client, "rec1")).status_code == 403


def test_ramadan_hours_apply_only_inside_their_dates(env):
    app, client, llm = env
    h = owner(app, client)
    did = add_doctor(client, h, "د. ريم", schedule={k: v for k, v in EVERY_DAY.items() if k != "sat"})
    first, last = work_day(2), work_day(6)
    body = {"label": "رمضان", "date_from": first.isoformat(), "date_to": last.isoformat(),
            "schedule": {d: [["20:00", "22:00"]] for d in ("sat", "sun", "mon", "tue", "wed", "thu", "fri")},
            "hours_text": "في رمضان الدوام من 8 الليل إلى 10 الليل."}
    r = client.post("/api/staff/calendar/overrides", json={"override": body}, headers=h)
    assert r.status_code == 200, r.text
    for i in range(1, 9):
        day = work_day(i)
        want = [] if day.weekday() == 5 else (["20:00", "20:30", "21:00", "21:30"] if first <= day <= last else ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30"])
        assert slots_on(app, did, day) == want, day                                     # Saturday: not this doctor's day
    hits = app.state.library.search("أوقات الدوام في رمضان", {"public"})
    assert any("من 8 الليل إلى 10 الليل" in a["text"] for a in hits)
    cfg, store = app.state.deps.cfg, app.state.store
    assert hours.is_open(cfg, datetime.combine(first, datetime.min.time()).replace(hour=21), store)
    assert not hours.is_open(cfg, datetime.combine(first, datetime.min.time()).replace(hour=10), store)
    assert hours.is_open(cfg, datetime.combine(first, datetime.min.time()).replace(hour=10))   # without the calendar
    oid = client.get("/api/staff/calendar", headers=h).json()["overrides"][0]["id"]
    assert client.delete(f"/api/staff/calendar/overrides/{oid}", headers=h).status_code == 200
    day = next(work_day(i) for i in range(2, 7) if work_day(i).weekday() != 5)
    assert slots_on(app, did, day) == ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30"]
    assert not any("رمضان" in a["text"] for a in app.state.library.search("أوقات الدوام في رمضان", {"public"}))


def test_doctor_leave_closes_one_doctor_only(env):
    app, client, llm = env
    h = owner(app, client)
    away, here = add_doctor(client, h, "د. ريم"), add_doctor(client, h, "د. سعاد")
    week = [work_day(i) for i in range(3, 9)]
    aid = book(app, 3, away, week[1])
    out = closure(client, h, week[0], week[-1], scope="doctor", ref=str(away), reason="إجازة")
    for day in week:
        assert slots_on(app, away, day, booked=0) == [] and slots_on(app, here, day, booked=0), day
    assert slots_on(app, away, work_day(10), booked=0)                                # back after the leave
    assert [r["appointment_id"] for r in out["must_move"]] == [aid]
    llm.call("search_slots", specialty="ent", date=week[2].isoformat()).say("هذي المواعيد.")
    ui = send(client, start(client), "أبي موعد أنف وأذن")["ui"]
    assert ui["slots"] and {s["doctor"] for s in ui["slots"]} == {"د. سعاد"}


def test_switching_a_doctor_off_puts_their_booked_patients_on_the_list(env):
    app, client, llm = env
    h = owner(app, client)
    did = add_doctor(client, h, "د. ريم")
    aid = book(app, 3, did, work_day(2))
    doc = {"name": "د. ريم", "specialty": "ent", "branch": "rakah", "schedule": EVERY_DAY, "active": False}
    assert client.put(f"/api/staff/doctors/{did}", json={"doctor": doc}, headers=h).status_code == 200
    rows = client.get("/api/staff/calendar", headers=h).json()["must_move"]
    assert [(r["appointment_id"], r["why"]) for r in rows] == [(aid, "الطبيب موقوف عن المواعيد")]
    assert any(a["kind"] == "closure_conflicts" for a in ops.open_alerts(app.state.store))


def test_bad_calendar_input_is_refused(env):
    app, client, llm = env
    h = owner(app, client)
    day = work_day(2).isoformat()
    for bad, word in (({"date_from": "غدا"}, "التاريخ"), ({"date_from": day, "date_to": "2020-01-01"}, "قبل"),
                      ({"date_from": "2020-01-01"}, "انتهت"), ({"date_from": day, "scope": "branch", "ref": "nowhere"}, "فرع")):
        r = client.post("/api/staff/calendar/closures", json={"closure": bad}, headers=h)
        assert r.status_code == 400 and word in r.json()["detail"], (bad, r.text)
    r = client.post("/api/staff/calendar/overrides", json={"override": {"label": "رمضان", "date_from": day, "schedule": {}}}, headers=h)
    assert r.status_code == 400


def test_hours_is_open_with_a_midday_break(env):
    app, client, llm = env
    cfg, store = app.state.deps.cfg, app.state.store
    sat = datetime(2026, 12, 5)
    cfg.clinic["opening"] = {d: [["09:00", "12:00"], ["16:00", "21:00"]] for d in ("sat", "sun", "mon", "tue", "wed", "thu")}
    assert hours.is_open(cfg, sat.replace(hour=10)) and hours.is_open(cfg, sat.replace(hour=16))
    assert not hours.is_open(cfg, sat.replace(hour=14)) and not hours.is_open(cfg, sat.replace(hour=12))
    assert not hours.is_open(cfg, sat.replace(hour=21)) and not hours.is_open(cfg, datetime(2026, 12, 4, 10))
    assert hours.closed_weekdays(cfg) == ["fri"] and hours.mentions_closed_day(cfg, "يوم الجمعة مغلقين")
    cfg.clinic["opening"]["fri"], cfg.clinic["opening"]["sat"] = [["16:00", "20:00"]], []
    assert hours.closed_weekdays(cfg) == ["sat"] and hours.mentions_closed_day(cfg, "السبت إجازة")
    assert not hours.mentions_closed_day(cfg, "الجمعة")
    del cfg.clinic["opening"]                                                         # the old single window
    assert hours.is_open(cfg, sat.replace(hour=14)) and hours.closed_weekdays(cfg) == ["fri"]
    sun = work_day(7)
    when = datetime.combine(sun, datetime.min.time()).replace(hour=10)
    assert hours.is_open(cfg, when, store)
    h = owner(app, client)
    closure(client, h, sun)
    assert not hours.is_open(cfg, when, store)                                          # Eid: closed all day


def test_a_free_slot_an_old_cancelled_visit_points_to_is_blocked_on_a_closed_day_and_comes_back(env):
    """Found while building this: the database refuses to delete a slot a cancelled visit points to, so saving a
    doctor's schedule after any cancellation failed with a 500."""
    app, client, llm = env
    h = owner(app, client)
    did, day = add_doctor(client, h, "د. ريم"), work_day(2)
    aid = book(app, 3, did, day)
    with app.state.store.db() as c:
        sid = c.execute("SELECT slot_id FROM appointments WHERE id=?", (aid,)).fetchone()[0]
        c.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (aid,))
        c.execute("UPDATE slots SET booked=0 WHERE id=?", (sid,))

    def booked():
        with app.state.store.db() as c:
            return c.execute("SELECT booked FROM slots WHERE id=?", (sid,)).fetchone()[0]
    doc = {"name": "د. ريم", "specialty": "ent", "branch": "rakah", "schedule": EVERY_DAY}
    assert client.put(f"/api/staff/doctors/{did}", json={"doctor": doc}, headers=h).status_code == 200
    assert booked() == 0                                                               # still inside the hours: still offered
    closure(client, h, day)
    assert booked() == 1                                                               # closed day: never offered
    cid = client.get("/api/staff/calendar", headers=h).json()["closures"][0]["id"]
    assert client.delete(f"/api/staff/calendar/closures/{cid}", headers=h).status_code == 200
    assert booked() == 0 and len(slots_on(app, did, day, booked=0)) == 6
