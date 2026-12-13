"""The chat tools that open files: register_patient (a new patient) and add_dependant (a guardian's child).

Both are change tools: check() writes the summary card from the data, execute() runs only after the customer's
Confirm (ai/actions.py). register_patient also needs the mobile proven first: ai/intake.py sends the code (or takes
the WhatsApp sender as proof) and shows this card only after that. The ID number never comes from the model: the server
took it out of the customer's message (ai/intake.py) and kept it in patients.id_pending.

Same summary whether the ID already has a file or not. At execute an existing ID is never changed or taken over:
nothing is created and reception gets a hand-off.
"""

from __future__ import annotations

import json
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from .patients import KIND_AR, PatientError, age_on, clean_patient, create_patient, normal_phone, pending, set_pending

if TYPE_CHECKING:
    from .tools import Ctx

TEXT = {"ar": {"reg_done": "تم فتح ملفك ✅ أهلاً {first}. تقدر الحين تحجز موعدك.",
               "reg_pending": " الاستقبال يكمل بيانات الملف في أول زيارة، أحضر هويتك معك.",
               "staff": "استلمنا طلبك، والاستقبال يكمله ويتواصل معك قريب.",
               "dep_done": "تمت إضافة {first} لملفك ✅ تقدر الحين تحجز له موعد."},
        "en": {"reg_done": "Your file is open ✅ Welcome {first}. You can book your appointment now.",
               "reg_pending": " Reception completes the file at your first visit; please bring your ID.",
               "staff": "We have your request; reception will complete it and contact you soon.",
               "dep_done": "{first} was added to your file ✅ You can book for them now."}}


class Gender(str, Enum):
    male = "male"
    female = "female"


class RegisterPatient(BaseModel):
    full_name: str = Field(max_length=80, description="Full name as on the ID (first and family name)")
    birth_date: str = Field(max_length=10, description="YYYY-MM-DD")
    gender: Gender
    mobile: str = Field(max_length=20, description="The patient's own mobile number; a code is sent to it. You see "
                                                   "«[رقم الجوال]» when they typed it: pass that as it is (the server "
                                                   "keeps the number)")


class AddDependant(BaseModel):
    full_name: str = Field(max_length=80, description="The child's full name")
    birth_date: str = Field(max_length=10, description="YYYY-MM-DD")
    gender: Gender
    has_id: bool = Field(description="true if the customer typed the child's ID in their message (you see «[رقم الهوية]»); "
                                     "false for a child with no ID yet (a newborn gets a file number)")


def _err(code: str, message: str):
    from .tools import ToolError   # tools.py imports this module for its registry
    return ToolError(code, message)


def _lang(conn, cid: str) -> str:
    r = conn.execute("SELECT lang FROM conversations WHERE id=?", (cid,)).fetchone()
    return (r["lang"] if r else "ar") if (r and r["lang"] in TEXT) else "ar"


def _handoff(conn, store, cid: str, reason: str, patient_id: int | None = None) -> None:
    """A «فتح ملف» request through the one hand-off path (category, patient, one per conversation): ai/handoff.py."""
    from ..ai import handoff
    handoff.create(store, cid, reason, "new_patient", patient_id=patient_id, conn=conn)


def _mode(ctx: "Ctx") -> str:
    mode = ctx.config["registration"]["mode"]
    if mode == "off" or (ctx.config.demo_refusal() and not ctx.config.fictional):
        # off, or a real clinic still in demo mode: codes would show on screen, so no real file opens (go-live first)
        raise _err("registration_off", "Opening files from the chat is off at this clinic: call transfer_to_human "
                                       "(reason: new patient file) so reception opens it.")
    return mode


def _made_up(ctx: "Ctx") -> bool:
    """A file opened in the made-up demo clinic is a made-up file too (its later codes may show on screen)."""
    return bool(ctx.config.security["demo_mode"] and ctx.config.fictional)


