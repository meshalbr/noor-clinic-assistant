"""A tap on «دكاترة ثانيين» (web chip, WhatsApp row, Messenger button, payload «doc|<doctor id>»): a doctor who has free
times but none among the times shown. Their nearest times are found by code, by the doctor's id (no model call), like
the phone's «which doctor?» key (channels/phone.py _doctor_times); the model gets a note of what was shown."""

from __future__ import annotations

from ..ai.agent import Result
from ..ai.i18n import ch, refused
from ..clinic_tools.tools import SearchSlots, ToolError, compact, search_slots

SLOT_KEYS = ("slot_id", "day", "doctor", "branch", "title")   # what a time card carries (as ai/dispatch.py)


def doctor_times(bot, cid: str, doctor_id: int) -> dict:
    conv = bot._load(cid)
    lang = conv.get("lang") or "ar"
    with bot.store.db() as c:
        d = c.execute("SELECT name, specialty FROM doctors WHERE id=? AND active=1", (doctor_id,)).fetchone()
    if not d:
        return {"reply": refused("not_found", lang), "ui": {}, "sources": []}   # an old button: doctor gone
    ask = ch(lang, "doctor_ask", doctor=d["name"])
    if conv.get("status") == "staff":   # staff hold the conversation: it is their message to read, no bot answer
        return bot.message(cid, ask).as_dict()
    try:
        found = search_slots(bot._ctx(conv), SearchSlots(specialty=d["specialty"]), doctor_ids=[doctor_id])["slots"]
    except ToolError:
        found = []
    slots = [{k: s[k] for k in SLOT_KEYS if k in s} for s in found]
    reply = ch(lang, "doctor_times" if slots else "doctor_none", doctor=d["name"])
    bot._log(cid, "user", ask)
    bot._note(cid, f"The customer tapped doctor {d['name']} (doctor_id {doctor_id}). Shown their free times: "
                   + (compact([{k: s[k] for k in ("slot_id", "day")} for s in slots]) if slots else "none") + ".")
    bot._log(cid, "assistant", reply, {"path": "doctor_tap"})
    return bot._localize(conv, Result(reply, {"slots": slots} if slots else {})).as_dict()


def doctor_tap(bot, conv: dict, payload: str) -> dict:
    """A messaging channel's tap, payload «doc|<doctor id>» (a malformed one reads as an unknown doctor)."""
    ref = payload.split("|")
    return doctor_times(bot, conv["id"], int(ref[1]) if len(ref) == 2 and ref[1].isdigit() else 0)


def other_doctors(ui: dict) -> list[dict]:
    """The doctors that fit the search and have free times, but none among the times shown (ui.doctors, nearest
    first; ai/dispatch.py): the «دكاترة ثانيين» rows and chips."""
    shown = {(s["doctor"], s["branch"]) for s in ui.get("slots") or []}
    return [d for d in ui.get("doctors") or [] if (d["name"], d["branch"]) not in shown]
