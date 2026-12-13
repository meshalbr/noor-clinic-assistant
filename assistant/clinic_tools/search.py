"""Finding a doctor and a time: the free-slot search (only slots the clinic's rules let the caller book), and the
matching of what a patient types (a doctor's name, a branch, a specialty) to the clinic's own data and names.

The doctors list (list_doctors) and the doctors' fact article: doctors.py.

Every doctor of a specialty is offered (clinics often have 3 orthopedists, hospitals more): step 1 takes each matching
doctor's first free slot (SQL MIN(start) GROUP BY doctor, so a doctor behind 60 earlier rows of colleagues is never
lost), step 2 fills up to 6 by time. Doctors beyond those shown are named in `more_doctors`, and a search by the
doctor's name reaches each of them. A doctor's gender, title and fee come from the dashboard; with none set, the
search behaves exactly as before.
"""

from __future__ import annotations

import re
from datetime import date

from ..ai.i18n import SPECIALTY_EN
from ..core.text import normalize, tokens
from . import calendar, policy
from .tools import SPECIALTY_AR, ToolError, _now_s, _one, day_label

MAX_SLOTS = 6
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# words around a name that are not the name: «د. خالد», «الدكتورة سارة», «استشاري العظام»
NOT_NAME = {"د", "دكتور", "دكتوره","طبيب", "طبيبه", "استشاري", "استشاريه", "اخصائي", "اخصائيه",
            "dr", "doctor", "consultant", "specialist"}
BRANCH_WORDS = {"فرع", "branch"}


# --------------------------------------------------------------------------------------------- the clinic's lists
def _extra(cfg) -> list[dict]:
    return [s for s in (cfg.clinic.get("specialties_extra") or []) if s.get("id")] if cfg else []


def specialties(cfg) -> dict[str, str]:
    """code -> Arabic name: the common list plus the clinic's own (clinic.specialties_extra: [{id, ar, en}])."""
    out = dict(SPECIALTY_AR)
    for s in _extra(cfg):
        out[str(s["id"])] = str(s.get("ar") or s["id"])
    return out


def specialty_name(cfg, code: str) -> str:
    """The Arabic name a patient reads (review cards, offers); an unknown code stays as it is."""
    return specialties(cfg).get(code, code)


def specialties_en(cfg) -> dict[str, str]:
    """Arabic name -> English name, for English review cards and offers: the common list's English, the clinic's own
    `en`, else its code in words («laser_hair» -> «laser hair»)."""
    out = {ar: SPECIALTY_EN.get(ar) or code.replace("_", " ") for code, ar in specialties(cfg).items()}
    for s in _extra(cfg):
        if s.get("en"):
            out[str(s.get("ar") or s["id"])] = str(s["en"])
    return out


def specialty_schema(cfg) -> dict:
    """The `specialty` parameter as the model sees it, built from this clinic's list (refreshed with its facts)."""
    names = specialties(cfg)
    return {"type": "string", "enum": list(names), "description": " ".join(f"{ar}={code}" for code, ar in names.items())}


def specialty_code(cfg, want: str) -> str:
    """The code for a specialty given as its code or its Arabic name; anything else is refused with the list."""
    names = specialties(cfg)
    w = normalize(want)
    for code, ar in names.items():
        if w in (code, normalize(ar)):
            return code
    raise ToolError("unknown_specialty", "Unknown specialty. This clinic's specialties: "
                    + ", ".join(f"{ar}={code}" for code, ar in names.items()))


def _words(s: str, drop: set[str]) -> list[str]:
    return [w for w in tokens(s) if w not in drop]


def match_branch(branch_names: dict, want: str) -> str:
    """Branch id for «فرع العقربيه», «العقربية», «aqrabiya»: compared after normalising; only one clear match counts."""
    w = _words(want, BRANCH_WORDS)
    if w:
        hits = [k for k, name in branch_names.items() if set(w) <= set(_words(name, BRANCH_WORDS)) or [k.lower()] == w]
        if len(hits) != 1:
            joined = " ".join(w)
            hits = [k for k, name in branch_names.items() if len(joined) >= 3 and joined in " ".join(_words(name, BRANCH_WORDS))]
        if len(hits) == 1:
            return hits[0]
    raise ToolError("unknown_branch", "Unknown or unclear branch. This clinic's branches: " + ", ".join(branch_names.values()))


