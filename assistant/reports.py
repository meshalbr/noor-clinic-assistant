"""Owner reports (dashboard > التقارير): what the assistant did for the clinic in the last N days, from the clinic's
own records only. The money figure is an ESTIMATE and is labelled so: bookings made by the assistant x the clinic's
average paid visit price (from its own price list). The money report splits it: bookings made after hours (the clinic
would likely have lost them), cancelled slots refilled from the waiting list, calls answered, missed calls texted back,
and staff time saved (conversations finished without staff x reports.minutes_per_conversation, default 3)."""

from __future__ import annotations

import json
import time
from datetime import datetime

from .core.store import RIYADH
from .hours import is_open

KEPT = "status NOT IN ('cancelled', 'late_cancel', 'no_show')"   # appointments that still count


def _after_hours(cfg, ts: float) -> bool:
    return not is_open(cfg, ts)


def compute(store, cfg, days: int = 30) -> dict:
    since = time.time() - days * 86400
    rc = cfg.raw.get("reports") or {}
    open_from, open_to = rc.get("open_from", "09:00"), rc.get("open_to", "21:00")
    with store.db() as c:
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0] or 0   # noqa: E731
        convs = c.execute("SELECT created_at FROM conversations WHERE kind='customer' AND user_messages>0 AND created_at>=?", (since,)).fetchall()
        # a booking later cancelled or missed brought the clinic nothing: not counted as value
        made = [r[0] for r in c.execute(f"SELECT created_at FROM appointments WHERE source='assistant' AND created_at>=? AND {KEPT}", (since,))]
        booked = len(made)
        changes = {e: q("SELECT COUNT(*) FROM audit WHERE event=? AND at>=?", "confirmed:" + e, since)
                   for e in ("book_appointment", "cancel_appointment", "reschedule_appointment")}
        handoffs = q("SELECT COUNT(*) FROM handoffs WHERE created_at>=?", since)
        reminders = q("SELECT COUNT(*) FROM appointments WHERE reminder_sent>=?", since)
        confirmed = q("SELECT COUNT(*) FROM appointments WHERE confirmed_at>=?", since)
        # refilled = a waiting-list offer the patient took: their kept appointment now holds the offered slot. Taken as a
        # move (appointment older than the offer) it is not in `booked`, so it adds to the value; a new booking already did.
        refilled, moved_in = c.execute(
            "SELECT COUNT(*), COALESCE(SUM(a.created_at<o.at), 0) FROM waitlist_offers o JOIN waitlist w ON w.id=o.entry_id "
            f"JOIN appointments a ON a.slot_id=o.slot_id AND a.patient_id=w.patient_id WHERE o.at>=? AND a.{KEPT}", (since,)).fetchone()
        calls = {r[0]: r[1] for r in c.execute("SELECT source || ':' || outcome, COUNT(*) FROM calls WHERE at>=? GROUP BY 1", (since,))}
        ms = [json.loads(r[0]).get("ms") for r in c.execute("SELECT meta FROM messages WHERE role='assistant' AND at>=? AND meta LIKE '%\"ms\"%'", (since,))]
    ms = [m for m in ms if isinstance(m, (int, float))]
    after = sum(1 for (t,) in convs if _after_hours(cfg, t))
    by_hour = [0] * 24
    for (t,) in convs:
        by_hour[datetime.fromtimestamp(t, RIYADH).hour] += 1
    paid = [p["price"] for p in cfg.clinic.get("prices") or [] if p.get("price")]
    avg_price = round(sum(paid) / len(paid)) if paid else 0
    booked_after = sum(1 for t in made if _after_hours(cfg, t))
    answered = sum(v for k, v in calls.items() if k.startswith("answered:"))
    textbacks = sum(v for k, v in calls.items() if k.endswith(":textback"))
    minutes_each = float(rc.get("minutes_per_conversation", 3))
    value = (booked + moved_in) * avg_price
    fee = float(rc.get("subscription", 0) or 0) * days / 30
    return {
        "days": days,
        "conversations": len(convs),
        "after_hours": after,
        "booked_by_assistant": booked,
        "cancelled_by_patients": changes["cancel_appointment"],
        "moved_by_patients": changes["reschedule_appointment"],
        "handoffs": handoffs,
        "reminders_sent": reminders,
        "attendance_confirmed": confirmed,
        "slots_refilled": refilled,
        "reply_seconds": round(sorted(ms)[len(ms) // 2] / 1000, 1) if ms else None,   # median: one slow reply does not skew it
        "by_hour": by_hour,
        "avg_visit_price": avg_price,
        "estimated_value": value,
        # the money report: where the value came from (estimates, from the clinic's own records and prices)
        "booked_after_hours": booked_after,
        "value_after_hours": booked_after * avg_price,
        "value_refilled": refilled * avg_price,
        "calls_answered": answered,
        "calls_booked": calls.get("answered:booked", 0),
        "missed_calls_texted": textbacks,
        "staff_hours_saved": round(max(len(convs) - handoffs, 0) * minutes_each / 60, 1),
        "minutes_per_conversation": minutes_each,
        "subscription_for_period": round(fee),
        "return_per_riyal": round(value / fee, 1) if fee else None,
        "hours_note": f"خارج الدوام = قبل {open_from} أو بعد {open_to} أو يوم الإغلاق",
    }
