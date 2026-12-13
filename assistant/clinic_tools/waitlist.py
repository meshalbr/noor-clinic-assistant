"""The waiting list: who waits for what (tool join_waitlist in tools.py) and who gets a freed slot (reminders.py).

An entry is for one specialty, optionally only one doctor, one branch, a part of the day and a date range. A freed slot
goes to the oldest entry it fits; reminders.py skips entries it cannot message and keeps the slot queued until it can.
"""

from __future__ import annotations

import time
from datetime import date

from .search import match_branch, match_doctors, specialty_code
from .tools import ToolError

# parts of the day as search_slots means them (tools.Period); "evening" in case the search learns it
PERIODS = {"morning": ("00:00", "12:00"), "afternoon": ("12:00", "24:00"), "evening": ("16:00", "24:00")}


def _doctor_id(c, specialty: str, name: str) -> int:
    """The one active doctor of the specialty the patient named (search.match_doctors: «د.» and ة/ه do not matter)."""
    docs = [dict(r) for r in c.execute("SELECT id, name FROM doctors WHERE specialty=? AND active=1", (specialty,))]
    hits = match_doctors(docs, name)
    if len(hits) != 1:
        raise ToolError("unknown_doctor", "No single doctor of this specialty matches. Its doctors: "
                        + ", ".join(d["name"] for d in docs) + ". Ask the customer which one, or leave doctor out.")
    return hits[0]["id"]


def join(ctx, p) -> dict:
    """join_waitlist: a new entry, or the patient's open entry in this specialty updated with the new wishes."""
    ctx.require_allowed(p.patient_id)
    for d in (p.date_from, p.date_to):
        if d:
            try:
                date.fromisoformat(d)
            except ValueError as e:
                raise ToolError("invalid_arguments", "dates must be YYYY-MM-DD") from e
    spec = specialty_code(ctx.config, p.specialty)   # the clinic's own list, its extra specialties included
    period = p.period.value if p.period else None
    with ctx.store.tx() as c:
        doctor = _doctor_id(c, spec, p.doctor) if p.doctor else None
        branch = match_branch(ctx.branch_names, p.branch) if p.branch else None
        old = c.execute("SELECT id FROM waitlist WHERE patient_id=? AND specialty=? AND status IN ('waiting','offered')",
                        (p.patient_id, spec)).fetchone()
        if old:
            c.execute("UPDATE waitlist SET date_from=?, date_to=?, doctor_id=?, branch=?, period=? WHERE id=?",
                      (p.date_from, p.date_to, doctor, branch, period, old["id"]))
            return {"status": "updated", "message": "The patient was already waiting in this specialty; their wishes are updated."}
        c.execute("INSERT INTO waitlist(patient_id, specialty, date_from, date_to, doctor_id, branch, period, created_at) "
                  "VALUES (?,?,?,?,?,?,?,?)", (p.patient_id, spec, p.date_from, p.date_to, doctor, branch, period, time.time()))
    return {"status": "added", "message": "Added. When a matching slot frees up the patient gets a WhatsApp message to take it."}


def entries_for(c, slot) -> list:
    """Waiting entries a freed slot fits, oldest first (`slot`: id, start, doctor_id, specialty, branch)."""
    day, hm = slot["start"][:10], slot["start"][11:16]
    rows = c.execute(
        "SELECT w.* FROM waitlist w WHERE w.status='waiting' AND w.specialty=? AND (w.date_from IS NULL OR w.date_from<=?) "
        "AND (w.date_to IS NULL OR w.date_to>=?) AND (w.doctor_id IS NULL OR w.doctor_id=?) AND (w.branch IS NULL OR w.branch=?) "
        "AND NOT EXISTS (SELECT 1 FROM waitlist_offers o WHERE o.entry_id=w.id AND o.slot_id=?) ORDER BY w.created_at",
        (slot["specialty"], day, day, slot["doctor_id"], slot["branch"], slot["id"])).fetchall()
    return [r for r in rows if _fits(r["period"], hm)]


def _fits(period: str | None, hm: str) -> bool:
    a, b = PERIODS.get(period or "", ("00:00", "24:00"))
    return a <= hm < b
