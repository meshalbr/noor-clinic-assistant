"""Changes to the clinic calendar from the dashboard (api/calendar.py): closures and special hours, checked, saved and
applied to the free slots at once; and the calendar as a fact the assistant may quote. Reading: calendar.py."""

from __future__ import annotations

import json
import time
from datetime import date

from ..clinic_setup import SetupError, _text, clean_schedule
from ..core.store import now_riyadh
from .calendar import _doctors_in, drop_free_slots, ensure, generate_slots

SCOPES = ("clinic", "branch", "doctor")
MAX_DAYS = 120                     # one closure or override: at most this long (a typo like 2072 is refused)


# ------------------------------------------------------------------------------------------------ changes
def _dates(v: dict) -> tuple[str, str]:
    try:
        a, b = date.fromisoformat(str(v.get("date_from"))), date.fromisoformat(str(v.get("date_to") or v.get("date_from")))
    except ValueError:
        raise SetupError("التاريخ لازم يكون بالشكل 2027-03-20.") from None
    if b < a:
        raise SetupError("تاريخ النهاية قبل تاريخ البداية.")
    if b < now_riyadh().date():
        raise SetupError("هذي التواريخ انتهت.")
    if (b - a).days >= MAX_DAYS:
        raise SetupError(f"المدة طويلة (الحد {MAX_DAYS} يوم).")
    return a.isoformat(), b.isoformat()


def clean_closure(v: dict, branch_ids: set[str], doctor_ids: set[int]) -> dict:
    scope, ref = str(v.get("scope") or "clinic"), v.get("ref")
    if scope not in SCOPES:
        raise SetupError("اختر: العيادة كلها، فرع، أو طبيب.")
    if scope == "branch" and ref not in branch_ids:
        raise SetupError("اختر فرعًا من فروع العيادة.")
    if scope == "doctor" and not (str(ref).isdigit() and int(ref) in doctor_ids):
        raise SetupError("اختر الطبيب.")
    date_from, date_to = _dates(v)
    return {"date_from": date_from, "date_to": date_to, "scope": scope, "ref": None if scope == "clinic" else str(ref),
            "reason": _text(v.get("reason"), "السبب", 80)}


def clean_override(v: dict, branch_ids: set[str], doctor_ids: set[int]) -> dict:
    doctor_id, branch = v.get("doctor_id") or None, v.get("branch") or None
    if doctor_id is not None and not (str(doctor_id).isdigit() and int(doctor_id) in doctor_ids):
        raise SetupError("اختر الطبيب.")
    if branch is not None and branch not in branch_ids:
        raise SetupError("اختر فرعًا من فروع العيادة.")
    date_from, date_to = _dates(v)
    return {"doctor_id": int(doctor_id) if doctor_id else None, "branch": None if doctor_id else branch,
            "date_from": date_from, "date_to": date_to, "schedule": clean_schedule(v.get("schedule") or {}),
            "label": _text(v.get("label"), "الاسم", 60, True), "hours_text": _text(v.get("hours_text"), "نص الأوقات", 300)}


def add_closure(store, closure: dict, by: str) -> dict:
    """Save a cleaned closure: free slots in its dates go, booked ones stay and join the staff list."""
    ensure(store)
    with store.tx() as c:
        cid = c.execute("INSERT INTO closures(date_from, date_to, scope, ref, reason, by, created_at) VALUES (?,?,?,?,?,?,?)",
                        (closure["date_from"], closure["date_to"], closure["scope"], closure["ref"], closure["reason"], by,
                         time.time())).lastrowid
        removed = drop_free_slots(c, _doctors_in(c, closure, True), closure["date_from"], closure["date_to"])
        store.audit(c, by, "closure_added", None, {"id": cid, "scope": closure["scope"], "removed_free_slots": removed})
    return {"id": cid, "removed": removed}


def delete_closure(store, closure_id: int, by: str) -> bool:
    """The days open again: slots come back from the schedules (a slot blocked by the closure stays blocked)."""
    ensure(store)
    with store.tx() as c:
        gone = c.execute("DELETE FROM closures WHERE id=?", (closure_id,)).rowcount
        store.audit(c, by, "closure_deleted", None, {"id": closure_id})
    generate_slots(store)
    return bool(gone)


