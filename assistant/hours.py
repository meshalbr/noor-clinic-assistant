"""When the clinic is open: one answer for the phone transfer (channels/phone.py) and the owner report (reports.py).

clinic.opening, if set: the opening periods per day, written like a doctor's schedule
    {sat: [["09:00", "12:00"], ["16:00", "21:00"]], ...}   (a day not listed is closed; a midday break is a gap)
otherwise one window a day: reports.open_from / open_to / closed_days (defaults 09:00-21:00, Friday closed).
Given the clinic's store, the calendar comes first: a clinic-wide closure (Eid) closes the day, and clinic-wide special
hours (Ramadan, clinic_tools/calendar.py) replace the periods inside their dates.
"""

from __future__ import annotations

import time
from datetime import date, datetime

from .clinic_setup import DAYS, DAYS_AR
from .clinic_tools.calendar import Calendar
from .core.store import RIYADH
from .core.text import normalize


def _riyadh(when: float | datetime | None) -> datetime:
    t = when if isinstance(when, datetime) else datetime.fromtimestamp(time.time() if when is None else when, RIYADH)
    return t.astimezone(RIYADH).replace(tzinfo=None) if t.tzinfo else t


def opening_for(cfg, day: date, store=None) -> list:
    """The clinic's opening periods on one day, e.g. [["09:00", "12:00"], ["16:00", "21:00"]]; [] = closed."""
    key = DAYS[day.weekday()]
    if store is not None:
        cal = Calendar.load(store)
        if cal.is_closed(day):
            return []
        special = cal.override_for(day)
        if special:
            return special["schedule"].get(key, [])
    opening = cfg.clinic.get("opening")
    if opening:
        return opening.get(key) or []
    rc = cfg.raw["reports"]
    return [] if key in rc["closed_days"] else [[rc["open_from"], rc["open_to"]]]


def is_open(cfg, when: float | datetime | None = None, store=None) -> bool:
    """`when`: a timestamp, a Riyadh time (naive datetimes are taken as Riyadh), or None for now."""
    t = _riyadh(when)
    hm = t.strftime("%H:%M")
    return any(a <= hm < b for a, b in opening_for(cfg, t.date(), store))


def closed_weekdays(cfg) -> list[str]:
    """The days the clinic is closed every week ("fri"), from the same settings as is_open."""
    opening = cfg.clinic.get("opening")
    if opening:
        return [d for d in DAYS if not opening.get(d)]
    return list(cfg.raw["reports"]["closed_days"])


def mentions_closed_day(cfg, text: str) -> bool:
    """The reply names a weekly closed day ("مغلق يوم الجمعة"): a "no slots" claim then needs no search."""
    t = normalize(text)
    return any(normalize(DAYS_AR[d])[2:] in t for d in closed_weekdays(cfg))
