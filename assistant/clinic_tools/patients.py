"""Patient files: validation per ID kind, creating files (staff, CSV import, chat registration), family links, the
sender's phone as an HMAC hash, and who a verified conversation may act for.

Rules kept here, for every way a file is made:
- an ID number is unique; an existing file is never changed or taken over by registering again
- a passport keeps its letters; a child without any ID gets a generated file number (id_type 'none')
- a guardian acts for a child only up to policies.dependant_max_age; other relatives are linked by staff only
- phone numbers are compared as HMAC hashes with the server's secret (settings.phone_secret), never in clear
The chat tools register_patient and add_dependant are in clinic_tools/intake_tools.py.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import re
import secrets
from datetime import date

from ..core.store import now_riyadh
from ..core.text import ID_KINDS, clean_input, fold_digits, id_kind
from .conv_state import pending, set_pending  # noqa: F401 (the conversation's identity steps, re-exported)

STATUSES = ("active", "pending", "inactive")
RELATIONS = ("child", "spouse", "parent", "worker", "other")
KIND_AR = {"national": "هوية وطنية", "iqama": "إقامة", "border": "رقم حدود", "gcc": "هوية خليجية", "passport": "جواز سفر",
           "none": "رقم ملف (بدون هوية)"}
GENDERS = {"male": "male", "m": "male", "ذكر": "male", "female": "female", "f": "female", "أنثى": "female", "انثى": "female"}



class PatientError(ValueError):
    """Input that cannot become a patient file; the message is for staff (Arabic) and is safe to show."""


# ------------------------------------------------------------------------------------------------ small helpers
def normal_id(s: str) -> str:
    """An ID as stored: ASCII digits and capital letters only (a passport keeps its letters)."""
    return "".join(ch for ch in fold_digits(s or "").upper() if ch.isascii() and ch.isalnum())


def normal_phone(s: str) -> str | None:
    """A Saudi mobile as 05XXXXXXXX, any other country as +<digits>; None when it is no mobile number."""
    raw = fold_digits(s or "").strip()
    d = "".join(ch for ch in raw if ch.isdigit())
    if d.startswith("00"):
        d, raw = d[2:], "+" + d[2:]
    if d.startswith("9665") and len(d) == 12:
        return "0" + d[3:]
    if re.fullmatch(r"05\d{8}", d) or re.fullmatch(r"5\d{8}", d):
        return "0" + d[-9:]
    return "+" + d if raw.startswith("+") and 8 <= len(d) <= 15 and not d.startswith("966") else None


def hash_phone(conn, phone: str) -> str:
    """HMAC of the phone's digits with this server's secret: 0551234567, +966551234567 and 966551234567 match."""
    digits = "".join(ch for ch in fold_digits(phone or "") if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("05") and len(digits) == 10:
        digits = "966" + digits[1:]
    row = conn.execute("SELECT value FROM settings WHERE key='phone_secret'").fetchone()
    secret = row["value"] if row else ""
    if not secret:
        secret = secrets.token_hex(32)
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('phone_secret', ?)", (secret,))
        secret = conn.execute("SELECT value FROM settings WHERE key='phone_secret'").fetchone()["value"]
    return hmac.new(secret.encode(), digits.encode(), hashlib.sha256).hexdigest()


def age_on(birth: str, day: date) -> int:
    b = date.fromisoformat(birth)
    return day.year - b.year - ((day.month, day.day) < (b.month, b.day))


def parse_date(s: str) -> str:
    s = fold_digits(clean_input(str(s or ""))).replace("/", "-").replace(".", "-")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s) or re.fullmatch(r"(\d{1,2})-(\d{1,2})-(\d{4})", s)
    if not m:
        raise PatientError("تاريخ الميلاد بالشكل 1990-01-31")
    y, mo, d = (m[1], m[2], m[3]) if len(m[1]) == 4 else (m[3], m[2], m[1])
    try:
        out = date(int(y), int(mo), int(d))
    except ValueError:
        raise PatientError("تاريخ الميلاد غير صحيح") from None
    if out > now_riyadh().date() or out.year < 1900:
        raise PatientError("تاريخ الميلاد غير صحيح")
    return out.isoformat()


# ------------------------------------------------------------------------------------------------ validation
def clean_patient(data: dict, *, kinds=ID_KINDS, need_phone: bool = False, full_name: bool = False) -> dict:
    """A patient's fields checked and normalised. Raises PatientError with a message staff can read."""
    name = clean_input(str(data.get("name") or ""))[:80]
    if len(name) < 3 or (full_name and len(name.split()) < 2):
        raise PatientError("الاسم الكامل مطلوب (الاسم الأول واسم العائلة)")
    number = normal_id(str(data.get("national_id") or ""))
    kind = str(data.get("id_type") or "").strip() or (id_kind(number) if number else "none")
    if not kind:
        raise PatientError("رقم الهوية غير صحيح (هوية أو إقامة 10 أرقام، أو رقم جواز)")
    if kind not in ID_KINDS or kind not in kinds:
        raise PatientError("نوع الهوية غير مقبول: " + str(kind))
    if kind != "none" and id_kind(number) != kind and not (kind == "gcc" and re.fullmatch(r"\d{8,15}", number)):
        raise PatientError(f"رقم {KIND_AR[kind]} غير صحيح")
    if kind == "none":
        number = ""
    phone = normal_phone(str(data.get("phone") or "")) if data.get("phone") else None
    if data.get("phone") and not phone:
        raise PatientError("رقم الجوال غير صحيح (مثل 0551234567 أو +97150...)")
    if need_phone and not phone:
        raise PatientError("رقم الجوال مطلوب")
    gender = GENDERS.get(str(data.get("gender") or "").strip().lower()) if data.get("gender") else None
    if data.get("gender") and not gender:
        raise PatientError("الجنس: ذكر أو أنثى")
    status = str(data.get("status") or "active")
    if status not in STATUSES:
        raise PatientError("الحالة: active أو pending أو inactive")
    return {"name": name, "id_type": kind, "national_id": number, "phone": phone, "birth_date": parse_date(data.get("birth_date")),
            "gender": gender, "status": status}


