"""Calendar (dashboard > التقويم والإجازات): closures, Ramadan hours and the appointments that must move.
Permission "calendar" (owner, manager); session, CSRF and audit as every staff route. Logic in clinic_tools/calendar*.py.
"""

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from ..clinic_setup import DAYS_AR, SetupError, top_up_slots
from ..clinic_tools import calendar, calendar_changes as changes


class Closure(BaseModel):
    closure: dict


class Override(BaseModel):
    override: dict


def _keep_special_hours(library, store, cfg) -> None:
    """Every refresh of the clinic facts (apply_profile, app start) keeps the closures and special hours in the hours
    article: the library's setter adds them, so no other module has to know about the calendar."""
    plain = library.set_config_articles

    def set_articles(articles: list[dict]) -> None:
        names = {b["id"]: b["name"] for b in cfg.clinic["branches"]}
        plain(changes.with_special_hours(store, articles, names))

    library.set_config_articles = set_articles


def wire(d) -> None:
    """The calendar in every app of a clinic (the webhook-only one too): its horizon, and its hours in Noor's facts."""
    if getattr(d.library, "calendar_wired", False):
        return
    d.store.set_setting("booking_horizon_days", str(int(d.cfg.policy("booking_horizon_days"))))
    _keep_special_hours(d.library, d.store, d.cfg)
    d.library.calendar_wired = True
    d.library.set_config_articles(d.library.config_articles)
    top_up_slots(d.store)   # again: the start-up top-up ran before this clinic's horizon was known


def register(app: FastAPI, d) -> None:
    """Adds this module's routes to the clinic's app (called from api/app.py)."""
    staff, need = app.state.staff_auth
    cfg, store, library = d.cfg, d.store, d.library
    wire(d)

    def ids() -> tuple[set, set]:
        with store.db() as c:
            doctors = {r[0] for r in c.execute("SELECT id FROM doctors")}
        return {b["id"] for b in cfg.clinic["branches"]}, doctors

    def applied(out: dict) -> dict:
        library.set_config_articles(library.config_articles)   # Noor quotes the new hours from the next message
        out["must_move"] = calendar.flag_conflicts(store, cfg.clinic["name"])
        return out

    @app.get("/api/staff/calendar")
    def get_calendar(user=Depends(staff)):
        need(user, "calendar")
        with store.db() as c:
            doctors = [dict(r) for r in c.execute("SELECT id, name, specialty, branch, active FROM doctors ORDER BY name")]
        return {**changes.listing(store), "must_move": calendar.affected_appointments(store), "doctors": doctors,
                "branches": cfg.clinic["branches"], "days": DAYS_AR}

    @app.post("/api/staff/calendar/closures")
    def add_closure(body: Closure, user=Depends(staff)):
        need(user, "calendar")
        try:
            closure = changes.clean_closure(body.closure, *ids())
        except SetupError as e:
            raise HTTPException(400, str(e)) from None
        return applied(changes.add_closure(store, closure, user["username"]))

    @app.delete("/api/staff/calendar/closures/{closure_id}")
    def delete_closure(closure_id: int, user=Depends(staff)):
        need(user, "calendar")
        if not changes.delete_closure(store, closure_id, user["username"]):
            raise HTTPException(404, "غير موجود.")
        return applied({"ok": True})

    @app.post("/api/staff/calendar/overrides")
    def add_override(body: Override, user=Depends(staff)):
        need(user, "calendar")
        try:
            out = changes.add_override(store, changes.clean_override(body.override, *ids()), user["username"])
        except SetupError as e:
            raise HTTPException(400, str(e)) from None
        return applied(out)

    @app.delete("/api/staff/calendar/overrides/{override_id}")
    def delete_override(override_id: int, user=Depends(staff)):
        need(user, "calendar")
        if not changes.delete_override(store, override_id, user["username"]):
            raise HTTPException(404, "غير موجود.")
        return applied({"ok": True})

    @app.post("/api/staff/calendar/must-move/{appointment_id}/keep")
    def keep(appointment_id: int, user=Depends(staff)):
        need(user, "calendar")
        calendar.keep(store, appointment_id, user["username"])
        return {"ok": True, "must_move": calendar.affected_appointments(store)}
