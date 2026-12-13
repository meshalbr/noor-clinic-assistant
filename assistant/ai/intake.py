"""What happens to a patient's identity before the model sees a message (Assistant._intercept_id), and how a new
patient opens a file from the chat.

Each customer message, before the model:
  1. privacy.notice (on in every new clinic: tenants.py) goes in front of the first reply on channels without the web
     page's own notice: marked here (conv["_notice"]) and added by handoff.finish, so the gates never run twice
  2. a registration whose mobile was just proven gets its Confirm card, written by code (0 tokens)
  3. an ID number (every kind: identity.accepted_ids, passports keep their letters) is taken OUT of the message: the
     model sees «[رقم الهوية]», the server keeps the number (patients.id_pending, an hour) and starts the code itself;
     a mobile number likewise becomes «[رقم الجوال]» (kept for register_patient and the staff request's call-back)
  4. WhatsApp: a sender whose proven number is on exactly one file is verified at once (no ID asked); a number on
     several files is asked for the patient's first name first
New patient (register_patient, registration.mode not off): the mobile is proven by a code sent to it; then the Confirm
card; only Confirm opens the file (clinic_tools/intake_tools.py). If the ID already has a file the normal code goes to
the phone ON THAT FILE and every answer looks the same, so registering never takes over a file and never tells whether
an ID exists. That holds on WhatsApp too: being the sender of the typed mobile no longer skips the code (it showed the
card for a new ID only, REVIEW-1 P1-7); an existing ID from another number also opens a staff request («غير رقمه»).
The one signal left is outside the chat: a code reaches the typed mobile only when the ID has no file (SECURITY.md).
Attempts are limited per WhatsApp number or web IP (security.registrations_per_hour). While the clinic is in demo mode
a real clinic's chat opens no file at all (Config.demo_refusal); the made-up demo clinic may.
"""

from __future__ import annotations

import hmac
import json
import time

from . import handoff
from ..clinic_tools import patients
from ..clinic_tools.intake_tools import RegisterPatient, registration_data
from ..clinic_tools.tools import ToolError
from ..core import logs
from ..core.text import find_ids, find_phones, fold_digits, mask_personal, normalize

log = logs.get("intake")
PLACEHOLDER = {"passport": "[رقم الجواز]"}   # every other kind: «[رقم الهوية]»
MOBILE = "[رقم الجوال]"   # a mobile typed in the chat, as the model sees it (_take_mobile)
TEXT = {"ar": {"card": "تم التأكد من جوالك ✅ راجع بيانات ملفك الجديد واضغط «تأكيد».",
               "choose": "هذا الرقم مسجل على أكثر من ملف عندنا. اكتب الاسم الأول لصاحب الطلب لو سمحت."},
        "en": {"card": "Your mobile is confirmed ✅ Check your new file's details and press «Confirm».",
               "choose": "This number is on more than one file here. Please write the first name of the patient."}}
CODE_SENT = {"status": "code_sent", "message": "A code was sent to the mobile the customer gave. Ask them to type it in "
             "the box on screen; then they check the new file's details and press Confirm."}


