"""Identity: the one-time code that proves a customer owns a patient file.

- The code is sent by SMS to the phone already registered on the file (channels/sms.py). Demo mode shows it on
  screen instead, except for your own test numbers (SMS_TEST_NUMBERS), which get a real SMS, and ONLY for a made-up
  file (patients.demo: the seeded demo patients, the test file). A real file in a clinic still in demo mode gets no
  code at all: staff get a request to call the phone on the file and the owner an alert to go live (tenants.go_live).
- The model never sees the code; the customer types it in a box that talks to the server directly. The model never
  sees the ID either: the server takes it out of the message and starts the code itself (ai/intake.py).
- Same reply whether the ID exists or not, so nobody can use the chat to test who is a patient. Outside demo mode the
  code box does not show the end of the phone number either (it would tell that a file exists).
- Codes are stored as HMAC hashes, expire after a few minutes, allow a few attempts, and a conversation can
  request only a few codes.
- After success the conversation may act for the patient and the people registered under them (children up to
  policies.dependant_max_age, relatives linked by staff), nobody else.
- WhatsApp: the sender's number is proven by WhatsApp (the same thing a code to that phone proves). When it is the
  phone registered on the file, the customer is verified without a code (audit: verified_by_channel_phone). From any
  other number the code goes to the registered phone as usual; the channel catches the typed code before the model.
- A new patient's code proves the mobile they gave (ai/intake.py): it opens no file by itself, the Confirm card does.
- Phones are compared as HMAC hashes with a server secret: the conversation never stores the sender's number.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time

from .. import ops
from ..clinic_tools import patients
from ..clinic_tools.tools import normalize_national_id
from ..core import logs
from ..core.store import now_riyadh
from ..core.text import clean_input, fold_digits, id_kind
from . import handoff
from .intake import IntakeMixin

log = logs.get("identity")
CODE_SENT = {"status": "code_sent_if_registered",
             "message": "If this ID is registered with a mobile, a code was sent to that mobile. Ask the customer to type it "
                        "in the box on screen. Tell them too: if no code comes within two minutes, a staff member can "
                        "contact them (offer transfer_to_human) or they can call or visit the clinic; a child's file is "
                        "opened with the guardian's own ID."}
ops.ALERT_TEXT.setdefault("demo_real_files", "العيادة في وضع التجربة وفيها ملفات مراجعين حقيقية: رموز التحقق لا تظهر ولا "
                                             "ترسل لهم. أوقفوا وضع التجربة: python -m assistant.cli go-live")


class IdentityMixin(IntakeMixin):
    """Mixed into Assistant (ai/agent.py): uses self.store, self.sec, self._load."""

    def _code_hash(self, cid: str, code: str) -> str:
        return hmac.new(cid.encode(), code.encode(), hashlib.sha256).hexdigest()

    def phone_hash(self, phone: str) -> str:
        """A phone number as an HMAC with this server's secret: 0551234567, +966551234567 and 966551234567 match."""
        with self.store.db() as c:
            return patients.hash_phone(c, phone)

    def send_code(self, conv: dict, national_id: str, ui: dict) -> dict:
        """Tool start_verification. Returns what the model sees; puts the code box in `ui`."""
        if conv.get("_id_result") is not None:   # the server already did it for the ID in this message (ai/intake.py)
            return conv["_id_result"]
        cid = conv["id"]
        if conv["otp_sends"] >= self.sec["otp_sends_per_conversation"]:
            return {"error": "too_many_codes", "message": "Too many codes in this chat. Offer transfer_to_human."}
        nid = normalize_national_id(national_id)
        if not id_kind(nid):   # the placeholder «[رقم الهوية]»: the number the customer typed in this conversation
            nid = normalize_national_id(patients.pending(self.store, cid).get("number") or "")
        kinds = self.config["identity"]["accepted_ids"]
        if not nid:
            return {"error": "id_needed", "message": "Ask the customer to type their ID number in a message; the server reads it."}
        if id_kind(nid) not in kinds:
            return {"error": "id_kind_not_accepted", "message": "This clinic verifies with: " + ", ".join(kinds) +
                    ". Ask for one of those, or offer transfer_to_human."}
        with self.store.db() as c:
            pat = c.execute("SELECT id, phone, guardian_id FROM patients WHERE national_id=? AND status!='inactive'", (nid,)).fetchone()
        if pat and not pat["phone"] and pat["guardian_id"]:
            # a child's file with no phone of its own: a box no code opens, and the same answer as any ID (CODE_SENT
            # says what to do when no code comes), so the chat never tells that a child has a file here
            self._new_code(conv, None, None, ui, {"found": True, "child_file": True})
            log.info("code requested for a file with no phone of its own")
            return dict(CODE_SENT)
        if pat and pat["phone"] and conv.get("channel_phone_hash") and hmac.compare_digest(conv["channel_phone_hash"], self.phone_hash(pat["phone"])):
            first = self._mark_verified(cid, pat["id"], "verified_by_channel_phone")
            ui["verified"] = {"first_name": first}
            log.info("verified by the channel's proven phone")
            return {"status": "verified", "message": f"Verified: {first} writes from the phone registered on this file. "
                    "Tell them in one short sentence they are verified, then continue with their request."}
        self._new_code(conv, pat["id"] if pat else None, pat["phone"] if pat else None, ui, {"found": bool(pat)})
        if pat and not pat["phone"]:
            self.no_mobile_file(cid, pat["id"])
        log.info("code requested (file found: %s)", bool(pat))
        return dict(CODE_SENT)

    def no_mobile_file(self, cid: str, pid: int) -> None:
        """A file with no mobile at all (a CSV row with a landline, an old export) can never receive a code. The outward
        answer stays CODE_SENT, the same for every ID (the chat never tells who has a file; its text says what to do
        when no code comes); staff get a request with the file (handoff.NO_MOBILE), on WhatsApp with the sender's
        number (channels/outbox.note_contact), and «كلم موظف» on the web adds a mobile to the same request."""
        handoff.create(self.store, cid, handoff.NO_MOBILE, "human", patient_id=pid)
        with self.store.db() as c:
            self.store.audit(c, "system", "otp_no_mobile", cid, {"patient": pid})
        log.info("code requested for a file with no mobile: staff request made")

    def _new_code(self, conv: dict, pid: int | None, phone: str | None, ui: dict, audit: dict, count: bool = True) -> None:
        """A fresh code for this conversation, sent to `phone` (none: nothing is sent, the box looks the same).
        count=False: it replaces the box made for the ID earlier in this same message (one message, one code)."""
        cid = conv["id"]
        code = f"{secrets.randbelow(10**6):06d}"
        expires = time.time() + 60 * self.sec["otp_minutes"]
        with self.store.tx() as c:
            c.execute("UPDATE conversations SET otp_hash=?, otp_patient_id=?, otp_expires=?, otp_attempts=0, "
                      "otp_sends=otp_sends+? WHERE id=?", (self._code_hash(cid, code), pid, expires, int(count), cid))
            made_up = c.execute("SELECT demo FROM patients WHERE id=?", (pid,)).fetchone()["demo"] if pid else self.config.fictional
            self.store.audit(c, "assistant", "otp_sent", cid, audit)
        conv["otp_expires"], conv["otp_sends"] = expires, conv["otp_sends"] + int(count)
        ui["verify"] = {"minutes": self.sec["otp_minutes"]}
        if not phone:
            return
        # Demo mode shows the code only for a made-up file (or a registration in the made-up demo clinic). Never for a
        # real file: anyone who typed a real patient's ID would be in their file (REVIEW-1 P0-3).
        on_screen = bool(self.sec["demo_mode"] and made_up)
        if on_screen:
            ui["verify"]["phone_end"] = phone[-2:]   # demo only: a real clinic does not tell which files exist
        sent = self._deliver_code(phone, code)
        if on_screen and not sent:
            ui["verify"]["demo_code"] = code   # demo: on screen, unless it really went by SMS to a test phone
        elif not sent:
            # Not delivered: real mode and the SMS/WhatsApp failed, or a real file while the clinic is still in demo
            # mode. The patient gets the same answer as for any ID (the chat cannot be used to test who is a patient);
            # staff get a request with the phone ON THE FILE to call (never shown to the patient), and it is audited.
            demo = bool(self.sec["demo_mode"])
            with self.store.tx() as c:
                self.store.audit(c, "system", "otp_withheld_demo" if demo else "otp_send_failed", cid, {})
            reason = ("العيادة في وضع التجربة وهذا ملف حقيقي: رمز التحقق لم يظهر ولم يُرسل. أوقفوا وضع التجربة، واتصلوا "
                      "على الجوال المسجل في الملف" if demo else
                      "رمز التحقق لم يُرسل (خلل في الرسائل): اتصلوا على الجوال المسجل في الملف" if pid else
                      "رمز فتح ملف جديد لم يُرسل (خلل في الرسائل): اتصلوا على الجوال اللي كتبه المراجع")
            handoff.create(self.store, cid, reason + "، ولا تعطوا أي معلومة لمن كتب الهوية قبل التحقق",
                           callback_phone=phone, patient_id=pid)
            ops.raise_alert(self.store, "demo_real_files" if demo else "code_not_sent", clinic=self.clinic.get("name", ""))
            log.error("code withheld: real file in demo mode" if demo else "code could not be delivered")

    # How codes reach the patient's phone: channels/sms.py (set first, by api/app.py) or, when no SMS provider is
    # configured, the WhatsApp authentication template (channels/whatsapp.py). Returns True only when accepted.
    code_sender = None

    def _deliver_code(self, phone: str, code: str) -> bool:
        if not self.code_sender:
            return False
        try:
            return bool(self.code_sender(phone, code))
        except Exception:
            log.exception("code delivery raised")   # the code itself is never logged
            return False

    def verify(self, cid: str, code: str) -> dict:
        """The code box on screen posts here."""
        conv = self._load(cid)
        # Arabic digits (٠٥٢٤٠٢) are common on phones, above all when the code is typed into a WhatsApp chat
        code = "".join(ch for ch in fold_digits(clean_input(code)) if ch.isdigit())[:6]
        if not conv["otp_hash"] or not conv["otp_expires"] or conv["otp_expires"] < time.time():
            return {"ok": False, "message": "انتهت صلاحية الرمز. اطلب رمز جديد."}
        if conv["otp_attempts"] >= self.sec["otp_attempts"]:
            return {"ok": False, "message": "محاولات كثيرة. اطلب رمز جديد أو كلم موظف."}
        state = patients.pending(self.store, cid) if conv["otp_patient_id"] is None else {}
        awaited = conv["otp_patient_id"] is not None or state.get("state") == "code_sent"
        good = awaited and hmac.compare_digest(conv["otp_hash"], self._code_hash(cid, code))
        with self.store.tx() as c:
            if not good:
                c.execute("UPDATE conversations SET otp_attempts=otp_attempts+1 WHERE id=?", (cid,))
                self.store.audit(c, "customer", "otp_failed", cid, {})
                left = self.sec["otp_attempts"] - conv["otp_attempts"] - 1
                log.info("code wrong, %d attempts left", max(left, 0))
                return {"ok": False, "message": f"الرمز غير صحيح. باقي {max(left, 0)} محاولات."}
            if conv["otp_patient_id"] is None:   # a new patient's mobile is proven; the Confirm card comes next
                c.execute("UPDATE conversations SET otp_hash=NULL, otp_expires=NULL WHERE id=?", (cid,))
                patients.set_pending(self.store, cid, c, state="proven")
                self.store.audit(c, "customer", "mobile_proven", cid, {})
        if conv["otp_patient_id"] is None:
            return {"ok": True, "first_name": state["reg"]["name"].split()[0]}
        return {"ok": True, "first_name": self._mark_verified(cid, conv["otp_patient_id"], "verified")}

    def _mark_verified(self, cid: str, pid: int, event: str) -> str:
        """The conversation may now act for patient `pid` and the people under them. Returns the first name."""
        with self.store.tx() as c:
            conv = c.execute("SELECT history FROM conversations WHERE id=?", (cid,)).fetchone()
            allowed = patients.allowed_ids(c, self.config, pid, now_riyadh().date())
            name = c.execute("SELECT name FROM patients WHERE id=?", (pid,)).fetchone()["name"]
            hist = json.loads(conv["history"]) + [{"role": "system", "content": f"The customer verified their identity: {name} "
                                                   f"(patient_id {pid}); registered family: {allowed[1:] or 'none'}."}]
            c.execute("UPDATE conversations SET verified_patient_id=?, allowed_ids=?, otp_hash=NULL, otp_expires=NULL, "
                      "history=? WHERE id=?", (pid, json.dumps(allowed), json.dumps(hist, ensure_ascii=False), cid))
            self.store.audit(c, "customer", event, cid, {"patient": pid})
            patients.set_pending(self.store, cid, c, kind=None, number=None, reg=None, state=None)   # the typed ID has done its job
        log.info("verified patient %s (family %s) via %s", pid, allowed[1:], event)
        return name.split()[0]
