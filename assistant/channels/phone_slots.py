"""The phone's free-time menus, read aloud with one key per choice (used by channels/phone.py CallEngine._render).

    one doctor            3 numbered times: «الخيار 1: ...، مع دكتور ...»
    2 to DOCTORS_READ      grouped by time, a key per doctor free at it (every doctor gets a time: pick_per_doctor)
    more doctors           «which doctor?» first: a key per name plus «nearest time»; CallEngine._doctor_times then
                           reads that doctor's 3 times
The branch is said with each doctor when the doctors are in different branches.
"""

from __future__ import annotations

import itertools

from ..clinic_tools.search import pick_per_doctor
from .phone_text import join_names, say, speakable

SLOTS_READ = 3            # more than 3 options is too many to remember on the phone
SLOTS_READ_DOCTORS = 4    # several doctors: grouped by time («الساعة ٣: مع دكتور أحمد اضغط ٢، أو مع دكتور خالد اضغط ٣»)
DOCTORS_READ = 4          # more doctors than this: first «which doctor?» (a key per name + nearest time), then 3 times
KEY_WORDS = {"ar": ["واحِد", "اثنين", "ثلاثة", "أربعة", "خمسة", "ستة", "سبعة", "ثمانية", "تسعة"], "en": [str(n) for n in range(1, 10)]}


def read_slots(out: list[str], ui: dict, lang: str) -> dict:
    """One doctor: 3 numbered times. Several: grouped by time with a key per doctor. More than DOCTORS_READ: «which
    doctor?» first. The branch is said with each doctor when the doctors are in different branches."""
    keys = KEY_WORDS.get(lang, KEY_WORDS["ar"])
    day = lambda s: speakable(s.get("day_en") or s["day"] if lang == "en" else s["day"], lang)
    doctors = ui.get("doctors") or []
    places = {d["branch"] for d in doctors} | {s["branch"] for s in ui["slots"]}
    who = lambda name, branch: speakable(say(lang, "doctor_at", doctor=name, branch=branch) if len(places) > 1 else name, lang)
    if len(doctors) > DOCTORS_READ:
        docs = doctors[: len(keys) - 1]
        out.append(say(lang, "doctor_menu", n=len(doctors)))
        choices = say(lang, "or").join(say(lang, "doctor_key", doctor=who(d["name"], d["branch"]), press=keys[i]) for i, d in enumerate(docs))
        out.append(choices + ". " + say(lang, "nearest_key", press=keys[len(docs)]))   # one line: a repeat says all keys
        return {"kind": "doctors", "doctors": docs, "slots": ui["slots"], "search": ui.get("slot_search") or {}}
    if len({(s["doctor"], s["branch"]) for s in ui["slots"]}) == 1:
        slots = ui["slots"][:SLOTS_READ]
        out.extend(say(lang, "slot", n=i, day=day(s), doctor=who(s["doctor"], s["branch"])) for i, s in enumerate(slots, 1))
        out.append(say(lang, "slots_keys"))
        return {"kind": "slots", "slots": slots}
    slots = pick_per_doctor(ui["slots"], SLOTS_READ_DOCTORS)
    names = [who(*d) for d in dict.fromkeys((s["doctor"], s["branch"]) for s in slots)]   # «د. يوسف» -> «دكتور يوسف»
    out.append(say(lang, "doctors", doctors=join_names(lang, names)))
    n = 0
    for when, group in itertools.groupby(slots, key=day):   # one sentence per time, the doctors free at it
        choices = []
        for s in group:
            choices.append(say(lang, "slot_choice", doctor=who(s["doctor"], s["branch"]), press=keys[n]))
            n += 1
        out.append(say(lang, "slot_time", day=when, choices=say(lang, "or").join(choices)))
    out.append(say(lang, "slots_keys_doctors"))
    return {"kind": "slots", "slots": slots}

