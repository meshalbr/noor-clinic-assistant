"""Clinic setup from the dashboard (no settings file to edit): the clinic's facts, and its doctors' weekly schedules.

Facts (name, phone, hours, insurance, branches, prices, rules) are saved in the clinic's own database and applied at
once: the assistant's instructions, the "no invented numbers" check and the searchable fact articles all use the new
values from the next message (apply_profile). Prices are the numbers the assistant may quote; everything is checked
here before it is saved.

Doctors: name, specialty, branch, weekly schedule and appointment length. Free slots are made for the next weeks
from the schedule (top_up_slots, also run daily). Changing a schedule replaces only FUTURE FREE slots: a slot a
patient already booked is never touched.
"""

from __future__ import annotations

import json
import re
from datetime import date

from .clinic_tools.tools import DAYS, SPECIALTY_AR  # noqa: F401  (DAYS re-exported: the schedule keys live in tools.py)
from .core.config import DEFAULTS

DAYS_AR = {"sat": "السبت", "sun": "الأحد", "mon": "الاثنين", "tue": "الثلاثاء", "wed": "الأربعاء", "thu": "الخميس", "fri": "الجمعة"}
TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
SLUGISH = re.compile(r"^[a-z0-9_-]{1,30}$")
HORIZON_DAYS = DEFAULTS["policies"]["booking_horizon_days"]   # a clinic's own value: clinic_tools/calendar.horizon_days


class SetupError(ValueError):
    """Shown to the clinic owner as is (Arabic)."""


def _text(v, field: str, max_len: int, required: bool = False) -> str:
    s = str(v or "").strip()
    if required and not s:
        raise SetupError(f"«{field}» مطلوب.")
    if len(s) > max_len:
        raise SetupError(f"«{field}» طويل جدًا (الحد {max_len} حرف).")
    return s


# ---------------------------------------------------------------------------------------------------- facts
def clean_profile(p: dict) -> dict:
    """The clinic's facts as typed in the dashboard, checked. Raises SetupError with a message for the owner.
    Optional parts (has_emergency_dept, insurance_companies) are kept only when the form sends them, so an older
    dashboard never resets them."""
    out = {
        "name": _text(p.get("name"), "اسم العيادة", 80, True),
        "name_en": _text(p.get("name_en"), "الاسم بالإنجليزي", 80),
        "city": _text(p.get("city"), "المدينة", 40),
        "phone": _text(p.get("phone"), "رقم الهاتف", 20, True),
        "emergency": _text(p.get("emergency") or "997", "رقم الطوارئ", 10),
        "moh_line": _text(p.get("moh_line") or "937", "رقم وزارة الصحة", 10),
        "website": _text(p.get("website"), "الموقع", 120),
        "hours": _text(p.get("hours"), "أوقات الدوام", 600, True),
        "insurance": _text(p.get("insurance"), "التأمين", 600),
    }
    if out["website"] and not HTTPS.match(out["website"]):
        raise SetupError("الموقع لازم يبدأ بـ https://")
    branches, seen = [], set()
    for b in (p.get("branches") or [])[:20]:
        branch = _branch(b)
        if branch["id"] in seen:
            raise SetupError(f"رمز الفرع «{branch['id']}» مكرر.")
        seen.add(branch["id"])
        branches.append(branch)
    if not branches:
        raise SetupError("أضف فرعًا واحدًا على الأقل.")
    prices = []
    for pr in (p.get("prices") or [])[:60]:
        item = _text(pr.get("item"), "اسم الخدمة", 80, True)
        try:
            price = float(str(pr.get("price")).replace(",", ""))
        except ValueError:
            raise SetupError(f"سعر «{item}» لازم يكون رقمًا.") from None
        if not 0 <= price <= 100000:
            raise SetupError(f"سعر «{item}» غير منطقي.")
        prices.append({"item": item, "price": int(price) if price == int(price) else price})
    out["branches"], out["prices"] = branches, prices
    out["rules"] = [_text(r, "تعليمة", 300) for r in (p.get("rules") or [])[:20] if str(r or "").strip()]
    if "has_emergency_dept" in p:
        out["has_emergency_dept"] = p["has_emergency_dept"] in (True, 1, "1", "true", "on")
    if "insurance_companies" in p:
        out["insurance_companies"] = [_insurer(x) for x in (p.get("insurance_companies") or [])[:60] if str(x.get("name") or "").strip()]
    return out


