"""Phone calls: a patient rings the clinic and the assistant answers by voice. It uses the same assistant as every
other channel (ai/agent.py), with every rule unchanged.

One call, turn by turn (a turn = the caller speaks or presses keys, the assistant answers):
    start      AI disclosure + emergency number, then "how can I help?"
    speech     what the caller said (the provider's speech-to-text, or Whisper in the browser simulator) goes through
               common.text_turn, exactly like a WhatsApp message
    slots      the 3 nearest times are read out: "press 1 for ..., 2 for ...". A key picks the time, like a tap
    confirm    the booking summary is read out: "press 1 to confirm, 2 to cancel". ONLY the key press confirms:
               a spoken "yes" can be misheard, a key cannot (the phone's version of the Confirm button)
    code       caller ID can be faked, so a call is never verified by its number (unlike WhatsApp, where Meta proves
               the sender). The one-time code goes to the phone ON THE FILE (WhatsApp/SMS) and is typed on the keypad
    handoff    during opening hours: transferred to reception (channels.phone.transfer_to). Otherwise the caller's
               number is kept on the staff request so someone can call back (deleted when resolved or after
               keep_conversations_days)
    hang up    caller left without booking -> missed-call text-back on WhatsApp, at most once per 12 h per number

Provider-neutral: the engine returns Step objects. api/phone.py turns them into Twilio TwiML or into JSON for the
browser simulator (web/phone.html). Per-call menus live in memory for the length of the call only; the caller's
number is never written to the conversation (only its HMAC hash links a redial to the same conversation).
What the call says and how text becomes speech: phone_text.py; the free-time menus: phone_slots.py; the missed-call
WhatsApp message: textback.py.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable

from ..ai.i18n import ch, day_en
from ..clinic_tools.search import pick_per_doctor  # noqa: F401 (re-exported: the one copy lives in search.py)
from ..clinic_tools.tools import SearchSlots, search_slots
from ..core import logs
from .common import conversation_for, first_time, text_turn
from .phone_slots import read_slots
from .phone_text import (SAY, for_voice, join_names, say, spaced, speak_time, speakable,  # noqa: F401 (re-exported)
                         spoken_number)
from .sms import international
from .textback import whatsapp_textback  # noqa: F401 (re-exported: api/phone.py and the tests import it from here)

log = logs.get("phone")

CALL_TTL = 2 * 3600       # forget a call's menu state after 2 h (a provider may never tell us it ended)


@dataclass
class Step:
    """What the call does next. listen: speech (talk or keys) | menu (1 key or talk) | code (N keys) | none."""
    say: list[str] = field(default_factory=list)
    listen: str = "speech"
    keys: int = 0
    transfer: str = ""
    hangup: bool = False
    lang: str = "ar"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["transfer"] = bool(self.transfer)   # the simulator never needs the reception number itself
        return d


# --------------------------------------------------------------------------------------------- the engine
class CallEngine:
    def __init__(self, cfg, bot, store, textback: Callable[[str, str], bool] | None = None):
        self.cfg, self.bot, self.store = cfg, bot, store
        self.pc = (cfg.raw.get("channels") or {}).get("phone") or {}
        self.textback = textback
        self.calls: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.max_turns = int(self.pc.get("max_turns", 20))

    # -- call records (no phone numbers: only for the owner's report) ----------------------------------------
    @staticmethod
    def _key(call_id: str) -> str:
        return hashlib.sha256(call_id.encode()).hexdigest()[:32]

    def _record(self, call_id: str, source: str, cid: str | None = None, outcome: str | None = None):
        with self.store.db() as c:
            if outcome is None:
                c.execute("INSERT OR IGNORE INTO calls(id, at, conversation_id, source) VALUES (?,?,?,?)",
                          (self._key(call_id), time.time(), cid, source))
            else:
                c.execute("UPDATE calls SET outcome=?, seconds=? - at WHERE id=?", (outcome, time.time(), self._key(call_id)))

    # -- start ------------------------------------------------------------------------------------------------
    def start(self, call_id: str, caller: str | None) -> Step:
        self._forget_old()
        caller = international(caller) if caller and any(ch.isdigit() for ch in caller) else ""
        sender = self.bot.phone_hash(caller) if caller else "anon:" + self._key(call_id)
        # a redial within 15 minutes continues the same conversation; caller ID is NOT proof, so no phone_hash
        conv, _ = conversation_for(self.bot, self.store, "phone", sender, float(self.pc.get("redial_minutes", 15)) / 60)
        st = {"cid": conv["id"], "caller": caller, "lang": conv.get("lang") or "ar", "menu": None,
              "silences": 0, "turns": 0, "booked": False, "handoff": False, "at": time.time()}
        with self.lock:
            self.calls[call_id] = st
        self._record(call_id, "answered", conv["id"])
        clinic = self.cfg.clinic
        lang = st["lang"]
        hello = speakable(say(lang, "greeting", assistant=self.cfg["brand"]["assistant_name"], clinic=clinic["name"],
                              emergency=spoken_number(clinic["emergency"])), lang)
        log.info("call started %s", self._key(call_id)[:8])
        return Step([hello, say(lang, "hello")], lang=lang)

    # -- one turn ---------------------------------------------------------------------------------------------
    def turn(self, call_id: str, speech: str | None = None, digits: str | None = None) -> Step:
        with self.lock:
            st = self.calls.get(call_id)
        if not st:
            return Step([say("ar", "error")], listen="none", hangup=True)
        lang = st["lang"]
        speech = (speech or "").strip()
        digits = "".join(d for d in (digits or "") if d.isdigit())
        st["turns"] += 1
        if st["turns"] > self.max_turns:
            return self._handoff_step(st, [say(lang, "too_long")])
        if not speech and not digits:
            st["silences"] += 1
            if st["silences"] >= 2:
                return Step([say(lang, "bye_silence")], listen="none", hangup=True, lang=lang)
            return self._repeat(st, [say(lang, "silence")])
        st["silences"] = 0
        conv = self.bot._load(st["cid"])
        menu = st["menu"] or {}
        if not digits and menu.get("kind") == "action" and len(speech.split()) <= 3:
            # «نعم» / «أكد» / «لا»: a spoken answer to the confirm question is never taken as the confirmation
            return self._repeat(st, [])
        try:
            if digits and menu.get("kind") == "action":
                if digits[:1] not in ("1", "2"):
                    return self._repeat(st, [say(lang, "not_understood")])
                result = self.bot.confirm(st["cid"], menu["id"], digits[:1] == "1").as_dict()
            elif digits and menu.get("kind") == "slots":
                n = int(digits[:1]) - 1 if digits[:1] != "0" else -1
                if not 0 <= n < len(menu["slots"]):
                    return self._repeat(st, [say(lang, "not_understood")])
                result = self.bot.pick_slot(st["cid"], menu["slots"][n]["slot_id"]).as_dict()   # the exact slot, like a tap
            elif digits and menu.get("kind") == "doctors":
                return self._doctor_times(st, menu, int(digits[:1]))
            elif digits and menu.get("kind") == "code":
                result = text_turn(self.bot, conv, digits)
            elif len(digits) >= 4:   # an ID or a number typed on the keypad (then #): handled like spoken digits
                result = text_turn(self.bot, conv, digits)
            elif digits:
                return self._repeat(st, [say(lang, "not_understood")])
            else:
                result = text_turn(self.bot, conv, speech)
        except Exception:
            log.exception("call turn failed")
            return Step([say(lang, "error")], listen="none", hangup=True, lang=lang)
        return self._render(st, result)

    def _repeat(self, st: dict, before: list[str]) -> Step:
        """Say something short, then repeat the open question (keys menu or code) so the caller knows what to do."""
        last = st.get("last")
        if last and last.listen in ("menu", "code"):
            tail = last.say[-2:] if (st.get("menu") or {}).get("kind") == "action" else last.say[-1:]   # summary + keys / keys
            return Step(before + tail, listen=last.listen, keys=last.keys, lang=st["lang"])
        return Step(before, lang=st["lang"])

    def _render(self, st: dict, result: dict) -> Step:
        lang = self.bot._lang(st["cid"])
        st["lang"] = lang
        ui = result.get("ui") or {}
        clinic = self.cfg.clinic
        out = []
        reply = speakable(result.get("reply") or "", lang)
        if ui.get("action") or ui.get("slots") or ui.get("verify"):
            # the call reads these from the real data itself, so the model's words are not needed here (seen live:
            # the model wrote «حجز حاوية حاوية...» next to a correct booking card; on a call it would be read aloud)
            reply = say(lang, "ready") if ui.get("action") else say(lang, "slots_intro") if ui.get("slots") else ""
            if (result.get("reply") or "").startswith(ch(lang, "verified")):   # common.text_turn after a correct code
                reply = speakable(ch(lang, "verified"), lang) + ". " + reply   # a full stop: the voice pauses
        if reply:
            out.append(reply)
        st["menu"] = None
        step = Step(out, lang=lang)
        if ui.get("done") == "book_appointment":
            st["booked"] = True
        if ui.get("emergency"):
            out.append(speakable(ch(lang, "emergency", number=spoken_number(clinic["emergency"])), lang))
        v = ui.get("verify")
        if v:
            out.append(say(lang, "code_sent", end=spaced(v["phone_end"])) if v.get("phone_end") else say(lang, "code_maybe"))
            if v.get("demo_code"):
                out.append(say(lang, "demo_code", code=spaced(v["demo_code"])))
            out.append(say(lang, "code_keys"))
            st["menu"] = {"kind": "code"}
            step.listen, step.keys = "code", 6
        if ui.get("slots"):
            st["menu"] = read_slots(out, ui, lang)
            step.listen, step.keys = "menu", 1
        a = ui.get("action")
        if a:
            out.append(speakable(a["summary"], lang))
            out.append(say(lang, "confirm_keys"))
            st["menu"] = {"kind": "action", "id": a["id"]}
            step.listen, step.keys = "menu", 1
        if ui.get("handoff"):
            return self._handoff_step(st, out)
        st["last"] = step
        return step

    # -- free times: a key in the «which doctor?» menu (the menus are read in phone_slots.py) -------------
    def _doctor_times(self, st: dict, menu: dict, k: int) -> Step:
        """A key in the «which doctor?» menu: that doctor's nearest times, found by code (no model call)."""
        docs = menu["doctors"]
        if not 1 <= k <= len(docs) + 1:
            return self._repeat(st, [say(st["lang"], "not_understood")])
        slots = menu["slots"]
        if k <= len(docs):
            ctx = self.bot._ctx(self.bot._load(st["cid"]))
            found = search_slots(ctx, SearchSlots.model_validate(menu["search"]), doctor_ids=[docs[k - 1]["id"]])["slots"]
            slots = [{**s, "day_en": day_en(s["day"])} for s in found] or slots
        return self._render(st, {"reply": "", "ui": {"slots": slots}})

    # -- staff ------------------------------------------------------------------------------------------------
    def _open_now(self) -> bool:
        """Reception answers now: the opening periods (a midday break is closed), with the calendar's clinic-wide
        closures (Eid) and special hours (Ramadan) on top (hours.is_open with the store)."""
        from ..hours import is_open
        return is_open(self.cfg, store=self.store)

    def _handoff_step(self, st: dict, out: list[str], transfer: bool = True) -> Step:
        lang = st["lang"]
        st["handoff"] = True
        number = self.cfg.secret("PHONE_TRANSFER_TO") or str(self.pc.get("transfer_to") or "")
        if transfer and number and self._open_now():   # nobody answers -> dial_result: the call-back below
            return Step(out + [say(lang, "transfer")], listen="none", transfer=number, lang=lang)
        with self.store.db() as c:
            h = c.execute("SELECT MAX(id) AS id FROM handoffs WHERE conversation_id=? AND status='open'", (st["cid"],)).fetchone()["id"]
            if h is None:
                h = self.bot._handoff(st["cid"], "مكالمة: المتصل يطلب موظف")
            if st["caller"]:
                c.execute("UPDATE handoffs SET callback_phone=? WHERE id=?", ("0" + st["caller"][3:] if st["caller"].startswith("966") else st["caller"], h))
        st["textback_done"] = True   # staff will call: no WhatsApp text-back on top
        return Step(out + [say(lang, "callback" if st["caller"] else "callback_hidden"), say(lang, "bye")],
                    listen="none", hangup=True, lang=lang)

    def dial_result(self, call_id: str, status: str) -> Step:
        """The transfer ended (Twilio <Dial action>): answered -> done; no answer, busy or failed -> a call-back."""
        with self.lock:
            st = self.calls.get(call_id)
        if not st or status in ("completed", "answered"):
            return Step([], listen="none", hangup=True, lang=st["lang"] if st else "ar")
        return self._handoff_step(st, [], transfer=False)

    # -- end of call ------------------------------------------------------------------------------------------
    def ended(self, call_id: str) -> str:
        """The provider says the call is over. Returns the outcome: booked | handoff | textback | ended."""
        with self.lock:
            st = self.calls.pop(call_id, None)
        if not st:
            return "unknown"
        outcome = "booked" if st["booked"] else "handoff" if st["handoff"] else "ended"
        if outcome == "ended" and st["caller"] and not st.get("textback_done"):
            if self.send_textback(st["caller"], st["lang"]):
                outcome = "textback"
        self._record(call_id, "answered", outcome=outcome)
        log.info("call ended %s: %s", self._key(call_id)[:8], outcome)
        return outcome

    def missed(self, caller: str, lang: str = "ar") -> bool:
        """The clinic's own phone missed a call (its phone system tells us): text the caller on WhatsApp."""
        caller = international(caller)
        call_id = f"missed:{caller}:{int(time.time())}"
        self._record(call_id, "missed")
        ok = self.send_textback(caller, lang)
        self._record(call_id, "missed", outcome="textback" if ok else "ended")
        return ok

    def send_textback(self, caller: str, lang: str) -> bool:
        if not self.textback or not self.pc.get("textback", True):
            return False
        if not first_time(self.store, "textback", f"{self.bot.phone_hash(caller)}:{int(time.time() // 43200)}"):
            return False   # once per 12 hours per number: never spam a patient who calls twice
        try:
            return bool(self.textback(caller, lang))
        except Exception:
            log.exception("text-back failed")
            return False

    def _forget_old(self):
        with self.lock:
            for k in [k for k, v in self.calls.items() if time.time() - v["at"] > CALL_TTL]:
                self.calls.pop(k, None)
