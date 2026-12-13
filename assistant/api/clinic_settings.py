"""Dashboard > clinic settings: the clinic's facts and its doctors' schedules (logic in assistant/clinic_setup.py).
Same login, CSRF and role checks as every staff route; only roles with "settings" (owner, manager) may change them."""

import json

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from ..clinic_setup import (DAYS_AR, SetupError, apply_profile, clean_doctor, clean_profile, save_doctor, save_profile)
from ..clinic_tools.search import specialties
from ..core.store import now_riyadh


class Profile(BaseModel):
    profile: dict


class Doctor(BaseModel):
    doctor: dict


def register(app: FastAPI, d) -> None:
    staff, need = app.state.staff_auth
    cfg, bot, store, library = d.cfg, d.bot, d.store, d.library

    def refresh():
        apply_profile(cfg, bot, library, store, None)   # facts are already in cfg; rebuild prompts, checks and articles

    def doctors():
        with store.db() as c:
            rows = [dict(r) for r in c.execute("SELECT d.id, d.name, d.specialty, d.branch, d.slot_minutes, d.schedule, d.active, "
                                               "d.gender, d.title, d.fee, "
                                               "(SELECT COUNT(*) FROM slots s WHERE s.doctor_id=d.id AND s.booked=0 AND s.start>?) AS free_slots "
                                               "FROM doctors d ORDER BY d.active DESC, d.specialty, d.name", (now_riyadh().strftime("%Y-%m-%d %H:%M"),))]
        for r in rows:
            r["schedule"] = json.loads(r["schedule"]) if r["schedule"] else {}
        return rows

    @app.get("/api/staff/clinic")
    def get_clinic(user=Depends(staff)):
        need(user, "settings")
        c = cfg.clinic
        from ..core.facts import missing   # must-answer topics the clinic has no fact for yet (shown to the owner)
        return {"profile": {k: c.get(k) for k in ("name", "name_en", "city", "phone", "emergency", "moh_line", "has_emergency_dept",
                                                  "website", "hours", "insurance", "insurance_companies", "branches", "prices", "rules")},
                "doctors": doctors(), "specialties": specialties(cfg), "days": DAYS_AR, "missing": missing(library)}

    @app.put("/api/staff/clinic")
    def put_clinic(body: Profile, user=Depends(staff)):
        need(user, "settings")
        try:
            profile = clean_profile(body.profile)
        except SetupError as e:
            raise HTTPException(400, str(e)) from None
        save_profile(store, profile, user["username"])
        cfg.raw["clinic"].update(profile)
        refresh()
        return {"ok": True, "message": "تم الحفظ. نور تستخدم المعلومات الجديدة من الرسالة القادمة."}

    def _save(body: Doctor, user, doctor_id):
        need(user, "settings")
        try:
            doc = clean_doctor(body.doctor, {b["id"] for b in cfg.clinic["branches"]}, specialties(cfg))
            new_id = save_doctor(store, doc, doctor_id, user["username"])
        except SetupError as e:
            raise HTTPException(400, str(e)) from None
        refresh()   # the doctors' list is one of the assistant's facts
        return {"ok": True, "id": new_id, "doctors": doctors()}

    @app.post("/api/staff/doctors")
    def add_doctor(body: Doctor, user=Depends(staff)):
        return _save(body, user, None)

    @app.put("/api/staff/doctors/{doctor_id}")
    def edit_doctor(doctor_id: int, body: Doctor, user=Depends(staff)):
        return _save(body, user, doctor_id)
