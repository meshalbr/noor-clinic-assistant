"""Hand-offs to staff (docs/UPGRADE-PLAN.md WP5): the request row, the per-category rules and the "staff" state.

    create         one open request per conversation and category, with the verified patient (if any); the code
                   may add the file it is about and the number to call (never shown to the patient)
    transfer       the transfer_to_human tool. requests.<category> in clinic.yaml may say
                       verified: true    the patient proves who they are first (results, reports ...)
                       reply: "..."      a fixed answer written by the clinic, said instead of the model's words
                       handoff: false    answer only, no staff request
    finish         the last touch on every reply: the fixed answer, on the web a mobile box when no phone is known,
                   and on the messaging channels the privacy notice in front of the first reply (ai/intake.py)
    set_contact    the mobile typed in that box goes straight to the request row; the model never sees it
    resolve        the request is closed, its contact deleted, and the assistant answers the conversation again
While staff hold a conversation (conversations.status='staff', set by the first staff reply, api/inbox.py) the
patient's messages are kept for them and no model call is made (Assistant.message): never bot and staff at once.
Contacts (callback_phone, channel_address) are kept only while the request is open: deleted on resolve and by the purge.
"""

from __future__ import annotations

import time

from ..core import logs
from ..core.text import fold_digits, mask_personal

log = logs.get("handoff")
# A file no code can reach (ai/identity.py no_mobile_file, ai/intake.py): the request staff get (REVIEW-2 N1-5)
NO_MOBILE = ("ملف بدون جوال: صاحبه حاول التحقق من المحادثة ولا يقدر يستلم رمز. تحققوا من هويته (اتصال أو حضور) وأضيفوا "
             "جواله من صفحة المراجعين، ولا تعطوا أي معلومة قبل التحقق")
GIVEN_BACK = ("A staff member handled the customer's request and closed it. You answer the customer again from now on; "
              "do not repeat what staff already said.")


def create(store, cid: str | None, reason: str, category: str = "human", *, callback_phone: str | None = None,
           patient_id: int | None = None, conn=None) -> int:
    """The open request for this conversation and category (made once). `patient_id`: the file it is about when the
    conversation is not verified (default: the verified patient); `callback_phone`: who staff should call (e.g. the
    phone on the file when its code could not be sent). Inside a transaction pass its `conn`."""
    if conn is None:
        with store.tx() as c:
            return create(store, cid, reason, category, callback_phone=callback_phone, patient_id=patient_id, conn=c)
    c = conn
    conv = c.execute("SELECT verified_patient_id FROM conversations WHERE id=?", (cid,)).fetchone() if cid else None
    same = c.execute("SELECT id FROM handoffs WHERE conversation_id=? AND status='open' AND COALESCE(category,'human')=?",
                     (cid, category)).fetchone() if cid else None
    if same:   # the button pressed twice, or the model transferring again: one request in the inbox
        if callback_phone:
            c.execute("UPDATE handoffs SET callback_phone=COALESCE(callback_phone, ?) WHERE id=?", (callback_phone, same["id"]))
        return same["id"]
    pid = patient_id or (conv["verified_patient_id"] if conv else None)
    cur = c.execute("INSERT INTO handoffs(conversation_id, created_at, reason, category, patient_id, callback_phone) "
                    "VALUES (?,?,?,?,?,?)", (cid, time.time(), mask_personal(reason)[:300], category, pid, callback_phone))
    store.audit(c, "assistant", "handoff", cid, {"id": cur.lastrowid, "category": category})
    log.info("handoff %s (%s)", cur.lastrowid, category)
    return cur.lastrowid