# ------------------------------------------------------------------------------------------------ register_patient
def typed_mobile(given: str, typed: dict) -> str:
    """The mobile for the file: the model passes «[رقم الجوال]» (ai/intake.py took the number out of the message and
    kept it in id_pending.mobile), or a number it was given some other way."""
    return given if normal_phone(given) else (typed.get("mobile") or given)


def registration_data(ctx: "Ctx", p: RegisterPatient) -> dict:
    """The new file's fields, checked, with the ID the customer typed. Raises ToolError with the model's next step."""
    _mode(ctx)
    if ctx.verified_patient_id:
        raise _err("already_verified", "The customer is verified already. For their child use add_dependant; another "
                                       "adult registers from their own chat.")
    typed = pending(ctx.store, ctx.conversation_id)
    if not typed.get("number"):
        raise _err("id_needed", "Ask the customer to type their ID or Iqama number in a message (the server reads it; "
                                "you see «[رقم الهوية]»), then call register_patient again.")
    kinds = ctx.config["identity"]["accepted_ids"]
    if typed["kind"] not in kinds:
        raise _err("id_kind_not_accepted", "This clinic opens files with: " + ", ".join(kinds) + ". Ask for one of those "
                                           "or call transfer_to_human.")
    try:
        data = clean_patient({"name": p.full_name, "national_id": typed["number"], "id_type": typed["kind"],
                              "phone": typed_mobile(p.mobile, typed),
                              "birth_date": p.birth_date, "gender": p.gender.value}, kinds=kinds, need_phone=True, full_name=True)
    except PatientError as e:
        raise _err("invalid_arguments", f"{e}. Ask the customer for it again.") from None
    return data


def check_register(ctx: "Ctx", p: RegisterPatient) -> str:
    d = registration_data(ctx, p)
    note = ctx.config["registration"].get("notice") or ""
    return (f"فتح ملف جديد باسم {d['name']}، {KIND_AR[d['id_type']]} ينتهي بـ {d['national_id'][-4:]}، تاريخ الميلاد "
            f"{d['birth_date']}، {'ذكر' if d['gender'] == 'male' else 'أنثى'}، الجوال المنتهي بـ {d['phone'][-2:]}."
            + (" " + note if note else ""))


def execute_register(conn, ctx: "Ctx", p: RegisterPatient) -> dict:
    cid = ctx.conversation_id
    row = pending(ctx.store, cid, conn)
    reg = row.get("reg")
    if not reg or row["state"] not in ("proven", "carded") or reg["phone"] != normal_phone(typed_mobile(p.mobile, row)):
        raise _err("mobile_not_proven", "The mobile was not proven with its code. Call register_patient again.")
    lang = _lang(conn, cid)
    set_pending(ctx.store, cid, conn, kind=None, number=None, reg=None, state=None, mobile=None)
    old = conn.execute("SELECT id FROM patients WHERE national_id=?", (reg["national_id"],)).fetchone()
    if old:   # opened meanwhile (ai/intake.py never cards an ID that has a file)
        # never a second file and never a change to the existing one: a person checks at the desk
        _handoff(conn, ctx.store, cid, "طلب فتح ملف برقم هوية له ملف من قبل، من جوال غير المسجل: تحققوا من الهوية حضوريًا",
                 old["id"])
        ctx.store.audit(conn, "customer", "registration_existing_id", cid, {})
        return {"status": "sent_to_staff", "done_text": TEXT[lang]["staff"]}
    status = "active" if ctx.config["registration"]["mode"] == "self" else "pending"
    pid = create_patient(conn, {**reg, "status": status, "demo": _made_up(ctx)})
    conn.execute("UPDATE conversations SET verified_patient_id=?, allowed_ids=?, otp_hash=NULL, otp_expires=NULL WHERE id=?",
                 (pid, json.dumps([pid]), cid))
    ctx.store.audit(conn, "customer", "patient_registered", cid, {"patient": pid, "status": status})
    text = TEXT[lang]["reg_done"].format(first=reg["name"].split()[0]) + (TEXT[lang]["reg_pending"] if status == "pending" else "")
    return {"patient_id": pid, "status": status, "done_text": text}


