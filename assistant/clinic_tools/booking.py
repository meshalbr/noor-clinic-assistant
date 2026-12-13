"""The patient's appointments: list them (my_family, my_appointments), and book, cancel or move one.

A change is two steps (ai/actions.py): check_* runs when the model proposes it and writes the review card's summary
(nothing changes); execute_* runs only after the customer's Confirm, inside one transaction, and checks everything
again (the slot may have been taken meanwhile). Every booking rule comes from policy.py; staff at the desk use the same
execute_* functions with Ctx(staff=True) (and `force` to book past the calendar, a same-time visit or an inactive file).
A slot a visit leaves goes through calendar.release_slot: on a closed day it is never put back on offer.
Parameter models and the registry of tools: tools.py.
"""

from __future__ import annotations

from . import calendar, policy
from .search import specialty_name
from .tools import AppointmentId, Book, Ctx, NoArgs, Reschedule, ToolError, _now_s, _one, day_label


# ------------------------------------------------------------------------------------------------ helpers
def _slot(conn, sid: int) -> dict:
    s = _one(conn, "SELECT s.*, d.name AS doctor, d.specialty, d.branch FROM slots s JOIN doctors d ON d.id=s.doctor_id "
                   "WHERE s.id=?", sid)
    if not s:
        raise ToolError("not_found", "No such slot. Use search_slots first.")
    return s


def _appointment(conn, aid: int) -> dict:
    a = _one(conn, "SELECT a.*, s.start, d.specialty, d.name AS doctor, d.branch FROM appointments a "
                   "JOIN slots s ON s.id=a.slot_id JOIN doctors d ON d.id=s.doctor_id WHERE a.id=?", aid)
    if not a:
        raise ToolError("not_found", "No such appointment.")
    return a


def _specialty(ctx: Ctx, code: str) -> str:
    """The specialty's Arabic name in this clinic's list (its own extra specialties included)."""
    return specialty_name(ctx.config, code)


# ------------------------------------------------------------------------------------------------ read tools
def my_family(ctx: Ctx, p: NoArgs):
    ctx.require_verified()
    with ctx.store.db() as c:
        q = ",".join("?" * len(ctx.allowed_ids))
        people = [dict(r) for r in c.execute(f"SELECT id AS patient_id, name, birth_date, relation, status FROM patients "
                                             f"WHERE id IN ({q})", ctx.allowed_ids)]
    for person in people:   # relation as staff linked it (spouse, parent, worker); a guardian's child by default
        person["relation"] = "self" if person["patient_id"] == ctx.verified_patient_id else person["relation"] or "child"
    return {"patients": people}


def my_appointments(ctx: Ctx, p: NoArgs):
    ctx.require_verified()
    q = ",".join("?" * len(ctx.allowed_ids))
    with ctx.store.db() as c:
        out = [dict(r) for r in c.execute(
            "SELECT a.id AS appointment_id, a.status, a.reason, s.start, d.name AS doctor, d.specialty, d.branch, p.name AS patient "
            "FROM appointments a JOIN slots s ON s.id=a.slot_id JOIN doctors d ON d.id=s.doctor_id JOIN patients p ON p.id=a.patient_id "
            f"WHERE a.patient_id IN ({q}) AND a.status IN ('booked','arrived') AND s.start>? ORDER BY s.start", (*ctx.allowed_ids, _now_s(ctx)))]
    for a in out:
        a["branch"] = ctx.branch_names.get(a["branch"], a["branch"])
        a["day"] = day_label(a["start"])
    return {"appointments": out}


# ------------------------------------------------------------ change tools: check (no change) + execute (after Confirm)
def _check_book(conn, ctx: Ctx, p: Book, force: bool = False, past_ok: bool = False) -> tuple[dict, dict]:
    ctx.require_allowed(p.patient_id)
    pat = _one(conn, "SELECT * FROM patients WHERE id=?", p.patient_id)
    s = _slot(conn, p.slot_id)
    if s["booked"]:
        raise ToolError("slot_taken", "This slot was just taken. Search again.")
    if s["start"] <= _now_s(ctx) and not (past_ok and ctx.staff):   # past_ok: a walk-in standing at the desk
        raise ToolError("slot_in_past", "This slot is in the past.")
    # calendar, lead time, horizon, age, missed visits, one per specialty, same time, inactive file
    policy.check_booking(conn, ctx, pat, s, force=force)
    return pat, s


def check_book(ctx: Ctx, p: Book) -> str:
    with ctx.store.db() as c:
        pat, s = _check_book(c, ctx, p)
    return (f"حجز موعد {_specialty(ctx, s['specialty'])} مع {s['doctor']} في {ctx.branch_names.get(s['branch'], s['branch'])}، "
            f"{day_label(s['start'])}، للمراجع {pat['name']}.")