def create_patient(conn, p: dict, guardian_id: int | None = None, relation: str | None = None) -> int:
    """Insert one cleaned file (clean_patient). Raises PatientError if the ID already has a file. p["demo"]: a made-up
    file of the demo clinic, the only kind whose code demo mode shows on screen (core/store.py)."""
    number = p["national_id"] or file_number(conn)
    if conn.execute("SELECT 1 FROM patients WHERE national_id=?", (number,)).fetchone():
        raise PatientError("هذا الرقم له ملف من قبل")
    cur = conn.execute("INSERT INTO patients(national_id, id_type, name, phone, phone_hash, birth_date, gender, status, "
                       "guardian_id, relation, demo) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (number, p["id_type"], p["name"], p["phone"], hash_phone(conn, p["phone"]) if p["phone"] else None,
                        p["birth_date"], p["gender"], p["status"], guardian_id, relation, int(bool(p.get("demo")))))
    return cur.lastrowid


def file_number(conn) -> str:
    """A file number for a patient with no ID (a newborn): «N» + 8 digits, unique."""
    while True:
        n = "N" + "".join(secrets.choice("0123456789") for _ in range(8))
        if not conn.execute("SELECT 1 FROM patients WHERE national_id=?", (n,)).fetchone():
            return n


def link_dependant(conn, patient_id: int, guardian_id: int, relation: str) -> None:
    if relation not in RELATIONS:
        raise PatientError("صلة القرابة: " + "، ".join(RELATIONS))
    g = conn.execute("SELECT id, guardian_id FROM patients WHERE id=?", (guardian_id,)).fetchone()
    if not g or guardian_id == patient_id or g["guardian_id"] == patient_id:
        raise PatientError("ولي الأمر غير صحيح")
    if not conn.execute("UPDATE patients SET guardian_id=?, relation=? WHERE id=?", (guardian_id, relation, patient_id)).rowcount:
        raise PatientError("المراجع غير موجود")


# ------------------------------------------------------------------------------------------------ CSV import
COLUMNS = {"national_id": ("national_id", "id_number", "id", "رقم الهوية", "الهوية"), "id_type": ("id_type", "نوع الهوية"),
           "name": ("name", "الاسم"), "phone": ("phone", "mobile", "الجوال", "رقم الجوال"),
           "birth_date": ("birth_date", "dob", "تاريخ الميلاد"), "gender": ("gender", "الجنس"),
           "guardian": ("guardian_national_id", "guardian", "هوية ولي الأمر"), "relation": ("relation", "صلة القرابة")}


UNKNOWN_BIRTH = "1900-01-01"   # an imported file with no usable birth date: pending until reception fills it in. The
                               # far-past date fails safe: no guardian rights over it, no pediatrics booking


def hijri_to_gregorian(y: int, m: int, d: int) -> str | None:
    """An Umm al-Qura date as YYYY-MM-DD when the optional `hijridate` package is installed (never guessed)."""
    try:
        from hijridate import Hijri
        return Hijri(y, m, d).to_gregorian().isoformat()
    except Exception:   # not installed, or not a real Hijri date
        return None