def transfer(bot, conv: dict, ctx, p, ui: dict) -> dict:
    """The transfer_to_human tool call, following the clinic's rule for the category."""
    category = p.category.value
    rule = (bot.config.raw.get("requests") or {}).get(category) or {}
    if rule.get("verified") and not ctx.verified_patient_id:
        return {"error": "verification_required", "message": "This request needs the patient's identity first. Ask for "
                "their national ID / Iqama number and call start_verification; once verified, call transfer_to_human again."}
    if rule.get("reply"):
        ui["fixed_reply"] = str(rule["reply"])
    if rule.get("handoff") is False:
        return {"status": "answered", "message": "Give the customer the clinic's answer: " + str(rule.get("reply") or "")}
    from ..clinic_tools import patients   # a mobile the patient typed (the model saw «[رقم الجوال]»): the number to call
    hid = create(bot.store, conv["id"], p.reason, category, callback_phone=patients.pending(bot.store, conv["id"]).get("mobile"))
    ui["handoff"] = True
    return {"status": "transferred", "handoff_id": hid, "message": "Tell the customer a staff member will contact them soon."}


def needs_contact(store, conv: dict) -> bool:
    """Web chat with no phone to call back (not verified, or no phone on the file): the page asks for a mobile."""
    if (conv.get("channel") or "web") != "web":
        return False   # WhatsApp, Instagram, Messenger: replies go back in the channel; phone: the caller's number
    with store.db() as c:
        p = c.execute("SELECT phone FROM patients WHERE id=?", (conv.get("verified_patient_id"),)).fetchone()
    return not (p and p["phone"])


def finish(store, conv: dict, res):
    fixed = res.ui.pop("fixed_reply", None)
    if fixed:
        res.reply = fixed
    if res.ui.get("handoff") and needs_contact(store, conv):
        res.ui["contact"] = True
    return with_notice(store, conv, res)


def with_notice(store, conv: dict, res):
    """The privacy notice ai/intake.py found due (conv["_notice"]) goes in front of the reply, once: marked shown only
    now, so a reply that never went out (the model down) leaves it for the next one. After the answer cache, so a
    cached answer never carries it to another patient. Calling it twice adds it once."""
    notice = conv.pop("_notice", None)
    if notice:
        from ..clinic_tools import patients   # the conversation's identity steps (patients.id_pending)
        patients.set_pending(store, conv["id"], notice=1)
        res.reply = notice + "\n\n" + (res.reply or "")
    return res


def clean_mobile(text: str) -> str | None:
    """A mobile typed by the patient: Saudi numbers as 05XXXXXXXX, others as +<country><number>; None if not a number."""
    raw = fold_digits(text or "").strip()
    d = "".join(ch for ch in raw if ch.isdigit())
    if d.startswith("00"):
        d, raw = d[2:], "+"
    if d.startswith("9665") and len(d) == 12:
        return "0" + d[3:]
    if d.startswith("05") and len(d) == 10:
        return d
    return "+" + d if raw.startswith("+") and 8 <= len(d) <= 15 else None


def set_contact(store, cid: str, phone: str) -> bool:
    """The number to call back, on the conversation's newest open request."""
    with store.tx() as c:
        n = c.execute("UPDATE handoffs SET callback_phone=? WHERE id=(SELECT MAX(id) FROM handoffs WHERE conversation_id=? "
                      "AND status='open')", (phone, cid)).rowcount
        if n:
            store.audit(c, "customer", "handoff_contact", cid, {"end": phone[-2:]})
    return bool(n)


def resolve(bot, hid: int, username: str) -> bool:
    """Close a request: its contact is deleted; with no other open request the assistant answers again."""
    store = bot.store
    with store.tx() as c:
        h = c.execute("SELECT conversation_id FROM handoffs WHERE id=?", (hid,)).fetchone()
        if not h:
            return False
        cid = h["conversation_id"]
        c.execute("UPDATE handoffs SET status='resolved', resolved_at=?, resolved_by=?, callback_phone=NULL, channel_address=NULL "
                  "WHERE id=?", (time.time(), username, hid))
        others = cid and c.execute("SELECT 1 FROM handoffs WHERE conversation_id=? AND status='open'", (cid,)).fetchone()
        back = bool(cid) and not others and c.execute("UPDATE conversations SET status='open' WHERE id=? AND status='staff'",
                                                      (cid,)).rowcount == 1
        store.audit(c, username, "handoff_resolved", cid, {"id": hid})
    if back:
        bot._note(cid, GIVEN_BACK)
    return True
