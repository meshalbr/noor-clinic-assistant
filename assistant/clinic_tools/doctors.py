"""The clinic's doctors as patients ask about them: the list_doctors tool (name, title, gender, branch, working days,
fee, next free time) and the doctors' fact article, both from the booking database. Matching what the patient typed
and the bookable-slot rule: search.py.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

from ..core.store import now_riyadh
from .search import _doctors, specialties, specialty_code
from .tools import DAYS as DAY_KEYS
from .tools import WEEKDAYS_AR, day_label

MAX_DOCTORS_LISTED = 25


def working_days(conn, doc: dict, today: date) -> list[str]:
    """Arabic weekdays a doctor works: from the weekly schedule, else from their slots in the next 14 days."""
    sched = json.loads(doc.get("schedule") or "{}")
    if sched:
        idx = sorted(DAY_KEYS.index(k) for k in sched if k in DAY_KEYS)
    else:
        rows = conn.execute("SELECT DISTINCT substr(start,1,10) AS d FROM slots WHERE doctor_id=? AND start>=? AND start<?",
                            (doc["id"], today.isoformat(), (today + timedelta(days=14)).isoformat())).fetchall()
        idx = sorted({date.fromisoformat(r["d"]).weekday() for r in rows})
    week = [5, 6, 0, 1, 2, 3, 4]   # Saturday first, as Saudi clinics say it
    return [WEEKDAYS_AR[i] for i in sorted(idx, key=week.index)]


def _doctor_row(ctx, conn, d: dict, names: dict) -> dict:
    row = {"name": d["name"], "specialty": names.get(d["specialty"], d["specialty"]),
           "branch": ctx.branch_names.get(d["branch"], d["branch"]), "days": "، ".join(working_days(conn, d, ctx.now.date()))}
    for k in ("title", "gender"):
        if d.get(k):
            row[k] = d[k]
    if d.get("fee") is not None:
        row["fee"] = int(d["fee"]) if float(d["fee"]).is_integer() else d["fee"]
    row["next_free"] = day_label(d["next_free"]) if d["next_free"] else "no free time in the coming weeks"
    return row


def list_doctors(ctx, p) -> dict:
    """list_doctors: name, title, gender, branch, working days, fee and next free time of each doctor that fits."""
    docs = _doctors(ctx, specialty_code(ctx.config, p.specialty) if p.specialty else None, p)
    names = specialties(ctx.config)
    with ctx.store.db() as c:
        out = {"doctors": [_doctor_row(ctx, c, d, names) for d in docs[:MAX_DOCTORS_LISTED]]}
    if len(docs) > MAX_DOCTORS_LISTED:
        out["note"] = f"{len(docs)} doctors in all: ask for the specialty to narrow the list."
    elif not docs:
        out["note"] = "No doctor fits this question."
    return out


def doctors_article(cfg, store) -> dict:
    """The clinic's specialties and doctors as a fact article, built from the booking database (always current)."""
    names = specialties(cfg)
    branches = {b["id"]: b["name"] for b in cfg.clinic.get("branches") or []}
    today = now_riyadh().date()
    with store.db() as c:
        rows = [dict(r) for r in c.execute("SELECT id, name, specialty, branch, gender, title, fee, schedule FROM doctors "
                                           "WHERE active=1 ORDER BY specialty, id")]
        by: dict = {}
        for r in rows:
            extra = [x for x in (r["title"], branches.get(r["branch"], r["branch"]), "، ".join(working_days(c, r, today))) if x]
            if r["fee"] is not None:
                extra.append(f"الكشف {int(r['fee']) if float(r['fee']).is_integer() else r['fee']} ريال")
            by.setdefault(names.get(r["specialty"], r["specialty"]), []).append(f"{r['name']} ({'، '.join(extra)})")
    text = " ".join(f"{sp}: {'، '.join(docs)}." for sp, docs in by.items())
    return {"id": "doctors", "title": "التخصصات والأطباء", "text": "التخصصات المتوفرة: " + text,
            "keywords": "تخصص تخصصات دكتور دكتوره طبيب طبيبه أطباء عيادة عندكم استشاري أخصائي نظر " + " ".join(names.values())
                        + " doctor doctors female male specialty specialties consultant dentist dermatologist"}