# ------------------------------------------------------------------------------------------------ add_dependant
def _dependant(conn, ctx: "Ctx", p: AddDependant) -> tuple[dict, dict]:
    ctx.require_verified()
    mode = _mode(ctx)
    g = dict(conn.execute("SELECT * FROM patients WHERE id=?", (ctx.verified_patient_id,)).fetchone())
    today = ctx.now.date()
    if g["guardian_id"] or age_on(g["birth_date"], today) < 18:
        raise _err("not_a_guardian", "Only an adult with their own file can add a child. Offer transfer_to_human.")
    typed = pending(ctx.store, ctx.conversation_id, conn) if p.has_id else {}
    if p.has_id and not typed.get("number"):
        raise _err("id_needed", "Ask the customer to type the child's ID number in a message (you will see «[رقم الهوية]»), "
                                "or call add_dependant with has_id=false for a child with no ID.")
    if typed.get("number") and typed["number"] == g["national_id"]:
        raise _err("own_id", "That is the guardian's own ID. Ask for the child's ID number.")
    try:
        d = clean_patient({"name": p.full_name, "birth_date": p.birth_date, "gender": p.gender.value,
                           "national_id": typed.get("number") or "", "id_type": typed.get("kind") or "none",
                           "status": "active" if mode == "self" else "pending"})
    except PatientError as e:
        raise _err("invalid_arguments", f"{e}. Ask the customer for it again.") from None
    limit = ctx.config.policy("dependant_max_age")
    if age_on(d["birth_date"], today) > limit:
        raise _err("too_old", f"Only children up to {limit} years are added by a guardian. An adult registers with their "
                              "own mobile; reception links other relatives (transfer_to_human).")
    return g, d


def check_dependant(ctx: "Ctx", p: AddDependant) -> str:
    with ctx.store.db() as c:
        g, d = _dependant(c, ctx, p)
    ident = f"{KIND_AR[d['id_type']]} ينتهي بـ {d['national_id'][-4:]}" if d["national_id"] else "بدون هوية (يعطى رقم ملف)"
    return (f"إضافة {d['name']} ({'ابن' if d['gender'] == 'male' else 'ابنة'}) تحت ملف {g['name']}، تاريخ الميلاد "
            f"{d['birth_date']}، {ident}.")


def execute_dependant(conn, ctx: "Ctx", p: AddDependant) -> dict:
    g, d = _dependant(conn, ctx, p)
    cid, lang = ctx.conversation_id, _lang(conn, ctx.conversation_id)
    set_pending(ctx.store, cid, conn, kind=None, number=None)
    if d["national_id"] and conn.execute("SELECT 1 FROM patients WHERE national_id=?", (d["national_id"],)).fetchone():
        _handoff(conn, ctx.store, cid, f"ولي الأمر (ملف {g['id']}) يطلب ربط طفل له ملف من قبل: تحققوا ثم اربطوه من صفحة المراجعين",
                 g["id"])
        return {"status": "sent_to_staff", "done_text": TEXT[lang]["staff"]}
    pid = create_patient(conn, {**d, "demo": _made_up(ctx)}, g["id"], "child")
    allowed = json.loads(conn.execute("SELECT allowed_ids FROM conversations WHERE id=?", (cid,)).fetchone()["allowed_ids"])
    conn.execute("UPDATE conversations SET allowed_ids=? WHERE id=?", (json.dumps(allowed + [pid]), cid))
    ctx.store.audit(conn, "customer", "dependant_added", cid, {"patient": pid, "guardian": g["id"]})
    return {"patient_id": pid, "status": d["status"], "done_text": TEXT[lang]["dep_done"].format(first=d["name"].split()[0])}