def _import_fixes(get: dict) -> list[str]:
    """What old clinic systems often export and a file can still be made from: a landline or broken phone (imported
    without it), an empty or Hijri birth date (imported pending, or converted). Changes `get`; returns the warnings."""
    warn = []
    if get["phone"] and not normal_phone(get["phone"]):
        warn.append("الرقم ليس جوال (أرضي أو ناقص): الملف دخل بدون جوال، وما يستقبل رمز التحقق حتى تضيفوا جواله")
        get["phone"] = ""
    raw = fold_digits(get["birth_date"]).replace("/", "-").replace(".", "-").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw) or re.fullmatch(r"(\d{1,2})-(\d{1,2})-(\d{4})", raw)
    ymd = ((int(m[1]), int(m[2]), int(m[3])) if len(m[1]) == 4 else (int(m[3]), int(m[2]), int(m[1]))) if m else None
    if not raw:
        warn.append("تاريخ الميلاد فاضي: الملف دخل «بانتظار الاستقبال»، أكملوه من صفحة المراجعين")
        get.update(birth_date=UNKNOWN_BIRTH, status="pending")
    elif ymd and 1300 <= ymd[0] <= 1500:   # a Hijri year: Saudi systems often export these
        greg = hijri_to_gregorian(*ymd)
        if greg:
            warn.append(f"تاريخ الميلاد هجري ({raw}): حُوّل إلى {greg}")
            get["birth_date"] = greg
        else:
            warn.append(f"تاريخ الميلاد هجري ({raw}): الملف دخل «بانتظار الاستقبال»، اكتبوا الميلادي من صفحة المراجعين")
            get.update(birth_date=UNKNOWN_BIRTH, status="pending")
    return warn


def import_csv(store, text: str, by: str) -> dict:
    """Files from a CSV export (first row = column names, English or Arabic). Good rows are added, bad rows reported
    with their line number; an ID that already has a file is never changed. Guardians are matched by their ID. A row
    with a landline, an empty or a Hijri birth date is still added, with a warning (_import_fixes).
    The callers (api/patients.py, cli.py) refuse an import while the clinic is in demo mode (Config.demo_refusal)."""
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    pick = {k: next((h for h in (rows[0].keys() if rows else []) if h and h.strip().lower() in names), None)
            for k, names in COLUMNS.items()}
    created, errors, warnings = 0, [], []
    ordered = sorted(enumerate(rows, start=2), key=lambda r: bool(pick["guardian"] and (r[1].get(pick["guardian"]) or "").strip()))
    with store.tx() as c:
        for line, r in ordered:
            get = {k: (r.get(h) or "").strip() if h else "" for k, h in pick.items()}
            try:
                warn = _import_fixes(get)
                p = clean_patient(get)
                guardian = None
                if get["guardian"]:
                    g = c.execute("SELECT id FROM patients WHERE national_id=?", (normal_id(get["guardian"]),)).fetchone()
                    if not g:
                        raise PatientError("ولي الأمر غير موجود")
                    guardian = g["id"]
                create_patient(c, p, guardian, (get["relation"] or "child") if guardian else None)
                created += 1
                warnings += [{"line": line, "warning": w} for w in warn]
            except PatientError as e:
                errors.append({"line": line, "error": str(e)})
        store.audit(c, by, "patients_imported", None, {"created": created, "errors": len(errors), "warnings": len(warnings)})
    return {"created": created, "errors": sorted(errors, key=lambda e: e["line"]),
            "warnings": sorted(warnings, key=lambda w: w["line"])}


# ------------------------------------------------------------------------------------------------ lookups
def find_by_phone_hash(store, h: str) -> list[dict]:
    """Files (not inactive) whose phone is this hashed phone. Hashes missing on older files are filled in first."""
    with store.tx() as c:
        for r in c.execute("SELECT id, phone FROM patients WHERE phone IS NOT NULL AND phone_hash IS NULL").fetchall():
            c.execute("UPDATE patients SET phone_hash=? WHERE id=?", (hash_phone(c, r["phone"]), r["id"]))
        return [dict(r) for r in c.execute("SELECT id, name, phone_hash FROM patients WHERE phone_hash=? AND status!='inactive' "
                                           "ORDER BY id", (h,))]


def allowed_ids(conn, cfg, pid: int, today: date) -> list[int]:
    """The patient and the people registered under them: children up to dependant_max_age, relatives staff linked."""
    out = [pid]
    for r in conn.execute("SELECT id, birth_date, relation, status FROM patients WHERE guardian_id=?", (pid,)):
        if r["status"] == "inactive":
            continue
        if r["relation"] in (None, "child") and age_on(r["birth_date"], today) > cfg.policy("dependant_max_age"):
            continue   # a son who turned 18 verifies with his own phone
        out.append(r["id"])
    return out


def masked(p: dict) -> dict:
    """A file for a list on screen: the ID and the phone shown by their last digits only."""
    out = dict(p)
    out["national_id"] = "•••" + (p.get("national_id") or "")[-4:]
    out["phone"] = "•••" + p["phone"][-2:] if p.get("phone") else None
    out.pop("phone_hash", None)
    return out
