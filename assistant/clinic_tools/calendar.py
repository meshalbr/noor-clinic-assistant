"""The clinic calendar: closures (Eid, National Day, a doctor's leave) and special hours (Ramadan) on top of each
doctor's weekly schedule (clinic_setup.py).

closures(date_from, date_to, scope, ref, reason, by)   scope clinic | branch (ref = branch id) | doctor (ref = doctor id)
schedule_overrides(doctor_id, branch, date_from, date_to, schedule, label, hours_text)
    Inside its dates an override's weekly hours replace the schedule. A doctor's own override replaces it fully; a
    branch or clinic one (Ramadan) gives the new hours on the days the doctor normally works. The most specific wins.

Free slots are made only from schedule_for() and never on a closed day (generate_slots). Saving a closure or an
override removes FREE slots in its dates and never a booked one. Booked visits on a closed day, outside the doctor's
hours, or with a doctor who stopped taking bookings are listed for staff (affected_appointments) and raise one alert
(flag_conflicts): a patient is never silently lost.

The one rule for "can a visit take place in this slot" is Calendar.why_not, read for slots by slot_reasons(). Search,
booking (policy.check_booking), cancel and move (release_slot), the waiting list, reminders and the desk all ask it:
a slot on a closed day is never offered, booked, reopened or reminded about. Staff still see those visits.
calendar_extra: slots staff added by hand at the desk (a walk-in, extra capacity); the doctor's weekly hours do not
judge them, closures and leave still do.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import ops
from ..core.config import DEFAULTS
from ..core.store import now_riyadh
from .tools import DAYS, day_label   # not from clinic_setup: policy.py imports this module while tools.py loads

SCHEMA = """
CREATE TABLE IF NOT EXISTS closures(id INTEGER PRIMARY KEY AUTOINCREMENT, date_from TEXT NOT NULL, date_to TEXT NOT NULL,
    scope TEXT NOT NULL, ref TEXT, reason TEXT NOT NULL DEFAULT '', by TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS schedule_overrides(id INTEGER PRIMARY KEY AUTOINCREMENT, doctor_id INTEGER, branch TEXT,
    date_from TEXT NOT NULL, date_to TEXT NOT NULL, schedule TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
    hours_text TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS calendar_kept(appointment_id INTEGER PRIMARY KEY, by TEXT, at REAL);
CREATE TABLE IF NOT EXISTS calendar_blocked(slot_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS calendar_extra(slot_id INTEGER PRIMARY KEY, by TEXT, at REAL);
"""
_ready: set[str] = set()
# a slot with its doctor, as why_not reads it
_SLOT_COLS = ("s.id AS slot_id, s.start, d.id, d.branch, d.schedule, d.active, "
              "EXISTS (SELECT 1 FROM calendar_extra x WHERE x.slot_id=s.id) AS extra")


def ensure(store) -> None:
    """Create this module's tables once per database (like Library.SCHEMA)."""
    if store.path not in _ready:
        with store.db() as c:
            c.executescript(SCHEMA)
        _ready.add(store.path)


def _ensure_on(c) -> None:
    """The same tables from an open connection, maybe inside a transaction (executescript would commit it)."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calendar_extra'").fetchone():
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                c.execute(stmt)


def horizon_days(store) -> int:
    """policies.booking_horizon_days, kept in the clinic's database (api/calendar.py writes it at start)."""
    return int(store.setting("booking_horizon_days", str(DEFAULTS["policies"]["booking_horizon_days"])))


def _now_s() -> str:
    return now_riyadh().strftime("%Y-%m-%d %H:%M")


def _doctor(row) -> dict:
    d = dict(row)
    d["schedule"] = json.loads(d.get("schedule") or "{}") or {}
    return d


# ------------------------------------------------------------------------------------------------ reading
@dataclass
class Calendar:
    closures: list
    overrides: list

    @classmethod
    def load(cls, store) -> "Calendar":
        ensure(store)
        with store.db() as c:
            return cls.read(c)

    @classmethod
    def read(cls, c) -> "Calendar":
        """From an open connection (inside a transaction that may have just changed a doctor)."""
        _ensure_on(c)
        closures = [dict(r) for r in c.execute("SELECT * FROM closures ORDER BY date_from")]
        overrides = [dict(r) for r in c.execute("SELECT * FROM schedule_overrides ORDER BY date_from")]
        for o in overrides:
            o["schedule"] = json.loads(o["schedule"])
        return cls(closures, overrides)

    def why_not(self, doctor: dict, start: str, extra: bool = False) -> str | None:
        """Why a visit at `start` with this doctor is not allowed (shown to staff), or None when it is. `extra`: a slot
        staff added by hand, which the doctor's weekly hours do not judge (a closure or leave still does)."""
        day, hm = date.fromisoformat(start[:10]), start[11:16]
        closed = self.is_closed(day, doctor)
        if closed:
            return "إغلاق: " + (closed["reason"] or "بدون سبب")
        if not doctor["active"]:
            return "الطبيب موقوف عن المواعيد"
        if not extra and self.schedule_driven(doctor, day) and not any(a <= hm < b for a, b in self.schedule_for(doctor, day)):
            return "خارج دوام الطبيب في هذا اليوم"
        return None

    def is_closed(self, day: date, doctor: dict | None = None) -> dict | None:
        """The closure covering this day for this doctor (doctor None: only clinic-wide closures count)."""
        d = day.isoformat()
        return next((c for c in self.closures if c["date_from"] <= d <= c["date_to"] and _covers(c, doctor)), None)

    def override_for(self, day: date, doctor: dict | None = None) -> dict | None:
        d = day.isoformat()
        hits = [o for o in self.overrides if o["date_from"] <= d <= o["date_to"] and _in_scope(o, doctor)]
        return max(hits, key=lambda o: (2 if o["doctor_id"] else 1 if o["branch"] else 0, o["id"]), default=None)

    def schedule_for(self, doctor: dict, day: date) -> list:
        """The doctor's working periods on one day: [] when closed, special hours inside an override's dates."""
        if self.is_closed(day, doctor):
            return []
        key, weekly = DAYS[day.weekday()], doctor["schedule"]
        o = self.override_for(day, doctor)
        if o is None:
            return weekly.get(key, [])
        if o["doctor_id"] or weekly.get(key):
            return o["schedule"].get(key, [])
        return []

    def schedule_driven(self, doctor: dict, day: date) -> bool:
        """Slots of this doctor come from a schedule (not imported or made by hand), so the schedule can judge them."""
        o = self.override_for(day, doctor)
        return bool(doctor["schedule"]) or bool(o and o["doctor_id"])


def _covers(closure: dict, doctor: dict | None) -> bool:
    if closure["scope"] == "clinic":
        return True
    if doctor is None:
        return False
    return str(doctor["branch"] if closure["scope"] == "branch" else doctor["id"]) == str(closure["ref"])


def _in_scope(o: dict, doctor: dict | None) -> bool:
    if doctor is None:
        return not o["doctor_id"] and not o["branch"]
    if o["doctor_id"]:
        return o["doctor_id"] == doctor["id"]
    return not o["branch"] or o["branch"] == doctor["branch"]


# ------------------------------------------------------------------------------------------------ slots
def generate_slots(store, days: int | None = None, doctor_id: int | None = None, today: date | None = None) -> int:
    """Free slots for the next `days` days from each active doctor's hours on that day. Only adds what is missing."""
    days, today, now_s = days or horizon_days(store), today or now_riyadh().date(), _now_s()
    cal, added = Calendar.load(store), 0
    with store.tx() as c:
        q = "SELECT id, branch, schedule, slot_minutes FROM doctors WHERE active=1"
        for row in c.execute(q + (" AND id=?" if doctor_id else ""), (doctor_id,) if doctor_id else ()).fetchall():
            d = _doctor(row)
            step = timedelta(minutes=d["slot_minutes"] or 30)
            for day in (today + timedelta(days=i) for i in range(days)):
                for a, b in cal.schedule_for(d, day):
                    t = datetime.combine(day, datetime.strptime(a, "%H:%M").time())
                    end = datetime.combine(day, datetime.strptime(b, "%H:%M").time())
                    while t + step <= end:
                        s = t.strftime("%Y-%m-%d %H:%M")
                        if s > now_s:
                            added += c.execute("INSERT OR IGNORE INTO slots(doctor_id, start) VALUES (?,?)", (d["id"], s)).rowcount
                        t += step
        _unblock(c, cal)
    return added


def _slots(c, where: str, args: tuple) -> list[dict]:
    """Slots with their doctor, ready for why_not (`_reason`)."""
    return [dict(r) for r in c.execute(f"SELECT {_SLOT_COLS} FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE {where}", args)]


def _reason(cal: Calendar, s: dict) -> str | None:
    return cal.why_not(_doctor(s), s["start"], bool(s.get("extra")))


def slot_reasons(c, slot_ids) -> dict[int, str]:
    """THE rule for slots: slot id -> why no visit may take place in it (closure, leave, Eid, doctor stopped, outside
    the doctor's hours). Slots the calendar allows are not in the result."""
    ids = [int(i) for i in slot_ids]
    if not ids:
        return {}
    cal = Calendar.read(c)
    rows = _slots(c, f"s.id IN ({','.join('?' * len(ids))})", tuple(ids))
    return {s["slot_id"]: why for s in rows if (why := _reason(cal, s))}


def slot_reason(c, slot_id: int) -> str | None:
    """Why no visit may take place in this slot, or None when the calendar allows it (slot_reasons for one)."""
    return slot_reasons(c, [slot_id]).get(int(slot_id))


def release_slot(c, slot_id: int) -> str | None:
    """A visit left this slot (cancel, move) or staff unblock it. Allowed by the calendar: free again and queued for the
    waiting list (freed_slots), returns None. On a closed day: stays taken, in calendar_blocked (back on offer by
    _unblock once the day opens again), and the reason comes back."""
    why = slot_reason(c, slot_id)
    if why:
        c.execute("UPDATE slots SET booked=1 WHERE id=?", (slot_id,))
        c.execute("INSERT OR IGNORE INTO calendar_blocked(slot_id) VALUES (?)", (slot_id,))
        return why
    c.execute("UPDATE slots SET booked=0 WHERE id=?", (slot_id,))
    c.execute("DELETE FROM calendar_blocked WHERE slot_id=?", (slot_id,))
    c.execute("INSERT INTO freed_slots(slot_id, at) VALUES (?,?)", (slot_id, time.time()))   # waiting list (reminders.py)
    return None


def visits_off(c, visits) -> set[int]:
    """Of these booked visits (rows with id and slot_id), the ones the calendar no longer allows and staff have not
    kept: they are on the staff list, and no reminder may treat them as happening."""
    visits = [dict(v) for v in visits]
    bad = slot_reasons(c, {v["slot_id"] for v in visits})
    if not bad:
        return set()
    kept = {r[0] for r in c.execute("SELECT appointment_id FROM calendar_kept")}
    return {v["id"] for v in visits if v["slot_id"] in bad and v["id"] not in kept}


def mark_extra(c, slot_id: int, by: str) -> None:
    """A slot staff added by hand (api/reception.py add_slot)."""
    _ensure_on(c)
    c.execute("INSERT OR IGNORE INTO calendar_extra(slot_id, by, at) VALUES (?,?,?)", (slot_id, by, time.time()))


def unblock_for_staff(c, slot_id: int) -> bool:
    """Staff take a slot the calendar blocked for a visit they force (a walk-in on a closed day): it is free for that
    one booking. False when the slot is not calendar-blocked or a visit still holds it."""
    _ensure_on(c)
    if not c.execute("SELECT 1 FROM calendar_blocked WHERE slot_id=?", (slot_id,)).fetchone():
        return False
    if c.execute("SELECT 1 FROM appointments WHERE slot_id=? AND status NOT IN ('cancelled','late_cancel')", (slot_id,)).fetchone():
        return False
    c.execute("UPDATE slots SET booked=0 WHERE id=?", (slot_id,))
    c.execute("DELETE FROM calendar_blocked WHERE slot_id=?", (slot_id,))
    return True


def drop_free_slots(c, doctor_ids: list[int], date_from: str = "0000-00-00", date_to: str = "9999-12-31") -> int:
    """Free future slots of these doctors in the dates go; booked ones never. A free slot an old cancelled visit still
    points to cannot be deleted (the database refuses): if the calendar no longer allows it, it is blocked instead and
    unblocked by _unblock when it is allowed again."""
    if not doctor_ids:
        return 0
    q = ",".join("?" * len(doctor_ids))
    where = f"s.booked=0 AND s.start>? AND substr(s.start,1,10) BETWEEN ? AND ? AND s.doctor_id IN ({q})"
    args = (_now_s(), date_from, date_to, *doctor_ids)
    cal = Calendar.read(c)
    for s in _slots(c, where + " AND s.id IN (SELECT slot_id FROM appointments)", args):
        if _reason(cal, s):
            c.execute("UPDATE slots SET booked=1 WHERE id=?", (s["slot_id"],))
            c.execute("INSERT OR IGNORE INTO calendar_blocked(slot_id) VALUES (?)", (s["slot_id"],))
    return c.execute(f"DELETE FROM slots WHERE id IN (SELECT s.id FROM slots s WHERE {where} "
                     "AND s.id NOT IN (SELECT slot_id FROM appointments))", args).rowcount


def _unblock(c, cal: Calendar) -> None:
    """Slots the calendar blocked (above, release_slot) go back on offer once their day and hours are allowed again.
    A free future slot the calendar does not allow (data from before release_slot existed) is blocked or removed."""
    rows = _slots(c, "s.id IN (SELECT slot_id FROM calendar_blocked) AND s.id NOT IN (SELECT slot_id FROM appointments "
                     "WHERE status NOT IN ('cancelled','late_cancel'))", ())
    for s in rows:
        if not _reason(cal, s):
            c.execute("UPDATE slots SET booked=0 WHERE id=?", (s["slot_id"],))
            c.execute("DELETE FROM calendar_blocked WHERE slot_id=?", (s["slot_id"],))
    for s in _slots(c, "s.booked=0 AND s.start>?", (_now_s(),)):
        if _reason(cal, s):
            if c.execute("SELECT 1 FROM appointments WHERE slot_id=?", (s["slot_id"],)).fetchone():
                c.execute("UPDATE slots SET booked=1 WHERE id=?", (s["slot_id"],))
                c.execute("INSERT OR IGNORE INTO calendar_blocked(slot_id) VALUES (?)", (s["slot_id"],))
            else:
                c.execute("DELETE FROM slots WHERE id=?", (s["slot_id"],))
    c.execute("DELETE FROM calendar_extra WHERE slot_id NOT IN (SELECT id FROM slots)")


def _doctors_in(c, rule: dict, closure: bool) -> list[int]:
    """Doctors a closure covers, or (override) the schedule-driven doctors it covers."""
    docs = [_doctor(r) for r in c.execute("SELECT id, branch, schedule FROM doctors")]
    if closure:
        return [d["id"] for d in docs if _covers(rule, d)]
    return [d["id"] for d in docs if _in_scope(rule, d) and (d["schedule"] or rule["doctor_id"] == d["id"])]


# ------------------------------------------------------------------------------------------------ staff list
_MUST_MOVE = ("SELECT a.id AS appointment_id, s.start, d.id, d.name AS doctor, d.specialty, d.branch, d.schedule, d.active, "
              "EXISTS (SELECT 1 FROM calendar_extra x WHERE x.slot_id=s.id) AS extra, "
              "p.name AS patient, COALESCE(p.phone, g.phone) AS phone FROM appointments a JOIN slots s ON s.id=a.slot_id "
              "JOIN doctors d ON d.id=s.doctor_id JOIN patients p ON p.id=a.patient_id "
              "LEFT JOIN patients g ON g.id=p.guardian_id WHERE a.status='booked' AND s.start>? "
              "AND a.id NOT IN (SELECT appointment_id FROM calendar_kept) ORDER BY s.start")


def affected_appointments(store) -> list[dict]:
    """Booked future visits that the calendar no longer allows: staff must move them or call the patient."""
    cal = Calendar.load(store)
    with store.db() as c:
        rows = [dict(r) for r in c.execute(_MUST_MOVE, (_now_s(),))]
    out = []
    for r in rows:
        why = _reason(cal, r)
        if why:
            out.append({"appointment_id": r["appointment_id"], "start": r["start"], "day": day_label(r["start"]),
                        "doctor": r["doctor"], "specialty": r["specialty"], "branch": r["branch"], "patient": r["patient"],
                        "phone": r["phone"], "why": why})
    return out


def flag_conflicts(store, clinic: str = "") -> list[dict]:
    """The staff list; one alert whenever a visit joins it (an appointment is alerted once, not every day)."""
    rows = affected_appointments(store)
    seen = set(json.loads(store.setting("calendar_alerted", "[]")))
    new = [r["appointment_id"] for r in rows if r["appointment_id"] not in seen]
    if new:
        ops.raise_alert(store, "closure_conflicts", f"{len(rows)} موعد لازم يتغير", clinic=clinic)
        store.set_setting("calendar_alerted", json.dumps(sorted(seen | set(new))[-2000:]))
    return rows


def keep(store, appointment_id: int, by: str) -> None:
    """Staff dealt with it (called the patient, or the doctor sees them anyway): off the list."""
    ensure(store)
    with store.tx() as c:
        keep_on(c, appointment_id, by)
        store.audit(c, by, "calendar_kept", None, {"appointment": appointment_id})


def keep_on(c, appointment_id: int, by: str) -> None:
    """keep() inside the caller's transaction (a visit staff booked on a closed day on purpose)."""
    _ensure_on(c)
    c.execute("INSERT OR IGNORE INTO calendar_kept(appointment_id, by, at) VALUES (?,?,?)", (appointment_id, by, time.time()))
