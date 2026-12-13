"""Reception desk (WP4): day grid per doctor, book, cancel, move, block, walk-in, arrived / done / no-show.

Permission "desk"; login, CSRF and roles from api/staff.py (`app.state.staff_auth`); every change is audited in the
same transaction. Book, cancel and move go through the chat's own execute_* functions with Ctx(staff=True), so the
desk and the chat share one set of rules and one table: a slot taken here is gone from the chat at once.
Block = slots.booked=1 with no appointment (the meaning the data already has).

The clinic calendar (clinic_tools/calendar.py) rules the desk too: no booking, move, walk-in or unblock on a closed day,
a visit at the same time as another of the patient's, or a booking of an inactive file, unless staff send `force`
(the answer says when it may be forced). A visit forced onto a closed day is kept off the must-move list. The desk
reads that list (must-move) to phone the patients whose visits the calendar no longer allows.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from ..clinic_tools import calendar, policy
from ..clinic_tools.search import specialties
from ..clinic_tools.tools import (AppointmentId, Book, Ctx, Reschedule, ToolError, execute_book,
                                  execute_cancel, execute_reschedule)
from ..core.store import now_riyadh
from ..core.text import clean_input, fold_digits, normalize

GONE = ("cancelled", "late_cancel")              # appointment rows that no longer hold their slot
STATUSES = {"booked", "arrived", "done", "no_show"}
WALK_IN_PAST_HOURS = 2                           # a walk-in already at the desk may start this long ago

# what the receptionist reads when a rule refuses (the English text of ToolError is written for the model)
ERROR_AR = {
    "slot_taken": "هذا الوقت انحجز للتو. اختر وقتاً آخر.",
    "slot_in_past": "هذا الوقت مضى. اختر وقتاً قادماً.",
    "not_active": "هذا الموعد لم يعد قائماً (ملغي أو تم).",
    "not_found": "الموعد أو الوقت غير موجود. حدّث الصفحة.",
    "policy_same_specialty": "النقل فقط إلى وقت في نفس التخصص.",
    "policy_age": "عمر المراجع لا يناسب هذا التخصص.",
    "policy_one_per_specialty": "للمراجع موعد قائم في هذا التخصص. انقل موعده بدل حجز موعد ثانٍ.",
    "slot_closed": "اليوم مغلق في تقويم العيادة (إجازة أو إغلاق أو خارج دوام الطبيب).",
    "policy_overlap": "للمراجع موعد آخر في نفس الوقت.",
    "patient_inactive": "ملف المراجع موقوف.",
}
FORCEABLE = {"slot_closed", "policy_overlap", "patient_inactive"}   # staff may go ahead on purpose (force)
FORCE_HINT = " تقدر تتجاوز هذا إذا كان مقصوداً."                    # admin-desk.js shows «تجاوز وأكمل» on this text


class DeskBook(BaseModel):
    patient_id: int
    slot_id: int
    reason: str = Field("", max_length=200)
    note: str = Field("", max_length=300)
    force: bool = False                     # past a closed day, a same-time visit or an inactive file


class Move(BaseModel):
    new_slot_id: int
    force: bool = False


class Status(BaseModel):
    status: str


class NewSlot(BaseModel):
    doctor_id: int
    start: str = Field(min_length=16, max_length=16, description="YYYY-MM-DD HH:MM")
    patient_id: int | None = None           # given: the walk-in is booked on the new slot at once
    reason: str = Field("", max_length=200)
    arrived: bool = True                    # a walk-in is usually standing at the desk
    force: bool = False                     # a closed day, a same-time visit or an inactive file on purpose


def _now_s(delta: timedelta = timedelta()) -> str:
    return (now_riyadh() + delta).strftime("%Y-%m-%d %H:%M")


def _tail(number: str | None) -> str:
    """A personal number as its last 4 characters only (shown as "ends in ..."): enough to confirm with the patient, useless if copied."""
    chars = "".join(ch for ch in fold_digits(number or "") if ch.isalnum())
    return chars[-4:]


def day_grid(c, day: str, doctor: int | None, branch_names: dict, names: dict) -> dict:
    """All slots of one day, per doctor: free, blocked, or booked with the patient and the visit's state. A doctor the
    calendar closes that day carries `closed` (the reason): their visits still show, for staff to move or keep."""
    now, cal = now_riyadh(), calendar.Calendar.read(c)
    docs = [dict(r) for r in c.execute(
        "SELECT d.id, d.name, d.specialty, d.branch, d.active FROM doctors d WHERE (d.active=1 OR EXISTS (SELECT 1 FROM slots s "
        "WHERE s.doctor_id=d.id AND substr(s.start,1,10)=?)) AND (? IS NULL OR d.id=?) ORDER BY d.specialty, d.name",
        (day, doctor, doctor))]
    for d in docs:
        d["specialty_ar"] = names.get(d["specialty"], d["specialty"])
        d["branch_name"] = branch_names.get(d["branch"], d["branch"])
        closed, active = cal.is_closed(date.fromisoformat(day), d), d.pop("active")
        d["closed"] = (closed["reason"] or "مغلق") if closed else None if active else "الطبيب موقوف عن المواعيد"
    rows = c.execute(
        "SELECT s.id AS slot_id, s.doctor_id, s.start, s.booked, a.id AS appointment_id, a.status, a.source, a.reason, a.note, "
        "a.reminder_sent, a.confirmed_at, a.patient_id, p.name AS patient, p.phone "
        "FROM slots s LEFT JOIN appointments a ON a.slot_id=s.id AND a.status NOT IN (?,?) "
        "LEFT JOIN patients p ON p.id=a.patient_id WHERE substr(s.start,1,10)=? AND (? IS NULL OR s.doctor_id=?) "
        "ORDER BY s.start, s.doctor_id", (*GONE, day, doctor, doctor)).fetchall()
    slots = []
    for r in rows:
        s = dict(r)
        s["no_shows"] = policy.no_shows(c, s["patient_id"], now) if s["patient_id"] else 0   # the window booking uses
        s["time"] = s["start"][11:]
        s["state"] = "booked" if s["appointment_id"] else "blocked" if s.pop("booked") else "free"
        s["past"] = s["start"] <= _now_s()
        s["phone"] = _tail(s["phone"])
        slots.append(s)
    return {"day": day, "doctors": docs, "slots": slots}


def find_patients(c, q: str) -> list[dict]:
    """By name (loose Arabic match), national ID or mobile; personal numbers come back masked."""
    q = clean_input(q)
    digits = "".join(ch for ch in fold_digits(q) if ch.isdigit())
    if len(digits) >= 4:
        found = c.execute("SELECT * FROM patients WHERE national_id LIKE ? OR replace(phone,'+','') LIKE ? LIMIT 20",
                          (f"%{digits}%", f"%{digits[-9:]}%")).fetchall()
    else:
        want = normalize(q)
        found = [r for r in c.execute("SELECT * FROM patients ORDER BY name") if want and want in normalize(r["name"])][:20]
    out = []
    for p in found:
        guardian = c.execute("SELECT name FROM patients WHERE id=?", (p["guardian_id"],)).fetchone() if p["guardian_id"] else None
        no_shows = policy.no_shows(c, p["id"], now_riyadh())   # the same window as the grid and the booking rule
        out.append({"id": p["id"], "name": p["name"], "birth_date": p["birth_date"], "status": p["status"],
                    "national_id": _tail(p["national_id"]), "phone": _tail(p["phone"]),
                    "guardian": guardian["name"] if guardian else None, "no_shows": no_shows})
    return out


def add_slot(c, body: NewSlot, by: str = "") -> int:
    """One extra slot for a walk-in (or extra capacity). An existing free slot at that time is reused. A walk-in who
    has arrived may start up to WALK_IN_PAST_HOURS ago ("now"). On a day the calendar closes: 409 unless `force`."""
    try:
        start = datetime.strptime(fold_digits(body.start), "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        raise HTTPException(400, "الوقت بالشكل YYYY-MM-DD HH:MM") from None
    here_now = body.patient_id is not None and body.arrived
    if start <= _now_s(-timedelta(hours=WALK_IN_PAST_HOURS) if here_now else timedelta()):
        raise HTTPException(400, f"اختر وقتاً خلال آخر {WALK_IN_PAST_HOURS} ساعة أو بعد الآن." if here_now else "اختر وقتاً بعد الآن.")
    if not c.execute("SELECT 1 FROM doctors WHERE id=?", (body.doctor_id,)).fetchone():
        raise HTTPException(404, "الطبيب غير موجود")
    try:
        sid = c.execute("INSERT INTO slots(doctor_id, start) VALUES (?,?)", (body.doctor_id, start)).lastrowid
        calendar.mark_extra(c, sid, by)   # made by hand: the weekly hours do not judge it, closures do
    except sqlite3.IntegrityError:   # one slot per doctor and minute (store.py unique index)
        s = c.execute("SELECT id, booked FROM slots WHERE doctor_id=? AND start=?", (body.doctor_id, start)).fetchone()
        sid = s["id"]
        if s["booked"] and not (body.force and calendar.unblock_for_staff(c, sid)):   # forced: a calendar-blocked slot
            raise HTTPException(409, "عند الطبيب موعد في هذا الوقت. اختر وقتاً آخر.") from None
    why = calendar.slot_reason(c, sid)
    if why and not body.force:   # the caller's transaction rolls the new slot back
        raise HTTPException(409, f"التقويم لا يسمح بموعد في هذا الوقت ({why})." + FORCE_HINT)
    return sid


def register(app: FastAPI, d) -> None:
    """Adds this module's routes to the clinic's app (called from api/app.py)."""
    staff, need = app.state.staff_auth
    store, bot = d.store, d.bot

    def desk_user(user=Depends(staff)) -> dict:
        need(user, "desk")
        return user

    def ctx(user) -> Ctx:
        return Ctx(store, d.cfg, d.library, "desk:" + user["username"], now_riyadh(), branch_names=bot.branch_names, staff=True)

    def change(user, event: str, detail: dict, fn):
        """Run fn(conn) in one transaction with its audit row; a rule's refusal becomes a 409 in Arabic."""
        try:
            with store.tx() as c:
                out = fn(c)
                store.audit(c, user["username"], event, None, detail)
            return out
        except ToolError as e:
            raise HTTPException(409, ERROR_AR.get(e.code, e.message) + (FORCE_HINT if e.code in FORCEABLE else "")) from None

    def appt(c, aid: int):
        a = c.execute("SELECT a.*, s.start FROM appointments a JOIN slots s ON s.id=a.slot_id WHERE a.id=?", (aid,)).fetchone()
        if not a:
            raise HTTPException(404, "الموعد غير موجود")
        return a

    def forced_on_closed_day(c, user, aid: int, slot_id: int, force: bool) -> None:
        """Staff put this visit on a day the calendar closes on purpose: it is not a visit that must move."""
        if force and calendar.slot_reason(c, slot_id):
            calendar.keep_on(c, aid, user["username"])

    def book_on(c, user, slot_id: int, patient_id: int, reason: str, note: str = "", force: bool = False,
                past_ok: bool = False) -> dict:
        if not c.execute("SELECT 1 FROM patients WHERE id=?", (patient_id,)).fetchone():
            raise HTTPException(404, "المراجع غير موجود")
        r = execute_book(c, ctx(user), Book(patient_id=patient_id, slot_id=slot_id, reason=clean_input(reason)), force, past_ok)
        c.execute("UPDATE appointments SET source='reception', note=? WHERE id=?", (clean_input(note) or None, r["appointment_id"]))
        forced_on_closed_day(c, user, r["appointment_id"], slot_id, force)
        return r

    @app.get("/api/staff/desk/day")
    def day(day: str | None = None, doctor: int | None = None, user=Depends(desk_user)):
        day = (day or now_riyadh().date().isoformat())[:10]
        try:
            date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, "التاريخ بالشكل YYYY-MM-DD") from None
        with store.db() as c:
            return day_grid(c, day, doctor, bot.branch_names, specialties(d.cfg))

    @app.get("/api/staff/desk/patients")
    def patients(q: str = "", user=Depends(desk_user)):
        if len(q.strip()) < 2:
            return []
        d.limit("desk-search:" + user["username"], 60, 60)
        with store.db() as c:
            return find_patients(c, q[:60])

    @app.get("/api/staff/desk/must-move")
    def must_move(user=Depends(desk_user)):
        """Read-only: booked visits the calendar no longer allows, for reception to phone (managed on the calendar page)."""
        return calendar.affected_appointments(store)

    @app.post("/api/staff/desk/book")
    def book(body: DeskBook, user=Depends(desk_user)):
        return change(user, "desk_booked", {"slot": body.slot_id, "patient": body.patient_id, "force": body.force},
                      lambda c: book_on(c, user, body.slot_id, body.patient_id, body.reason, body.note, body.force))

    @app.post("/api/staff/desk/appointments/{aid}/cancel")
    def cancel(aid: int, user=Depends(desk_user)):
        return change(user, "desk_cancelled", {"appointment": aid},
                      lambda c: execute_cancel(c, ctx(user), AppointmentId(appointment_id=aid)))

    @app.post("/api/staff/desk/appointments/{aid}/move")
    def move(aid: int, body: Move, user=Depends(desk_user)):
        def run(c):
            r = execute_reschedule(c, ctx(user), Reschedule(appointment_id=aid, new_slot_id=body.new_slot_id), body.force)
            forced_on_closed_day(c, user, aid, body.new_slot_id, body.force)
            return r
        return change(user, "desk_moved", {"appointment": aid, "to_slot": body.new_slot_id, "force": body.force}, run)

    @app.post("/api/staff/desk/appointments/{aid}/status")
    def status(aid: int, body: Status, user=Depends(desk_user)):
        if body.status not in STATUSES:
            raise HTTPException(400, "حالة غير معروفة")

        def run(c):
            a = appt(c, aid)
            if a["status"] in GONE:
                raise HTTPException(409, ERROR_AR["not_active"])
            if body.status != "booked" and a["start"][:10] > now_riyadh().date().isoformat():
                raise HTTPException(409, "الحضور والغياب يُسجّلان يوم الموعد أو بعده.")
            c.execute("UPDATE appointments SET status=? WHERE id=?", (body.status, aid))
            return {"appointment_id": aid, "status": body.status}
        return change(user, "desk_status", {"appointment": aid, "status": body.status}, run)

    @app.post("/api/staff/desk/slots/{sid}/block")
    def block(sid: int, user=Depends(desk_user)):
        def run(c):
            if c.execute("UPDATE slots SET booked=1 WHERE id=? AND booked=0", (sid,)).rowcount != 1:
                raise HTTPException(409, "الوقت ليس فاضياً.")
            return {"slot_id": sid, "state": "blocked"}
        return change(user, "desk_blocked", {"slot": sid}, run)

    @app.post("/api/staff/desk/slots/{sid}/unblock")
    def unblock(sid: int, user=Depends(desk_user)):
        def run(c):
            if not c.execute("SELECT 1 FROM slots WHERE id=? AND booked=1 AND NOT EXISTS (SELECT 1 FROM appointments a "
                             "WHERE a.slot_id=slots.id AND a.status NOT IN (?,?))", (sid, *GONE)).fetchone():
                raise HTTPException(409, "الوقت ليس مقفلاً (قد يكون محجوزاً لمراجع).")
            why = calendar.release_slot(c, sid)   # free and to the waiting list, unless the calendar closes that day
            if why:
                raise HTTPException(409, f"التقويم مغلق في هذا الوقت ({why}): يبقى مقفلاً. عدّل التقويم أولاً.")
            return {"slot_id": sid, "state": "free"}
        return change(user, "desk_unblocked", {"slot": sid}, run)

    @app.post("/api/staff/desk/slots")
    def walk_in(body: NewSlot, user=Depends(desk_user)):
        def run(c):
            sid = add_slot(c, body, user["username"])
            if body.patient_id is None:
                return {"slot_id": sid}
            r = book_on(c, user, sid, body.patient_id, body.reason or "حضور مباشر", "حضور مباشر", body.force,
                        past_ok=body.arrived)
            if body.arrived:
                c.execute("UPDATE appointments SET status='arrived' WHERE id=?", (r["appointment_id"],))
            return {"slot_id": sid, **r, "status": "arrived" if body.arrived else r["status"]}
        return change(user, "desk_walk_in", {"doctor": body.doctor_id, "start": body.start, "patient": body.patient_id,
                                             "force": body.force}, run)