class IntakeMixin:
    """Mixed into Assistant through IdentityMixin: uses self.store, self.config, self.sec, send_code, _mark_verified."""

    def _intercept_id(self, conv: dict, text: str):
        """Called by Assistant._answer just before the model. Returns (text for the model, a finished Result or None).
        The code box or card made here reaches the reply through conv["_ui"] (Assistant._loop)."""
        cid, ui = conv["id"], {}
        conv["_ui"] = ui
        state = patients.pending(self.store, cid)
        notice = self.config.privacy_notice(conv.get("lang") or "ar")
        if notice and conv.get("channel") != "web" and not state.get("notice") and not conv["verified_patient_id"]:
            conv["_notice"] = notice   # once, in front of this reply (handoff.with_notice); the web page shows its own
        if state.get("state") == "proven" and state.get("reg") and not conv["verified_patient_id"]:
            card = self._registration_card(conv, state["reg"], ui, text)
            if card:
                return text, card
        kinds = self.config["identity"]["accepted_ids"]
        found = find_ids(text, kinds)
        if found:
            text = fold_digits(text)
            for kind, _, raw in found:
                text = text.replace(raw, PLACEHOLDER.get(kind, "[رقم الهوية]"))
            kind, number, _ = found[0]
            patients.set_pending(self.store, cid, kind=kind, number=number)
            if not conv["verified_patient_id"]:
                conv["_id_result"] = self.send_code(conv, number, ui)
            log.info("an ID (%s) was taken out of the message", kind)
        text = self._take_mobile(cid, text)
        if not found and conv.get("channel_phone_hash") and not conv["verified_patient_id"] and not conv["otp_hash"]:
            early = self._by_sender(conv, text, state)
            if early:
                return text, early
        conv.update(self._load(cid))   # verified or a code pending: the model's state line and tools follow at once
        return text, None

    def _take_mobile(self, cid: str, text: str) -> str:
        """A mobile typed in the message is taken out like an ID (REVIEW-2 N2-10): the model sees «[رقم الجوال]», the
        server keeps the number (id_pending.mobile, an hour) for register_patient and for the staff request's call-back."""
        phones = find_phones(text)
        if not phones:
            return text
        text = fold_digits(text)
        for raw, _ in phones:
            text = text.replace(raw, MOBILE)
        number = patients.normal_phone(phones[0][1])
        if number:
            patients.set_pending(self.store, cid, mobile=number)
        log.info("a mobile number was taken out of the message")
        return text

    def _by_sender(self, conv: dict, text: str, state: dict):
        """WhatsApp proved the sender's number. One file on it: verified now. Several: which first name (asked once)."""
        files = patients.find_by_phone_hash(self.store, conv["channel_phone_hash"])
        if len(files) == 1:
            self._mark_verified(conv["id"], files[0]["id"], "verified_by_channel_phone")
            return None
        if len(files) < 2 or state.get("choose") == "done":
            return None
        if not state.get("choose"):
            patients.set_pending(self.store, conv["id"], choose=json.dumps([f["id"] for f in files]))
            reply = TEXT.get(conv.get("lang"), TEXT["ar"])["choose"]
            self._remember(conv["id"], text, reply)
            return self._result(reply, {}, "choose_file")
        ids, want = json.loads(state["choose"]), normalize(text).split()[:1]
        match = [f for f in files if f["id"] in ids and want and normalize(f["name"]).split()[0] == want[0]]
        patients.set_pending(self.store, conv["id"], choose="done")
        if len(match) == 1:
            self._mark_verified(conv["id"], match[0]["id"], "verified_by_channel_phone")
        return None   # no clear match: the usual way (the ID and its code)

    # ------------------------------------------------------------------------------------------ new patients
    def propose(self, conv: dict, ctx, name: str, p, ui: dict) -> dict:
        """register_patient needs its mobile proven before the Confirm card; every other change goes straight to it."""
        if name != "register_patient":
            return super().propose(conv, ctx, name, p, ui)
        try:
            d = registration_data(ctx, p)
        except ToolError as e:
            if e.code != "registration_off":
                raise
            why = ("العيادة في وضع التجربة، أوقفوه أولاً (go-live) ثم" if self.config.demo_refusal() else
                   "فتح الملفات من المحادثة مقفل:")
            hid = self._handoff(conv["id"], f"مراجع جديد يبي يفتح ملف ({why} افتحوا له ملف)", "new_patient")
            ui["handoff"] = True
            return {"status": "transferred", "handoff_id": hid, "message": "Opening files from the chat is off here; "
                    "reception was asked to open the file. Tell the customer a staff member will contact them soon."}
        cid = conv["id"]
        state = patients.pending(self.store, cid)
        if state.get("state") in ("proven", "carded") and (state.get("reg") or {}).get("phone") == d["phone"] \
                and state["reg"]["national_id"] == d["national_id"]:
            patients.set_pending(self.store, cid, reg=d, state="carded")
            return super().propose(conv, ctx, name, p, ui)   # the same mobile was proven already
        if self._registrations_lately(conv) >= self.sec.get("registrations_per_hour", 5):
            return {"error": "too_many_registrations", "message": "Too many new files were asked from this device or "
                    "number. Offer transfer_to_human: reception opens the file."}   # the same for every ID
        with self.store.db() as c:
            old = c.execute("SELECT id, phone FROM patients WHERE national_id=?", (d["national_id"],)).fetchone()
        sender = conv.get("channel_phone_hash")
        if sender and old and old["phone"] and hmac.compare_digest(sender, self.phone_hash(old["phone"])):
            self.send_code(conv, d["national_id"], ui)   # the file's own phone: its owner, verified as usual
            return {"status": "verified", "message": "This person already has a file and writes from its phone: they "
                    "are verified now. Continue with their request."}
        # From here every ID gets the same answer, the same box and the same count of codes. A WhatsApp sender who IS
        # the typed mobile still gets a code (no shortcut to the card: it would show only for an ID with no file).
        patients.set_pending(self.store, cid, reg=d, state="existing" if old else "code_sent")
        with self.store.db() as c:
            self.store.audit(c, "customer", "registration_started", cid, {})
        same_message = (conv.get("_id_result") or {}).get("status") == "code_sent_if_registered"   # the ID was in it
        if not same_message and conv["otp_sends"] >= self.sec["otp_sends_per_conversation"]:
            return {"error": "too_many_codes", "message": "Too many codes in this chat. Offer transfer_to_human."}
        if old and old["phone"]:   # the normal code, to the phone ON THE FILE (never to the mobile typed now)
            if not same_message:   # else it went already, for the ID in this very message
                conv.pop("_id_result", None)
                self.send_code(conv, d["national_id"], ui)
        else:   # a new file: the code proves the mobile; an existing file without a phone gets a box no code opens
            self._new_code(conv, None, None if old else d["phone"], ui, {"registration": True}, count=not same_message)
        if old and not old["phone"]:   # staff side only: a file no code can reach; the typed mobile to call
            handoff.create(self.store, cid, handoff.NO_MOBILE + "، والجوال اللي كتبه للاتصال", "human", callback_phone=d["phone"],
                           patient_id=old["id"])
        elif old and old["phone"] != d["phone"]:   # staff side only: a patient whose number changed, or someone else
            handoff.create(self.store, cid, "مراجع له ملف يطلب فتح ملف من جوال غير المسجل (يقول غير رقمه؟): تحققوا من "
                           "هويته حضوريًا أو بالاتصال على الجوال المسجل قبل أي تغيير، والجوال الجديد للاتصال",
                           "new_patient", callback_phone=d["phone"], patient_id=old["id"])
        ui.setdefault("verify", {"minutes": self.sec["otp_minutes"]}).pop("phone_end", None)
        return dict(CODE_SENT)

    def _registrations_lately(self, conv: dict) -> int:
        """register_patient attempts in the last hour from this WhatsApp number, or else from this web IP (hashed)."""
        key = "channel_phone_hash" if conv.get("channel_phone_hash") else "ip_hash"
        if not conv.get(key):
            return 0
        with self.store.db() as c:
            return c.execute(f"SELECT COUNT(*) FROM audit a JOIN conversations c ON c.id=a.conversation_id WHERE "
                             f"a.event='registration_started' AND a.at>? AND c.{key}=?", (time.time() - 3600, conv[key])).fetchone()[0]

    def _registration_card(self, conv: dict, reg: dict, ui: dict, user_text: str):
        """After the mobile code: the Confirm card for the new file, with a fixed line (no model call)."""
        p = RegisterPatient(full_name=reg["name"], birth_date=reg["birth_date"], gender=reg["gender"], mobile=reg["phone"])
        try:
            super().propose(conv, self._ctx(conv), "register_patient", p, ui)
        except ToolError as e:
            log.info("registration card not possible: %s", e.code)
            return None
        patients.set_pending(self.store, conv["id"], state="carded")
        reply = TEXT.get(conv.get("lang"), TEXT["ar"])["card"]
        self._remember(conv["id"], user_text, reply)
        return self._result(reply, ui, "registration_card")

    # ------------------------------------------------------------------------------------------ helpers
    def _remember(self, cid: str, user_text: str, reply: str) -> None:
        """A turn answered by code still goes into the model's view of the conversation (masked, like every turn)."""
        hist = json.loads(self._load(cid)["history"]) + [{"role": "user", "content": mask_personal(user_text)},
                                                         {"role": "assistant", "content": reply}]
        with self.store.db() as c:
            c.execute("UPDATE conversations SET history=? WHERE id=?", (json.dumps(hist[-60:], ensure_ascii=False), cid))

    @staticmethod
    def _result(reply: str, ui: dict, path: str):
        from .agent import Result   # local import: agent imports this module
        return Result(reply, ui, meta={"path": path})