HTTPS = re.compile(r"^https://[^\s<>\"'`]+$")
PHONE = re.compile(r"^[0-9٠-٩+\- ]{3,20}$")


def _branch(b: dict) -> dict:
    """One branch: id, name, address, and optionally its map link (https, kept in replies) and its own phone."""
    bid = _text(b.get("id"), "رمز الفرع", 30, True).lower()
    if not SLUGISH.match(bid):
        raise SetupError("رمز الفرع: حروف إنجليزية صغيرة وأرقام فقط، مثل north")
    out = {"id": bid, "name": _text(b.get("name"), "اسم الفرع", 60, True), "address": _text(b.get("address"), "عنوان الفرع", 200)}
    map_url, phone = _text(b.get("map_url"), "رابط الخريطة", 300), _text(b.get("phone"), "هاتف الفرع", 20)
    if map_url and not HTTPS.match(map_url):
        raise SetupError(f"رابط خريطة «{out['name']}» لازم يبدأ بـ https://")
    if phone and not PHONE.match(phone):
        raise SetupError(f"هاتف «{out['name']}»: أرقام فقط.")
    return out | ({"map_url": map_url} if map_url else {}) | ({"phone": phone} if phone else {})


def _insurer(x: dict) -> dict:
    """One insurance company: its name, other names patients use (comma separated or a list), and a short note."""
    aliases = x.get("aliases") or []
    if isinstance(aliases, str):
        aliases = re.split(r"[,،]", aliases)
    return {"name": _text(x.get("name"), "اسم شركة التأمين", 60, True),
            "aliases": [_text(a, "اسم آخر للشركة", 40) for a in aliases[:10] if str(a or "").strip()],
            "note": _text(x.get("note"), "ملاحظة التأمين", 200)}


def load_profile(store) -> dict | None:
    raw = store.setting("clinic_profile", "")
    return json.loads(raw) if raw else None


def save_profile(store, profile: dict, by: str) -> None:
    store.set_setting("clinic_profile", json.dumps(profile, ensure_ascii=False))
    with store.db() as c:
        store.audit(c, by, "clinic_profile_updated", None, {"prices": len(profile["prices"]), "branches": len(profile["branches"])})


def apply_profile(cfg, bot, library, store, profile: dict | None) -> None:
    """Facts from the dashboard win over the settings file; every part that reads them is refreshed at once."""
    if profile:
        cfg.raw["clinic"].update(profile)
    bot.refresh()
    library.set_config_articles(cfg.articles() + [cfg.doctors_article(store)])


# ---------------------------------------------------------------------------------------------------- doctors
def clean_schedule(s: dict) -> dict:
    """{"sat": [["09:00", "12:00"], ["16:00", "21:00"]], ...}: up to 4 periods a day, start before end, no overlap."""
    out = {}
    for day, periods in (s or {}).items():
        if day not in DAYS:
            raise SetupError("يوم غير معروف في الجدول.")
        clean = []
        for per in (periods or [])[:4]:
            a, b = (str(x).strip() for x in per)
            if not (TIME.match(a) and TIME.match(b)) or a >= b:
                raise SetupError(f"وقت غير صحيح يوم {DAYS_AR[day]}: {a} - {b}")
            clean.append([a, b])
        clean.sort()
        for (a1, b1), (a2, b2) in zip(clean, clean[1:]):
            if a2 < b1:
                raise SetupError(f"فترتان متداخلتان يوم {DAYS_AR[day]}.")
        if clean:
            out[day] = clean
    return out