def _waitlist_done(conn, patient_id: int, specialty: str) -> None:
    """Booked or moved in this specialty: the patient's waiting-list entry is closed (no more offers)."""
    conn.execute("UPDATE waitlist SET status='done' WHERE patient_id=? AND specialty=? AND status IN ('waiting','offered')",
                 (patient_id, specialty))


def execute_book(conn, ctx: Ctx, p: Book, force: bool = False, past_ok: bool = False) -> dict:
    """`force`, `past_ok`: staff only (api/reception.py), see _check_book and policy.check_booking."""
    pat, s = _check_book(conn, ctx, p, force, past_ok)
    taken = conn.execute("UPDATE slots SET booked=1 WHERE id=? AND booked=0", (p.slot_id,)).rowcount
    if taken != 1:  # someone else booked it between the summary and the confirmation
        raise ToolError("slot_taken", "This slot was just taken. Search again.")
    cur = conn.execute("INSERT INTO appointments(patient_id, slot_id, status, reason) VALUES (?,?,?,?)",
                       (p.patient_id, p.slot_id, "booked", p.reason))
    _waitlist_done(conn, p.patient_id, s["specialty"])
    return {"appointment_id": cur.lastrowid, "status": "booked", "day": day_label(s["start"]), "doctor": s["doctor"],
            "branch": ctx.branch_names.get(s["branch"], s["branch"]), "patient": pat["name"],
            "arrive_early": ctx.config.policy("arrive_early_minutes")}


def _check_owned_active(conn, ctx: Ctx, aid: int, cancel: bool = False) -> dict:
    a = _appointment(conn, aid)
    ctx.require_allowed(a["patient_id"])
    if a["status"] != "booked":
        raise ToolError("not_active", "This appointment is not active.")
    a["late"] = policy.check_change(ctx, a, cancel)   # inside the notice period: refused, sent to staff or a late cancel
    return a


def check_cancel(ctx: Ctx, p: AppointmentId) -> str:
    with ctx.store.db() as c:
        a = _check_owned_active(c, ctx, p.appointment_id, cancel=True)
        name = _one(c, "SELECT name FROM patients WHERE id=?", a["patient_id"])["name"]
    return f"إلغاء موعد {_specialty(ctx, a['specialty'])} مع {a['doctor']}، {day_label(a['start'])}، للمراجع {name}."


def execute_cancel(conn, ctx: Ctx, p: AppointmentId) -> dict:
    a = _check_owned_active(conn, ctx, p.appointment_id, cancel=True)
    status = "late_cancel" if a["late"] else "cancelled"
    conn.execute("UPDATE appointments SET status=? WHERE id=?", (status, a["id"]))
    calendar.release_slot(conn, a["slot_id"])   # back on offer and to the waiting list, unless the day is closed
    return {"appointment_id": a["id"], "status": status, "day": day_label(a["start"])}


def _check_reschedule(conn, ctx: Ctx, p: Reschedule, force: bool = False):
    a = _check_owned_active(conn, ctx, p.appointment_id)
    s = _slot(conn, p.new_slot_id)
    if s["booked"]:
        raise ToolError("slot_taken", "The new slot is taken. Search again.")
    if s["specialty"] != a["specialty"]:
        raise ToolError("policy_same_specialty", "The new slot must be in the same specialty.")
    if s["start"] <= _now_s(ctx):
        raise ToolError("slot_in_past", "The new slot is in the past.")
    policy.check_booking(conn, ctx, _one(conn, "SELECT * FROM patients WHERE id=?", a["patient_id"]), s, moving=a, force=force)
    return a, s


def check_reschedule(ctx: Ctx, p: Reschedule) -> str:
    with ctx.store.db() as c:
        a, s = _check_reschedule(c, ctx, p)
    return (f"تغيير موعد {_specialty(ctx, a['specialty'])} من {day_label(a['start'])} إلى {day_label(s['start'])} "
            f"مع {s['doctor']} في {ctx.branch_names.get(s['branch'], s['branch'])}.")


def execute_reschedule(conn, ctx: Ctx, p: Reschedule, force: bool = False) -> dict:
    a, s = _check_reschedule(conn, ctx, p, force)
    if conn.execute("UPDATE slots SET booked=1 WHERE id=? AND booked=0", (p.new_slot_id,)).rowcount != 1:
        raise ToolError("slot_taken", "The new slot is taken. Search again.")
    # a new time: the attendance the patient confirmed and the reminder sent were for the old one
    conn.execute("UPDATE appointments SET slot_id=?, confirmed_at=NULL, reminder_sent=NULL WHERE id=?", (p.new_slot_id, a["id"]))
    calendar.release_slot(conn, a["slot_id"])   # back on offer and to the waiting list, unless the day is closed
    _waitlist_done(conn, a["patient_id"], a["specialty"])
    return {"appointment_id": a["id"], "status": "booked", "day": day_label(s["start"]), "doctor": s["doctor"],
            "branch": ctx.branch_names.get(s["branch"], s["branch"])}