def match_doctors(doctors: list[dict], want: str) -> list[dict]:
    """Doctors whose name holds every word the patient gave («خالد», «د. خالد الشهري»); two with that name: both."""
    w = _words(want, NOT_NAME)
    return [d for d in doctors if w and set(w) <= set(_words(d["name"], NOT_NAME))]


def first_name(name: str) -> str:
    w = [x for x in re.findall(r"[^\s.]+", name) if normalize(x) not in NOT_NAME]
    return w[0] if w else name


def pick_per_doctor(slots: list[dict], k: int) -> list[dict]:
    """k of the slots (given in time order): each doctor's nearest one first, the rest by time; kept in time order.
    The only copy (the search and the phone menu both use it)."""
    first: dict = {}
    for s in slots:
        first.setdefault(s.get("doctor_id") or (s["doctor"], s.get("branch")), s)   # two doctors of one name stay two
    pick = list(first.values())[:k]
    pick += [s for s in slots if s not in pick][: k - len(pick)]
    return [s for s in slots if s in pick]


# --------------------------------------------------------------------------------------------- the slot search
def _bookable(ctx) -> tuple[str, list]:
    """SQL for the free slots this caller may take now: after the clinic's notice time (policy.lead_cutoff) and before
    the end of its booking horizon (policy.horizon_end), so nothing is offered that booking would then refuse. The
    calendar (calendar.slot_reasons) is asked on top, for the rows found (_find, tapped_slot)."""
    sql, args = " AND s.booked=0 AND s.start>? AND s.start>=?", [_now_s(ctx), policy.lead_cutoff(ctx)]
    end = policy.horizon_end(ctx)
    if end:
        sql += " AND substr(s.start,1,10)<?"
        args.append(end)
    return sql, args


def _doctors(ctx, specialty: str | None, p) -> list[dict]:
    """Active doctors that fit the search (specialty, branch, gender, name), each with its first bookable slot time."""
    free, args = _bookable(ctx)
    sql = ("SELECT d.id, d.name, d.specialty, d.branch, d.gender, d.title, d.fee, d.schedule, "
           f"(SELECT MIN(s.start) FROM slots s WHERE s.doctor_id=d.id{free}) AS next_free "
           "FROM doctors d WHERE d.active=1")
    if specialty:
        sql += " AND d.specialty=?"
        args.append(specialty)
    if getattr(p, "branch", None):
        sql += " AND d.branch=?"
        args.append(match_branch(ctx.branch_names, p.branch))
    with ctx.store.db() as c:
        docs = [dict(r) for r in c.execute(sql + " ORDER BY d.id", args)]
    if getattr(p, "gender", None):
        docs = _of_gender(docs, p.gender.value)
    if getattr(p, "doctor", None):
        found = match_doctors(docs, p.doctor)
        if not found:
            raise ToolError("unknown_doctor", "No doctor by that name here. The doctors: " + _names(docs)
                            + ". Tell the customer, offer these, or search without doctor.")
        docs = found
    return docs


def _of_gender(docs: list[dict], gender: str) -> list[dict]:
    if not any(d["gender"] for d in docs):
        raise ToolError("gender_unknown", "The clinic has not recorded which doctors are female or male. The doctors: "
                        + _names(docs) + ". Offer them by name or call transfer_to_human.")
    out = [d for d in docs if d["gender"] == gender]
    if not out:
        raise ToolError("no_doctor_of_gender", f"No {gender} doctor matches. The doctors: " + _names(docs)
                        + ". Tell the customer and offer these.")
    return out


def _names(docs: list[dict]) -> str:
    return ", ".join(d["name"] for d in docs) or "(none)"


def _check_times(p) -> None:
    for d in (p.date, p.date_to):
        if d:
            try:
                date.fromisoformat(d)
            except ValueError as e:
                raise ToolError("invalid_arguments", "date and date_to must be YYYY-MM-DD") from e
    for t in (p.time_from, p.time_to):
        if t and not HHMM.match(t):
            raise ToolError("invalid_arguments", "time_from and time_to must be HH:MM (24 h), e.g. 18:00")


def _slot_filter(p) -> tuple[str, list]:
    sql, args = "", []
    if p.date:
        sql += " AND substr(s.start,1,10)" + (">=?" if p.date_to else "=?")
        args.append(p.date)
    if p.date_to:
        sql += " AND substr(s.start,1,10)<=?"
        args.append(p.date_to)
    if p.period:
        sql += " AND substr(s.start,12,5) " + ("<" if p.period.value == "morning" else ">=") + " '12:00'"
    if p.time_from:
        sql += " AND substr(s.start,12,5)>=?"
        args.append(p.time_from)
    if p.time_to:
        sql += " AND substr(s.start,12,5)<=?"
        args.append(p.time_to)
    return sql, args