def clean_doctor(d: dict, branch_ids: set[str], specialties: dict | None = None) -> dict:
    """`specialties`: the clinic's list (clinic_tools.search.specialties(cfg)), its own ones included."""
    spec = str(d.get("specialty") or "")
    if spec not in (specialties or SPECIALTY_AR):
        raise SetupError("اختر التخصص من القائمة.")
    branch = str(d.get("branch") or "")
    if branch not in branch_ids:
        raise SetupError("اختر فرعًا من فروع العيادة.")
    minutes = int(d.get("slot_minutes") or 30)
    if minutes not in (10, 15, 20, 30, 40, 45, 60, 90):
        raise SetupError("مدة الموعد: 10، 15، 20، 30، 40، 45، 60 أو 90 دقيقة.")
    gender = str(d.get("gender") or "") or None
    if gender not in (None, "female", "male"):
        raise SetupError("الجنس: طبيب أو طبيبة.")
    return {"name": _text(d.get("name"), "اسم الطبيب", 60, True), "specialty": spec, "branch": branch,
            "slot_minutes": minutes, "schedule": clean_schedule(d.get("schedule") or {}), "active": 1 if d.get("active", True) else 0,
            "gender": gender, "title": _text(d.get("title"), "اللقب", 40) or None, "fee": _fee(d.get("fee"))}


def _fee(v) -> float | None:
    """The doctor's own visit fee (empty = the clinic's price list applies). The assistant may quote it."""
    if v in (None, ""):
        return None
    try:
        fee = float(str(v).replace(",", ""))
    except ValueError:
        raise SetupError("سعر الكشف لازم يكون رقمًا.") from None
    if not 0 <= fee <= 100000:
        raise SetupError("سعر الكشف غير منطقي.")
    return fee


def save_doctor(store, doc: dict, doctor_id: int | None, by: str) -> int:
    with store.tx() as c:
        if doctor_id:
            if not c.execute("SELECT 1 FROM doctors WHERE id=?", (doctor_id,)).fetchone():
                raise SetupError("الطبيب غير موجود.")
            c.execute("UPDATE doctors SET name=?, specialty=?, branch=?, slot_minutes=?, schedule=?, active=?, gender=?, title=?, fee=? WHERE id=?",
                      (doc["name"], doc["specialty"], doc["branch"], doc["slot_minutes"], json.dumps(doc["schedule"]), doc["active"],
                       doc.get("gender"), doc.get("title"), doc.get("fee"), doctor_id))
        else:
            doctor_id = c.execute("INSERT INTO doctors(name, specialty, branch, slot_minutes, schedule, active, gender, title, fee) "
                                  "VALUES (?,?,?,?,?,?,?,?,?)", (doc["name"], doc["specialty"], doc["branch"], doc["slot_minutes"],
                                                                json.dumps(doc["schedule"]), doc["active"], doc.get("gender"),
                                                                doc.get("title"), doc.get("fee"))).lastrowid
        # Future FREE slots are rebuilt only when a weekly schedule is given, or removed when the doctor stops taking
        # bookings. A doctor saved without a schedule keeps the slots they have (found in review: saving a doctor whose
        # slots came from an import, not from a schedule, would have wiped them). Booked slots are never touched.
        if doc["schedule"] or not doc["active"]:
            from .clinic_tools.calendar import drop_free_slots   # here: calendar.py imports this module
            drop_free_slots(c, [doctor_id])   # a plain DELETE failed (500) once a cancelled visit pointed to a free slot
        store.audit(c, by, "doctor_saved", None, {"doctor": doctor_id})
    top_up_slots(store, doctor_id=doctor_id)
    return doctor_id


def top_up_slots(store, days: int | None = None, doctor_id: int | None = None, today: date | None = None) -> int:
    """Free slots for the next `days` days (default: the clinic's booking horizon) from each active doctor's hours,
    closures and special hours included (clinic_tools/calendar.py). Only adds what is missing. Booked visits the
    calendar no longer allows (a doctor switched off, hours changed) are put on the staff list with an alert."""
    from .clinic_tools import calendar   # here: calendar.py imports this module
    added = calendar.generate_slots(store, days, doctor_id, today)
    calendar.flag_conflicts(store)
    return added
