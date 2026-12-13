"""Patients (WP3): search, add, edit (phone too), link a relative, CSV import. Permission "patients" (owner, manager,
reception). Same session, CSRF and audit as every staff route; logic in clinic_tools/patients.py.

Lists show IDs and phones by their last digits only; one file opened in full is audited (viewed_patient). Changing a
file's phone changes who receives its codes, so it is audited with the old and new last two digits.

Go-live guard: while the clinic is in demo mode (one-time codes on screen) no real file comes in: adding and importing
answer 400 «أوقف وضع التجربة أولاً» (Config.demo_refusal; `python -m assistant.cli go-live` turns demo mode off).
"""

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from pydantic import BaseModel

from ..clinic_tools.patients import (PatientError, clean_patient, create_patient, hash_phone, import_csv, link_dependant,
                                     masked, normal_id, normal_phone)

MAX_CSV = 2 * 1024 * 1024
FIELDS = "id, national_id, id_type, name, phone, birth_date, gender, status, guardian_id, relation"
NO_MOBILE = " AND phone IS NULL AND guardian_id IS NULL AND status!='inactive'"   # no code can reach the file


class PatientIn(BaseModel):
    patient: dict


class Link(BaseModel):
    guardian_id: int | None = None   # None (and no ID below): unlink
    guardian_national_id: str | None = None   # what reception has in hand: the guardian's ID or file number (REVIEW-2 N2-3)
    relation: str = "child"


def register(app: FastAPI, d) -> None:
    """Adds this module's routes to the clinic's app (called from api/app.py)."""
    staff, need = app.state.staff_auth
    store = d.store

    def audit(user: dict, event: str, detail: dict):
        with store.db() as c:
            store.audit(c, user["username"], event, None, detail)

    def fail(e: PatientError):
        raise HTTPException(400, str(e)) from None

    def no_demo():
        if d.cfg.demo_refusal():
            raise HTTPException(400, d.cfg.demo_refusal())

    @app.get("/api/staff/patients")
    def search(q: str = "", status: str = "", user=Depends(staff)):
        need(user, "patients")
        q = q.strip()[:80]
        sql, args = f"SELECT {FIELDS} FROM patients WHERE 1=1", []
        if q:
            phone = normal_phone(q)
            with store.db() as c:
                h = hash_phone(c, phone) if phone else ""
            sql += " AND (name LIKE ? OR national_id=? OR phone_hash=?)"
            args += [f"%{q}%", normal_id(q), h]
        if status == "no_mobile":   # files no code can reach (a landline in the import): add their mobile (REVIEW-2 N1-5)
            sql += NO_MOBILE
        elif status:
            sql += " AND status=?"
            args.append(status)
        with store.db() as c:
            rows = [masked(dict(r)) for r in c.execute(sql + " ORDER BY status='pending' DESC, id DESC LIMIT 50", args)]
            pend = c.execute("SELECT COUNT(*) FROM patients WHERE status='pending'").fetchone()[0]
            no_mobile = c.execute("SELECT COUNT(*) FROM patients WHERE 1=1" + NO_MOBILE).fetchone()[0]
        return {"patients": rows, "pending": pend, "no_mobile": no_mobile}

    @app.get("/api/staff/patients/{pid}")
    def one(pid: int, user=Depends(staff)):
        need(user, "patients")
        with store.db() as c:
            p = c.execute(f"SELECT {FIELDS} FROM patients WHERE id=?", (pid,)).fetchone()
            if not p:
                raise HTTPException(404, "المراجع غير موجود")
            family = [masked(dict(r)) for r in c.execute(f"SELECT {FIELDS} FROM patients WHERE guardian_id=?", (pid,))]
            g = c.execute("SELECT name, national_id FROM patients WHERE id=?", (p["guardian_id"],)).fetchone() if p["guardian_id"] else None
        audit(user, "viewed_patient", {"patient": pid})
        return {"patient": dict(p), "guardian": g["name"] if g else None, "guardian_national_id": g["national_id"] if g else None,
                "family": family}

    @app.post("/api/staff/patients")
    def add(body: PatientIn, user=Depends(staff)):
        need(user, "patients")
        no_demo()
        try:
            p = clean_patient(body.patient)
            with store.tx() as c:
                pid = create_patient(c, p)
                store.audit(c, user["username"], "patient_added", None, {"patient": pid, "id_type": p["id_type"]})
        except PatientError as e:
            fail(e)
        return {"ok": True, "id": pid}

    @app.put("/api/staff/patients/{pid}")
    def edit(pid: int, body: PatientIn, user=Depends(staff)):
        need(user, "patients")
        with store.db() as c:
            old = c.execute(f"SELECT {FIELDS} FROM patients WHERE id=?", (pid,)).fetchone()
        if not old:
            raise HTTPException(404, "المراجع غير موجود")
        try:
            given = dict(body.patient)
            if "national_id" in given and "id_type" not in given:
                given["id_type"] = ""   # a new number: its kind is read from it
            p = clean_patient({**dict(old), **given})
            if old["id_type"] == "none" and p["id_type"] == "none":
                p["national_id"] = old["national_id"]   # keeps its file number
            with store.tx() as c:
                if c.execute("SELECT 1 FROM patients WHERE national_id=? AND id!=?", (p["national_id"], pid)).fetchone():
                    raise PatientError("هذا الرقم له ملف ثاني")
                c.execute("UPDATE patients SET national_id=?, id_type=?, name=?, phone=?, phone_hash=?, birth_date=?, gender=?, "
                          "status=? WHERE id=?", (p["national_id"], p["id_type"], p["name"], p["phone"],
                                                  hash_phone(c, p["phone"]) if p["phone"] else None, p["birth_date"],
                                                  p["gender"], p["status"], pid))
                changed = sorted(k for k in p if p[k] != old[k])
                detail = {"patient": pid, "fields": changed}
                if "phone" in changed:   # who gets this file's codes from now on
                    detail["phone"] = f"…{(old['phone'] or '')[-2:]} -> …{(p['phone'] or '')[-2:]}"
                store.audit(c, user["username"], "patient_edited", None, detail)
        except PatientError as e:
            fail(e)
        return {"ok": True}

    @app.post("/api/staff/patients/{pid}/link")
    def link(pid: int, body: Link, user=Depends(staff)):
        need(user, "patients")
        try:
            with store.tx() as c:
                gid = body.guardian_id
                if (body.guardian_national_id or "").strip():
                    g = c.execute("SELECT id FROM patients WHERE national_id=?", (normal_id(body.guardian_national_id),)).fetchone()
                    if not g:
                        raise PatientError("ما فيه ملف بهذا الرقم: افتحوا ملف ولي الأمر أولاً")
                    gid = g["id"]
                if gid is None:
                    c.execute("UPDATE patients SET guardian_id=NULL, relation=NULL WHERE id=?", (pid,))
                else:
                    link_dependant(c, pid, gid, body.relation)
                store.audit(c, user["username"], "patient_linked", None, {"patient": pid, "guardian": gid, "relation": body.relation})
        except PatientError as e:
            fail(e)
        return {"ok": True}

    @app.post("/api/staff/patients/import")
    async def import_file(file: UploadFile = File(...), user=Depends(staff)):
        need(user, "patients")
        no_demo()
        data = await file.read(MAX_CSV + 1)
        if len(data) > MAX_CSV:
            raise HTTPException(400, "الملف أكبر من 2 ميجا")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1256", errors="replace")   # Arabic Excel saves CSV in Windows-1256
        return import_csv(store, text, user["username"])
