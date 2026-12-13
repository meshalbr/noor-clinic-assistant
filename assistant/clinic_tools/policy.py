"""The clinic's booking rules, read from `policies:` in clinic.yaml (defaults in core/config.py DEFAULTS: the rules Noor
had before they became settings). clinic_tools/tools.py calls these from its check functions; a broken rule comes
back to the model as a ToolError that says what to do next. Staff at the desk (ctx.staff) skip the patient rules, but
not the clinic calendar, a visit at the same time or an inactive file: those refuse staff too unless they `force` it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from . import calendar
from .tools import ToolError, day_label

NO_SHOW_WINDOW_DAYS = 90
LATE_MODES = ("refuse", "handoff", "allow")
_ARRIVE_AR = {15: "بربع ساعة", 30: "بنص ساعة"}
_OVERLAP = ("SELECT a.id, s.start FROM appointments a JOIN slots s ON s.id=a.slot_id JOIN doctors d ON d.id=s.doctor_id "
            "WHERE a.patient_id=? AND a.status='booked' AND a.id IS NOT ? AND s.start<? "
            "AND strftime('%Y-%m-%d %H:%M', s.start, '+' || COALESCE(d.slot_minutes, 30) || ' minutes')>? ORDER BY s.start")


def _fmt(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------------------------------------ the rules
def change_allowed(ctx, start: str) -> bool:
    """Cancel or move freely: staff always, a patient until change_min_hours before the visit."""
    hours = (datetime.fromisoformat(start) - ctx.now).total_seconds() / 3600
    return ctx.staff or hours >= ctx.config.policy("change_min_hours")


def late_mode(cfg) -> str:
    """Inside the notice period: refuse | handoff | allow. An unknown value is treated as the strictest."""
    mode = cfg.policy("late_cancel")
    return mode if mode in LATE_MODES else "refuse"


def earliest_start(cfg, now: datetime, staff: bool = False) -> str:
    """The earliest slot start that may be booked at `now` (min_lead_minutes later; staff: now)."""
    minutes = 0 if staff else int(cfg.policy("min_lead_minutes") or 0)
    return _fmt(now + timedelta(minutes=minutes))


def lead_cutoff(ctx) -> str:
    """The earliest slot start this caller may book now (earliest_start for the conversation's clock and role)."""
    return earliest_start(ctx.config, ctx.now, ctx.staff)


def horizon_end(ctx) -> str | None:
    """The first day a patient may no longer book (booking_horizon_days from today), YYYY-MM-DD; staff: no limit."""
    if ctx.staff:
        return None
    return (ctx.now.date() + timedelta(days=int(ctx.config.policy("booking_horizon_days")))).isoformat()


def active_in_specialty(conn, patient_id: int, specialty: str, now: datetime) -> int | None:
    """The patient's upcoming booked visit in this specialty (the one-per-specialty rule), if any."""
    r = conn.execute("SELECT a.id FROM appointments a JOIN slots s ON s.id=a.slot_id JOIN doctors d ON d.id=s.doctor_id "
                     "WHERE a.patient_id=? AND a.status='booked' AND d.specialty=? AND s.start>? ORDER BY s.start",
                     (patient_id, specialty, _fmt(now))).fetchone()
    return r[0] if r else None


def age_on(birth: str, day: str) -> int:
    b, d = date.fromisoformat(birth), date.fromisoformat(day[:10])
    return d.year - b.year - ((d.month, d.day) < (b.month, b.day))


def age_ok(cfg, specialty: str, birth: str | None, day: str) -> bool:
    """age_limits: {pediatrics: {max: 13}, geriatrics: {min: 60}}: age in years on the visit day."""
    limits = (cfg.policy("age_limits") or {}).get(specialty) or {}
    if not limits or not birth:
        return True
    return limits.get("min", 0) <= age_on(birth, day) <= limits.get("max", 200)


def may_hold_another(cfg, specialty: str) -> bool:
    """A second upcoming visit in one specialty: only when the clinic allows it (series: physiotherapy, dentistry)."""
    return not cfg.policy("one_active_per_specialty") or specialty in (cfg.policy("multi_visit_specialties") or [])


def overlaps(conn, patient_id: int, start: str, minutes: int = 30, exclude: int | None = None) -> dict | None:
    """The patient's booked visit that overlaps [start, start + minutes), if any (`exclude`: the one being moved)."""
    end = _fmt(datetime.fromisoformat(start) + timedelta(minutes=minutes))
    r = conn.execute(_OVERLAP, (patient_id, exclude, end, start)).fetchone()
    return dict(r) if r else None


def no_shows(conn, patient_id: int, now: datetime) -> int:
    since = _fmt(now - timedelta(days=NO_SHOW_WINDOW_DAYS))
    return conn.execute("SELECT COUNT(*) FROM appointments a JOIN slots s ON s.id=a.slot_id WHERE a.patient_id=? "
                        "AND a.status='no_show' AND s.start>=?", (patient_id, since)).fetchone()[0]


def arrive_text(minutes) -> str:
    """The sentence after a booking confirmation (arrive_early_minutes; 0 = none). 15 reads «بربع ساعة» as before."""
    if not minutes:
        return ""
    return f" احضر قبل الموعد {_ARRIVE_AR.get(minutes) or f'بـ{minutes} دقيقة'}."


# ------------------------------------------------------------------------------------------------ checks (raise)
def check_change(ctx, a: dict, cancel: bool) -> bool:
    """Cancel or move appointment `a`. Returns True for a late cancel the clinic allows; raises when not allowed."""
    if change_allowed(ctx, a["start"]):
        return False
    hours, mode = ctx.config.policy("change_min_hours"), late_mode(ctx.config)
    if mode == "allow" and cancel:
        return True
    if mode == "refuse":
        raise ToolError("policy_24h", f"Less than {hours} hours before the appointment: it cannot be changed or cancelled.")
    what = "cancel" if cancel else "move"
    raise ToolError("policy_late_cancel",
                    f"Less than {hours} hours before the appointment: only staff can {what} it now. Call transfer_to_human "
                    f"now with reason «late {what}: appointment {a['id']}, {day_label(a['start'])}» and tell the customer "
                    f"a staff member will contact them. Do not promise that it will be {what}d.")


def check_booking(conn, ctx, pat: dict, slot: dict, moving: dict | None = None, force: bool = False) -> None:
    """Every rule for taking `slot`: a new booking, or moving appointment `moving` to it. The calendar (closures, leave,
    the doctor's hours), a same-time visit and an inactive file apply to everyone; staff skip the rest and may `force`
    past these three (a patient never can)."""
    force = force and ctx.staff
    if not force:
        _check_calendar(conn, slot)
        _check_file(pat)
    if ctx.staff:
        if not force:
            _check_overlap(conn, pat, slot, moving)
        return
    cfg = ctx.config
    if slot["start"] < lead_cutoff(ctx):
        raise ToolError("slot_too_soon", f"This slot starts in less than {cfg.policy('min_lead_minutes')} minutes: the "
                                         "clinic needs more notice. Offer a later slot.")
    if slot["start"][:10] >= horizon_end(ctx):
        raise ToolError("slot_too_far", f"The clinic books at most {cfg.policy('booking_horizon_days')} days ahead.")
    if not age_ok(cfg, slot["specialty"], pat.get("birth_date"), slot["start"]):
        raise ToolError("policy_age", _age_message(cfg, slot["specialty"]))
    if moving is None:
        _check_no_shows(conn, ctx, pat)
        _check_one_per_specialty(conn, ctx, pat, slot)
    _check_overlap(conn, pat, slot, moving)


def _check_calendar(conn, slot: dict) -> None:
    why = calendar.slot_reason(conn, slot["id"])
    if why:
        raise ToolError("slot_closed", f"The clinic calendar does not allow a visit at this time ({why}): the clinic or the "
                                       "doctor is off that day. Search again and offer another day.")


def _check_file(pat: dict) -> None:
    if pat and pat.get("status") == "inactive":
        raise ToolError("patient_inactive", "This patient's file is inactive: it cannot be booked. Call transfer_to_human.")


def _age_message(cfg, specialty: str) -> str:
    lim, name = cfg.policy("age_limits")[specialty], specialty.replace("_", " ").capitalize()
    if "min" in lim and "max" in lim:
        return f"{name} is only for patients aged {lim['min']} to {lim['max']} on the day of the visit."
    if "max" in lim:
        return f"{name} is only for patients under {lim['max'] + 1} on the day of the visit."
    return f"{name} is only for patients aged {lim['min']} or more on the day of the visit."


def _check_no_shows(conn, ctx, pat: dict) -> None:
    limit = int(ctx.config.policy("no_show_limit") or 0)
    missed = no_shows(conn, pat["id"], ctx.now) if limit else 0
    if limit and missed >= limit:
        raise ToolError("policy_no_show",
                        f"This patient missed {missed} visits in the last {NO_SHOW_WINDOW_DAYS} days: the clinic books them "
                        "through staff. Call transfer_to_human now (reason: booking after missed visits) and tell the "
                        "customer a staff member will contact them to book.")


def _check_one_per_specialty(conn, ctx, pat: dict, slot: dict) -> None:
    if may_hold_another(ctx.config, slot["specialty"]):
        return
    dup = active_in_specialty(conn, pat["id"], slot["specialty"], ctx.now)
    if dup:
        raise ToolError("policy_one_per_specialty",
                        f"Patient already has appointment {dup} in this specialty (one active per specialty). Call "
                        f"reschedule_appointment now with appointment_id={dup} and new_slot_id={slot['id']}: it only "
                        f"shows a card, the customer still decides. Tell them their existing appointment will be moved.")


def _check_overlap(conn, pat: dict, slot: dict, moving: dict | None) -> None:
    minutes = conn.execute("SELECT slot_minutes FROM doctors WHERE id=?", (slot["doctor_id"],)).fetchone()[0] or 30
    other = overlaps(conn, pat["id"], slot["start"], minutes, moving["id"] if moving else None)
    if other:
        raise ToolError("policy_overlap", f"The patient already has appointment {other['id']} at "
                                          f"{day_label(other['start'])}, at the same time. Offer another time.")
