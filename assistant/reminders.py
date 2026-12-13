"""Appointment reminders and the waiting list, by WhatsApp (SMS as a backup). Runs on a timer inside the server (api/app.py).

Reminders (when: reminder_plan.py, `reminders.schedule`, default one 36 h before): the reminder that comes while
cancelling is still allowed is the WhatsApp template channels.whatsapp.reminder_template with two buttons:
    «تأكيد الحضور»  the appointment is marked confirmed (the dashboard shows it)
    «إلغاء الموعد»  the usual review card with «تأكيد» / «إلغاء»: nothing changes until the patient confirms
Later ones (e.g. 3 h before) use reminder_note_template, without buttons. Each goes once per appointment and time.
The template's language follows the patient's last conversation (template_language / template_language_en). When
WhatsApp cannot send, the reminder goes by SMS (`reminders.sms_fallback`). Nothing is sent in `reminders.quiet_hours`.
No reminder goes for a visit the clinic calendar no longer allows (a closure, leave, Eid): it is on the staff list
(calendar.affected_appointments) until staff move it, cancel it or keep it.

Waiting list (clinic_tools/waitlist.py): a verified patient can ask for an earlier slot (tool join_waitlist), for one
specialty and optionally one doctor, branch or part of the day. A freed slot (cancelled or moved) is offered to the
oldest matching entry that can be messaged (template channels.whatsapp.waitlist_template, button «احجزه»); a freed slot
stays queued until an offer can be sent; a slot on a day the calendar closed is never offered. The tap gives the usual review card; if the patient already has an appointment
in that specialty, the card moves it instead of booking a second one. An offer not taken in `offer_hours` passes on.

Security: a button works only when pressed from the phone on the patient's file (or their guardian's, for a child):
WhatsApp proves the sender's number. In demo mode messages go only to the owner's test numbers.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta

from . import reminder_plan as plan
from .ai.i18n import day_en
from .channels.sms import Sms, international, test_numbers
from .clinic_tools import calendar, policy, waitlist
from .clinic_tools.search import specialties_en, specialty_name
from .clinic_tools.tools import AppointmentId, Book, Reschedule, ToolError, day_label
from .core import logs
from .core.store import now_riyadh

log = logs.get("reminders")
OFFER_MIN_HOURS = 2   # a freed slot starting sooner than this (or than the clinic's notice time) is too late to offer

# a booking rule refused a button's change (clinic_tools/policy.py): what the patient reads, and the hand-off category
# when staff must finish it (the button has no model to call transfer_to_human, so the code does it)
REFUSED = {"policy_24h": ("too_late", None), "policy_late_cancel": ("late_handoff", "late"),
           "policy_no_show": ("staff_booking", "other"), "policy_overlap": ("overlap", None), "policy_age": ("age", None),
           "slot_taken": ("slot_taken", None), "slot_too_soon": ("unavailable", None), "slot_too_far": ("unavailable", None),
           "slot_in_past": ("unavailable", None), "not_found": ("unavailable", None), "not_active": ("gone", None),
           "slot_closed": ("unavailable", None), "patient_inactive": ("staff_booking", "other")}


class Reminders:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS reminder_log(appointment_id INTEGER NOT NULL, slot_id INTEGER NOT NULL, step REAL NOT NULL,
        at REAL NOT NULL, channel TEXT NOT NULL, PRIMARY KEY(appointment_id, slot_id, step));
    """

    def __init__(self, cfg, bot, store, whatsapp, sms: Sms | None = None):
        """`sms`: the clinic's SMS client (api/app.py passes app.state.sms); used only when reminders.sms_fallback is on."""
        self.cfg, self.bot, self.store, self.wa = cfg, bot, store, whatsapp
        r = cfg.raw.get("reminders") or {}
        self.steps, self.quiet = plan.schedule(cfg), plan.quiet_hours(cfg)
        self.offer_hours = float(r.get("offer_hours", 2))
        self.sms = sms if r.get("sms_fallback", True) else None
        wa = (cfg.raw.get("channels") or {}).get("whatsapp") or {}
        self.reminder_template = cfg.secret("WHATSAPP_REMINDER_TEMPLATE") or wa.get("reminder_template") or ""
        self.note_template = cfg.secret("WHATSAPP_REMINDER_NOTE_TEMPLATE") or wa.get("reminder_note_template") or ""
        self.waitlist_template = cfg.secret("WHATSAPP_WAITLIST_TEMPLATE") or wa.get("waitlist_template") or ""
        self.languages = {"ar": wa.get("template_language", "ar"), "en": wa.get("template_language_en", "en")}
        self.tests = test_numbers(cfg)
        self.now = now_riyadh                      # tests move the clock
        with store.db() as c:
            c.executescript(self.SCHEMA)

    @property
    def change_hours(self) -> float:
        return float(self.cfg.policy("change_min_hours"))

    # -- who may receive / press ---------------------------------------------------------------------------------
    def _reach(self, c, patient_id: int) -> tuple[int | None, str | None, str]:
        """(the account that answers for this patient, its phone, the patient's first name): a child without a phone
        is reached through the guardian. The one place this is worked out (reminders, offers and buttons)."""
        p = c.execute("SELECT id, name, phone, guardian_id FROM patients WHERE id=?", (patient_id,)).fetchone()
        if not p:
            return None, None, ""
        owner, phone = p["id"], p["phone"]
        if not phone and p["guardian_id"]:
            g = c.execute("SELECT id, phone FROM patients WHERE id=?", (p["guardian_id"],)).fetchone()
            owner, phone = (g["id"], g["phone"]) if g else (None, None)
        return owner, phone, p["name"].split()[0]

    def _may_message(self, phone: str | None) -> bool:
        if not phone:
            return False
        return (not self.cfg.security["demo_mode"]) or international(phone) in self.tests

    def _lang(self, c, owner_id: int | None, phone: str | None) -> str:
        """The language of the patient's last conversation (verified, or from the same WhatsApp number)."""
        h = self.bot.phone_hash(phone) if phone else None
        r = c.execute("SELECT lang FROM conversations WHERE verified_patient_id=? OR (channel_phone_hash IS NOT NULL AND "
                      "channel_phone_hash=?) ORDER BY seen_at DESC LIMIT 1", (owner_id, h)).fetchone()
        return "en" if r and r["lang"] == "en" else "ar"

    def _ready(self, template: str) -> bool:
        return bool(self.wa and self.wa.enabled and template and (self.wa.token or self.wa.send != self.wa._post))

    def _template(self, phone: str, name: str, params: list[str], payloads: list[str], lang: str = "ar") -> bool:
        comps = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]
        comps += [{"type": "button", "sub_type": "quick_reply", "index": str(i), "parameters": [{"type": "payload", "payload": pl}]}
                  for i, pl in enumerate(payloads)]
        return self.wa.send({"messaging_product": "whatsapp", "recipient_type": "individual", "to": international(phone), "type": "template",
                             "template": {"name": name, "language": {"code": self.languages.get(lang, "ar")}, "components": comps}}) is not False

    # -- the timer -------------------------------------------------------------------------------------------------
    def run_once(self) -> dict:
        return {"reminders": self.send_reminders(), "offers": self.offer_freed_slots()}

    def send_reminders(self) -> int:
        now = self.now()
        if plan.is_quiet(self.quiet, now) or not self.steps:
            return 0
        now_s, hi = now.strftime("%Y-%m-%d %H:%M"), (now + timedelta(hours=self.steps[0])).strftime("%Y-%m-%d %H:%M")
        sent = 0
        with self.store.db() as c:
            due = c.execute("SELECT a.id, a.patient_id, a.slot_id, a.reminder_sent, s.start, d.name AS doctor, d.branch, "
                            "(SELECT COUNT(*) FROM reminder_log r WHERE r.appointment_id=a.id) AS logged FROM appointments a "
                            "JOIN slots s ON s.id=a.slot_id JOIN doctors d ON d.id=s.doctor_id "
                            "WHERE a.status='booked' AND s.start>? AND s.start<=?", (now_s, hi)).fetchall()
            off = calendar.visits_off(c, due)       # a closed day: staff handle it, no «نشوفك على خير»
            for a in due:
                if a["id"] in off:
                    continue
                step = plan.due_step((datetime.fromisoformat(a["start"]) - now).total_seconds() / 3600, self.steps, self.change_hours)
                if step is None or self._was_sent(c, a, step):
                    continue
                channel = self._remind(c, a, step == plan.button_step(self.steps, self.change_hours))
                if channel:
                    c.execute("INSERT OR IGNORE INTO reminder_log(appointment_id, slot_id, step, at, channel) VALUES (?,?,?,?,?)",
                              (a["id"], a["slot_id"], step, time.time(), channel))
                    c.execute("UPDATE appointments SET reminder_sent=COALESCE(reminder_sent, ?) WHERE id=?", (time.time(), a["id"]))
                    sent += 1
        if sent:
            log.info("reminders sent: %d", sent)
        return sent

    def _was_sent(self, c, a, step: float) -> bool:
        if c.execute("SELECT 1 FROM reminder_log WHERE appointment_id=? AND slot_id=? AND step=?", (a["id"], a["slot_id"], step)).fetchone():
            return True
        # a reminder sent before this log existed (reminder_sent only): that was the button one
        return bool(a["reminder_sent"] and not a["logged"] and step >= (plan.button_step(self.steps, self.change_hours) or 0))

    def _remind(self, c, a, buttons: bool) -> str | None:
        """Sends one reminder; returns the channel that took it (whatsapp | sms) or None."""
        owner, phone, first = self._reach(c, a["patient_id"])
        if not self._may_message(phone):
            return None
        lang = self._lang(c, owner, phone)
        day = day_label(a["start"])
        day = day_en(day) if lang == "en" else day
        branch = self.bot.branch_names.get(a["branch"], a["branch"])
        template = self.reminder_template if buttons else self.note_template
        if self._ready(template):
            payloads = [f"rem|{a['id']}|yes", f"rem|{a['id']}|no"] if buttons else []
            if self._template(phone, template, [first, day, a["doctor"], branch], payloads, lang):
                return "whatsapp"
        if self.sms and self.sms.ready:
            body = plan.text(lang, "sms_buttons" if buttons else "sms_note", day=day, doctor=a["doctor"], branch=branch,
                             hours=_num(self.change_hours), phone=self.cfg.clinic["phone"],
                             clinic=(self.cfg.clinic.get("name_en") or self.cfg.clinic["name"]) if lang == "en" else self.cfg.clinic["name"])
            if self.sms.send_text(phone, body):
                return "sms"
        return None

    def offer_freed_slots(self) -> int:
        now = self.now()
        with self.store.tx() as c:
            # offers not taken in time go back to the queue, and the slot is offered to the next patient
            for e in c.execute("SELECT id, offered_slot FROM waitlist WHERE status='offered' AND offered_at<?",
                               (time.time() - self.offer_hours * 3600,)).fetchall():
                c.execute("UPDATE waitlist SET status='waiting', offered_slot=NULL, offered_at=NULL WHERE id=?", (e["id"],))
                c.execute("INSERT INTO freed_slots(slot_id, at) VALUES (?,?)", (e["offered_slot"], time.time()))
        if plan.is_quiet(self.quiet, now) or not self._ready(self.waitlist_template):
            return 0                                    # the freed slots stay queued for the next run
        too_soon = max((now + timedelta(hours=OFFER_MIN_HOURS)).strftime("%Y-%m-%d %H:%M"), policy.earliest_start(self.cfg, now))
        with self.store.db() as c:
            freed = [r["slot_id"] for r in c.execute("SELECT slot_id, MIN(at) AS first FROM freed_slots GROUP BY slot_id ORDER BY first")]
        offers = 0
        for slot_id in freed:
            offer = self._match(slot_id, too_soon)
            if offer and self._send_offer(*offer):
                offers += 1
        if offers:
            log.info("waiting-list offers sent: %d", offers)
        return offers

    def _match(self, slot_id: int, too_soon: str):
        """The first waiting entry this freed slot fits AND that can be messaged; marks it offered. None = keep waiting."""
        with self.store.tx() as c:
            s = c.execute("SELECT s.id, s.start, s.booked, s.doctor_id, d.name AS doctor, d.specialty, d.branch FROM slots s "
                          "JOIN doctors d ON d.id=s.doctor_id WHERE s.id=?", (slot_id,)).fetchone()
            if not s or s["booked"] or s["start"] <= too_soon or calendar.slot_reason(c, s["id"]):
                c.execute("DELETE FROM freed_slots WHERE slot_id=?", (slot_id,))   # gone, taken, too late or a closed day
                return None
            for entry in waitlist.entries_for(c, s):
                owner, phone, first = self._reach(c, entry["patient_id"])
                if not self._may_message(phone):
                    continue                            # an entry that cannot be messaged never blocks the next one
                c.execute("UPDATE waitlist SET status='offered', offered_slot=?, offered_at=? WHERE id=?", (s["id"], time.time(), entry["id"]))
                c.execute("INSERT OR IGNORE INTO waitlist_offers(entry_id, slot_id, at) VALUES (?,?,?)", (entry["id"], s["id"], time.time()))
                c.execute("DELETE FROM freed_slots WHERE slot_id=?", (slot_id,))
                break
            else:
                return None
        with self.store.db() as c:                  # after the commit: the phone hash may write its key
            return dict(s), dict(entry), phone, first, self._lang(c, owner, phone)

    def _send_offer(self, s: dict, entry: dict, phone: str, first: str, lang: str) -> bool:
        spec, day = specialty_name(self.cfg, s["specialty"]), day_label(s["start"])
        spec, day = (specialties_en(self.cfg).get(spec, spec), day_en(day)) if lang == "en" else (spec, day)
        return self._template(phone, self.waitlist_template, [first, spec, day, s["doctor"]], [f"wl|{entry['id']}|{s['id']}"], lang)

    # -- a patient pressed a button in WhatsApp ----------------------------------------------------------------------
    def button(self, conv: dict, payload: str) -> dict:
        """Returns a Result-like dict for the WhatsApp channel to render."""
        parts = payload.split("|")
        try:
            if parts[0] == "rem" and len(parts) == 3:
                return self._reminder_reply(conv, int(parts[1]), parts[2] == "yes")
            if parts[0] == "wl" and len(parts) == 3:
                return self._take_offer(conv, int(parts[1]), int(parts[2]))
        except ValueError:
            pass
        return self._say(conv, "old_button")

    @staticmethod
    def _say(conv: dict, key: str, ui: dict | None = None, **kw) -> dict:
        return {"reply": plan.text(conv.get("lang") or "ar", key, **kw), "ui": ui or {}}

    def _owner_check(self, conv: dict, patient_id: int) -> int | None:
        """The verified account for this button: the patient or their guardian, proven by the sender's WhatsApp number."""
        with self.store.db() as c:
            owner_id, phone, _ = self._reach(c, patient_id)
        if not phone or not conv.get("channel_phone_hash") or self.bot.phone_hash(phone) != conv["channel_phone_hash"]:
            return None
        if conv.get("verified_patient_id") != owner_id:
            self.bot._mark_verified(conv["id"], owner_id, "verified_by_channel_phone")
        return owner_id

    def _reminder_reply(self, conv: dict, appt_id: int, yes: bool) -> dict:
        with self.store.db() as c:
            a = c.execute("SELECT a.*, s.start FROM appointments a JOIN slots s ON s.id=a.slot_id WHERE a.id=?", (appt_id,)).fetchone()
        if not a or a["status"] != "booked":
            return self._say(conv, "gone")
        if self._owner_check(conv, a["patient_id"]) is None:
            return self._say(conv, "not_owner")
        if yes:
            with self.store.tx() as c:
                c.execute("UPDATE appointments SET confirmed_at=? WHERE id=?", (time.time(), appt_id))
                self.store.audit(c, "customer", "attendance_confirmed", conv["id"], {"appointment": appt_id})
            day = day_label(a["start"])
            return self._say(conv, "confirmed", day=day_en(day) if conv.get("lang") == "en" else day)
        return self._propose(conv, "cancel_appointment", AppointmentId(appointment_id=appt_id), "cancel_card")

    def _take_offer(self, conv: dict, entry_id: int, slot_id: int) -> dict:
        with self.store.db() as c:
            e = c.execute("SELECT * FROM waitlist WHERE id=?", (entry_id,)).fetchone()
            s = c.execute("SELECT booked FROM slots WHERE id=?", (slot_id,)).fetchone()
        if not e or e["status"] != "offered" or e["offered_slot"] != slot_id:
            return self._say(conv, "offer_over")
        if self._owner_check(conv, e["patient_id"]) is None:
            return self._say(conv, "not_owner")
        if not s or s["booked"]:
            return self._say(conv, "offer_taken")
        cur = None
        if not policy.may_hold_another(self.cfg, e["specialty"]):   # one visit per specialty: move it to the earlier slot
            with self.store.db() as c:
                cur = policy.active_in_specialty(c, e["patient_id"], e["specialty"], self.now())
        if cur:
            return self._propose(conv, "reschedule_appointment", Reschedule(appointment_id=cur, new_slot_id=slot_id), "move_card")
        return self._propose(conv, "book_appointment", Book(patient_id=e["patient_id"], slot_id=slot_id, reason="من قائمة الانتظار"),
                             "book_card")

    def _propose(self, conv: dict, tool: str, params, key: str) -> dict:
        conv = self.bot._load(conv["id"])          # reload: the conversation may have just been verified
        ui: dict = {}
        try:
            self.bot.propose(conv, self.bot._ctx(conv), tool, params, ui)
        except ToolError as e:
            return self._refused(conv, tool, params, e.code)
        return self._say(conv, key, ui)

    def _refused(self, conv: dict, tool: str, params, code: str) -> dict:
        """A booking rule said no: the patient's answer, and a staff request where staff must finish the change."""
        key, category = REFUSED.get(code, ("failed", None))
        ui = {}
        if category:
            ref = getattr(params, "appointment_id", None) or getattr(params, "slot_id", None)
            self.bot._handoff(conv["id"], f"زر واتساب ({tool}): {code}، رقم {ref}", category)
            ui["handoff"] = True
        return self._say(conv, key, ui, hours=_num(self.change_hours), phone=self.cfg.clinic["phone"])


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)