def add_override(store, override: dict, by: str) -> dict:
    """Save cleaned special hours: the covered doctors' free slots in its dates are rebuilt from the new hours."""
    if not override["schedule"]:
        raise SetupError("أدخل أوقات يوم واحد على الأقل (للإغلاق الكامل استخدم «إغلاق»).")
    ensure(store)
    with store.tx() as c:
        oid = c.execute("INSERT INTO schedule_overrides(doctor_id, branch, date_from, date_to, schedule, label, hours_text) "
                        "VALUES (?,?,?,?,?,?,?)", (override["doctor_id"], override["branch"], override["date_from"],
                                                   override["date_to"], json.dumps(override["schedule"]), override["label"],
                                                   override["hours_text"])).lastrowid
        store.audit(c, by, "special_hours_added", None, {"id": oid, "label": override["label"]})
    return {"id": oid, "removed": _rebuild(store, {**override, "id": oid})}


def delete_override(store, override_id: int, by: str) -> bool:
    ensure(store)
    with store.db() as c:
        row = c.execute("SELECT * FROM schedule_overrides WHERE id=?", (override_id,)).fetchone()
    if not row:
        return False
    with store.tx() as c:
        c.execute("DELETE FROM schedule_overrides WHERE id=?", (override_id,))
        store.audit(c, by, "special_hours_deleted", None, {"id": override_id})
    _rebuild(store, dict(row))
    return True


def _rebuild(store, rule: dict) -> int:
    """Free slots of the doctors an override covers are made again for its dates from whatever now applies."""
    ensure(store)
    with store.tx() as c:
        removed = drop_free_slots(c, _doctors_in(c, rule, False), rule["date_from"], rule["date_to"])
    generate_slots(store)
    return removed


def listing(store) -> dict:
    """Closures and special hours still to come, for the dashboard."""
    ensure(store)
    today = now_riyadh().date().isoformat()
    with store.db() as c:
        closures = [dict(r) for r in c.execute("SELECT * FROM closures WHERE date_to>=? ORDER BY date_from", (today,))]
        overrides = [dict(r) for r in c.execute("SELECT * FROM schedule_overrides WHERE date_to>=? ORDER BY date_from", (today,))]
    for o in overrides:
        o["schedule"] = json.loads(o["schedule"])
    return {"closures": closures, "overrides": overrides}


# ------------------------------------------------------------------------------------------------ what Noor says
def special_hours_text(store, branch_names: dict) -> str:
    """Closures and special hours still to come, as one fact the assistant may quote (added to the hours article)."""
    now = listing(store)
    parts = []
    for c in now["closures"]:
        if c["scope"] != "doctor":
            where = "العيادة" if c["scope"] == "clinic" else branch_names.get(c["ref"], c["ref"])
            parts.append(f"{where} مغلق{'ة' if c['scope'] == 'clinic' else ''} من {c['date_from']} إلى {c['date_to']}"
                         + (f" ({c['reason']})" if c["reason"] else "") + ".")
    for o in now["overrides"]:
        if o["hours_text"]:
            parts.append(f"{o['label']} من {o['date_from']} إلى {o['date_to']}: {o['hours_text']}")
    return " ".join(parts)


def with_special_hours(store, articles: list[dict], branch_names: dict) -> list[dict]:
    """The fact articles with the calendar added to «hours». Safe to call again: the base text is kept aside."""
    extra = special_hours_text(store, branch_names)
    out = []
    for a in articles:
        if a.get("id") == "hours":
            base = a.get("base_text", a["text"])
            a = {**a, "base_text": base, "text": (base + " " + extra).strip()}
        out.append(a)
    return out


def hours_text(store, cfg) -> str:
    """The clinic's hours as the hours article states them: the hours line plus closures and special hours to come
    (the quick «أوقات الدوام» button says exactly this)."""
    names = {b["id"]: b["name"] for b in cfg.clinic["branches"]}
    return with_special_hours(store, [{"id": "hours", "text": cfg.clinic["hours"]}], names)[0]["text"]