def _find(ctx, ids: list[int], p) -> list[dict]:
    """Step 1: each doctor's first matching free slot. Step 2: the first 6 by time. Merged in time order."""
    where, args = _slot_filter(p)
    free, free_args = _bookable(ctx)
    q = ",".join("?" * len(ids))
    base = f"FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.id IN ({q}){free}{where}"
    args = [*ids, *free_args, *args]
    cols = "s.id AS slot_id, s.doctor_id, d.name AS doctor, d.branch, d.title, d.gender, d.fee"
    with ctx.store.db() as c:
        # SQLite fills the bare columns of a MIN() group from the row that has the minimum: each doctor's first slot
        first = [dict(r) for r in c.execute(f"SELECT {cols}, MIN(s.start) AS start {base} GROUP BY s.doctor_id", args)]
        by_time = [dict(r) for r in c.execute(f"SELECT {cols}, s.start {base} ORDER BY s.start, d.id LIMIT {MAX_SLOTS}", args)]
        rows = {r["slot_id"]: r for r in first + by_time}
        for sid in calendar.slot_reasons(c, rows):   # a closed day is never offered, whatever the slot's flag says
            del rows[sid]
    return sorted(rows.values(), key=lambda s: (s["start"], s["doctor_id"]))


def _public(ctx, s: dict) -> dict:
    """A row as the model sees it: names, day, and the doctor's title, gender and fee only when the clinic set them."""
    out = {"slot_id": s["slot_id"], "start": s["start"], "doctor": s["doctor"],
           "branch": ctx.branch_names.get(s["branch"], s["branch"]), "day": day_label(s["start"])}
    for k in ("title", "gender"):
        if s.get(k):
            out[k] = s[k]
    if s.get("fee") is not None:
        out["fee"] = int(s["fee"]) if float(s["fee"]).is_integer() else s["fee"]
    return out


def find_slots(ctx, p, doctor_ids: list[int] | None = None) -> dict:
    """search_slots. `doctor_ids` narrows it to exact doctors (the phone's «which doctor» menu)."""
    _check_times(p)
    docs = _doctors(ctx, specialty_code(ctx.config, p.specialty), p)
    if doctor_ids is not None:
        docs = [d for d in docs if d["id"] in doctor_ids]
    rows = _find(ctx, [d["id"] for d in docs], p) if docs else []
    picked = pick_per_doctor(rows, MAX_SLOTS)
    out: dict = {"slots": [_public(ctx, s) for s in picked]}
    if not picked:
        out["note"] = "No free slots for this search."
    shown = {s["doctor_id"] for s in picked}
    with_slots = list(dict.fromkeys(s["doctor_id"] for s in rows))
    hidden = [d["name"] for d in docs if d["id"] in with_slots and d["id"] not in shown]
    if hidden:
        out["more_doctors"] = hidden
        out["note"] = "More doctors have free times: tell the customer their names; search again with doctor=<name>."
    # for the screen and the phone (removed before the model sees the result): every doctor that fits, nearest first
    order = {d: i for i, d in enumerate(with_slots)}
    out["_doctors"] = [{"id": d["id"], "name": d["name"], "branch": ctx.branch_names.get(d["branch"], d["branch"])}
                       for d in sorted((d for d in docs if d["id"] in order), key=lambda d: order[d["id"]])]
    return out


def tapped_slot(ctx, slot_id: int) -> dict | None:
    """The slot a patient tapped (or pressed on the phone), if it can still be booked: free, inside the clinic's notice
    and horizon (_bookable), doctor active, a day the calendar allows."""
    free, args = _bookable(ctx)
    with ctx.store.db() as c:
        s = _one(c, "SELECT s.id, s.start, s.booked, d.name AS doctor, d.branch, d.active FROM slots s "
                    f"JOIN doctors d ON d.id=s.doctor_id WHERE s.id=?{free}", slot_id, *args)
        closed = bool(s) and calendar.slot_reason(c, s["id"])
    if not s or not s["active"] or closed:
        return None
    return {**s, "branch": ctx.branch_names.get(s["branch"], s["branch"]), "day": day_label(s["start"])}


from .doctors import doctors_article, list_doctors, working_days  # noqa: E402,F401  (re-exported: the old import path)
