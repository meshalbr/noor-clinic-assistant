"""Hand-off inbox (WP5): staff requests with category, patient and contact, the masked thread, a reply box.

    GET  /api/staff/handoffs               the requests: open first, those the patient wrote into while staff
                                           hold them on top (badge; the page asks again every 30 s)  permission "handoffs"
    POST /api/staff/handoffs/{id}/resolve  closed: contact deleted, the assistant answers again (ai/handoff.py)
    GET  /api/staff/inbox/{id}             the request and its conversation (masked, audited) permission "inbox"
    POST /api/staff/inbox/{id}/reply       a staff answer through the patient's channel (channels/outbox.py); once
                                           it reached the patient (sent, or on the web page) the conversation is
                                           held by staff and the bot stays silent, except for an emergency (997)
Same login, CSRF and role checks as api/staff.py (app.state.staff_auth). The full conversation id never leaves the
server: staff see an 8-character reference.
"""

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from ..ai import handoff
from ..channels import outbox
from ..channels.outbox import Outbox, local_phone

CATEGORY_AR = {"human": "يطلب موظف", "complaint": "شكوى", "billing": "فواتير ومبالغ", "results": "نتائج تحاليل أو أشعة",
               "refill": "صرف علاج", "report": "تقرير أو إجازة مرضية أو تحويل", "insurance_approval": "موافقة تأمين",
               "new_patient": "فتح ملف", "late": "تأخير أو تعذر الحضور", "other": "أخرى"}
CHANNEL_AR = {"web": "الموقع", "whatsapp": "واتساب", "messenger": "ماسنجر", "instagram": "إنستغرام", "phone": "مكالمة"}
REPLY_HERE = {"web", "whatsapp", "messenger", "instagram"}   # phone: staff call back
ROWS = ("SELECT h.id, h.conversation_id, h.created_at, h.reason, h.category, h.status, h.resolved_by, h.callback_phone, "
        "h.channel_address, h.patient_wrote_at, p.name AS patient, COALESCE(p.phone, g.phone) AS patient_phone, c.channel, c.status AS conv_status "
        "FROM handoffs h LEFT JOIN patients p ON p.id=h.patient_id LEFT JOIN patients g ON g.id=p.guardian_id "
        "LEFT JOIN conversations c ON c.id=h.conversation_id ")


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=1500)


def view(r) -> dict:
    """One request for the dashboard: whom to call and whether a reply can go back in the patient's channel."""
    is_open, channel = r["status"] == "open", r["channel"] or ""
    call = (r["callback_phone"] or local_phone(r["channel_address"]) or r["patient_phone"]) if is_open else None
    return {"id": r["id"], "ref": (r["conversation_id"] or "")[:8], "created_at": r["created_at"], "reason": r["reason"],
            "category": r["category"] or "human", "category_ar": CATEGORY_AR.get(r["category"] or "human", r["category"]),
            "status": r["status"], "resolved_by": r["resolved_by"], "patient": r["patient"], "channel": channel,
            "channel_ar": CHANNEL_AR.get(channel, channel),
            "callback_phone": r["callback_phone"] if is_open else None, "call": call,
            "reply_here": is_open and (channel == "web" or (channel in REPLY_HERE and bool(r["channel_address"]))),
            "with_staff": r["conv_status"] == "staff",
            "patient_wrote_at": r["patient_wrote_at"] if is_open else None,   # unanswered message (badge)
            "emergency": is_open and (r["reason"] or "").startswith(outbox.EMERGENCY_MARK)}


def register(app: FastAPI, d) -> None:
    """Adds this module's routes to the clinic's app (called from api/app.py)."""
    store, bot = d.store, d.bot
    staff, need = app.state.staff_auth
    outbox.ensure(store)

    def one(hid: int):
        with store.db() as c:
            r = c.execute(ROWS + "WHERE h.id=?", (hid,)).fetchone()
        if not r:
            raise HTTPException(404, "غير موجود")
        return r

    @app.get("/api/staff/handoffs")
    def handoffs(user=Depends(staff)):
        need(user, "handoffs")
        with store.db() as c:
            return [view(r) for r in c.execute(ROWS + "ORDER BY h.status='resolved', h.patient_wrote_at IS NULL, "
                                                      "h.patient_wrote_at DESC, h.created_at DESC LIMIT 100")]

    @app.post("/api/staff/handoffs/{hid}/resolve")
    def resolve(hid: int, user=Depends(staff)):
        need(user, "handoffs")
        r = one(hid)
        if not handoff.resolve(bot, hid, user["username"]):   # contact deleted (PDPL: kept only while needed)
            raise HTTPException(404, "غير موجود")
        if r["conversation_id"]:
            outbox.forget(store, r["conversation_id"])           # the clear-text web replies too
        return {"ok": True}

    @app.get("/api/staff/inbox/{hid}")
    def thread(hid: int, user=Depends(staff)):
        need(user, "inbox")
        r = one(hid)
        with store.db() as c:
            msgs = [dict(m) for m in c.execute("SELECT id, at, role, text FROM messages WHERE conversation_id=? ORDER BY id",
                                               (r["conversation_id"],))] if r["conversation_id"] else []
            store.audit(c, user["username"], "viewed_conversation", r["conversation_id"], {"handoff": hid})
        return {"handoff": view(r), "messages": msgs}   # texts were masked when written (ai/agent.py _log)

    @app.post("/api/staff/inbox/{hid}/reply")
    def reply(hid: int, body: Reply, user=Depends(staff)):
        need(user, "inbox")
        d.limit("reply:" + user["username"], 30, 60)
        r = one(hid)
        if r["status"] != "open" or not r["conversation_id"]:
            raise HTTPException(409, "الطلب مغلق")
        cid = r["conversation_id"]
        with store.db() as c:   # held by staff BEFORE sending: a message arriving meanwhile gets no bot answer
            was = c.execute("SELECT status FROM conversations WHERE id=?", (cid,)).fetchone()
            if not was:
                raise HTTPException(404, "المحادثة انتهت")
            c.execute("UPDATE conversations SET status='staff' WHERE id=?", (cid,))
        conv = bot._load(cid)
        delivery = Outbox(store, getattr(app.state, "whatsapp", None), getattr(app.state, "meta", None)).send(conv, body.text)
        if delivery not in Outbox.HOLDS:   # the patient got nothing: the assistant keeps answering them
            with store.db() as c:
                c.execute("UPDATE conversations SET status=? WHERE id=? AND status='staff'", (was["status"], cid))
        else:
            outbox.staff_answered(store, cid)
        bot._log(cid, "staff", body.text, {"by": user["username"], "delivery": delivery})   # masked (ai/records.py)
        with store.db() as c:
            store.audit(c, user["username"], "handoff_reply", cid, {"id": hid, "delivery": delivery})
        return {"ok": True, "delivery": delivery}
