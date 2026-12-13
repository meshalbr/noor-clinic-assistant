"""Public chat routes. No login: the random conversation id is the key. Limited per IP and per conversation."""

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from ..ai import handoff
from ..ai.i18n import ch
from ..channels import outbox
from ..channels.doctor_tap import doctor_times
from ..clinic_tools import calendar_changes
from ..core import facts


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class Code(BaseModel):
    code: str = Field(min_length=4, max_length=12)


class Decision(BaseModel):
    accept: bool


class Mobile(BaseModel):
    mobile: str = Field(min_length=8, max_length=20)


def register(app: FastAPI, d) -> None:
    cfg, bot, store = d.cfg, d.bot, d.store
    lim = cfg.limits

    # Quick buttons answered from the clinic's facts: instant and free (no model call). Same wording as the fact articles
    # (the hours with the calendar's closures and Ramadan hours, like the hours article).
    quick_answers = {
        "hours": ("أوقات الدوام", lambda: calendar_changes.hours_text(store, cfg)),
        "prices": ("الأسعار", lambda: facts.price_text(cfg.clinic)),
        "insurance": ("التأمين", lambda: facts.insurance_text(cfg.clinic)),
        "branches": ("الفروع والمواقع", lambda: facts.branches_text(cfg.clinic)),
    }
    quick_to_model = {"book": "أبي أحجز موعد", "mine": "أبي أشوف مواعيدي"}

    def conversation(fn, cid, *args):
        """404 only for a conversation that does not exist; any other error stays an error (it was hidden as 404)."""
        try:
            bot._load(cid)
        except KeyError:
            raise HTTPException(404, "انتهت المحادثة، ابدأ محادثة جديدة.") from None
        return fn(cid, *args)

    @app.get("/api/config")
    def public_config():
        b = cfg["brand"]
        return {"clinic": cfg.clinic["name"], "clinic_en": cfg.clinic["name_en"], "assistant": b["assistant_name"],
                "primary": b["primary"], "accent": b["accent"], "phone": cfg.clinic["phone"],
                "emergency": cfg.clinic["emergency"], "demo": cfg.security["demo_mode"],
                "privacy": cfg["privacy"]["notice"],   # shown once when the chat opens, before any ID is asked
                "quick": [{"id": k, "label": v[0]} for k, v in quick_answers.items()]
                + [{"id": "book", "label": "احجز موعد"}, {"id": "mine", "label": "مواعيدي"}, {"id": "human", "label": "كلم موظف"}]}

    @app.post("/api/chat")
    def chat_start(request: Request):
        d.limit("start:" + d.client(request), lim["conversations_per_ip_per_hour"], 3600)
        return bot.start(d.client(request))

    @app.post("/api/chat/{cid}/message")
    def chat_message(cid: str, body: Text, request: Request):
        d.limit("msg:" + d.client(request), lim["messages_per_ip_per_minute"], 60)
        d.limit("conv:" + cid, 20, 60)
        return conversation(bot.message, cid, body.text).as_dict()

    @app.post("/api/chat/{cid}/slot/{slot_id}")
    def chat_slot(cid: str, slot_id: int, request: Request):
        """A tapped time card: the exact slot goes to the assistant (Assistant.pick_slot)."""
        d.limit("msg:" + d.client(request), lim["messages_per_ip_per_minute"], 60)
        d.limit("conv:" + cid, 20, 60)
        return conversation(bot.pick_slot, cid, slot_id).as_dict()

    @app.post("/api/chat/{cid}/doctor/{doctor_id}")
    def chat_doctor(cid: str, doctor_id: int, request: Request):
        """A tapped «دكاترة ثانيين» chip: that doctor's nearest free times (channels/doctor_tap.py)."""
        d.limit("msg:" + d.client(request), lim["messages_per_ip_per_minute"], 60)
        d.limit("conv:" + cid, 20, 60)
        return conversation(lambda c, i: doctor_times(bot, c, i), cid, doctor_id)

    @app.post("/api/chat/{cid}/quick/{qid}")
    def chat_quick(cid: str, qid: str, request: Request, lang: str = ""):
        d.limit("msg:" + d.client(request), lim["messages_per_ip_per_minute"], 60)
        conversation(bot._load, cid)
        lang = lang if lang in ("ar", "en") else bot._lang(cid)   # the page's language switch, else the conversation's
        if qid in quick_answers and bot._load(cid).get("status") == "staff":
            return bot.message(cid, quick_answers[qid][0]).as_dict()   # staff hold the chat: kept for them (REVIEW-2 N2-11)
        if qid in quick_answers:
            label, answer = quick_answers[qid]
            text = answer() or ch(lang, "no_fact")   # a clinic that has not filled in this fact yet
            bot._log(cid, "user", label)
            bot._log(cid, "assistant", text, {"path": "quick"})
            store.bump_usage(fast_answers=1)
            return {"reply": text, "ui": {}, "sources": [label]}
        if qid == "human":
            bot._log(cid, "user", "كلم موظف")
            bot._handoff(cid, "العميل طلب التحدث مع موظف")
            msg = ch(lang, "human_quick", phone=cfg.clinic["phone"])
            bot._log(cid, "assistant", msg, {"path": "quick"})
            # no phone known (not verified): the page shows a mobile box (/contact), the number never reaches the model
            return {"reply": msg, "ui": {"handoff": True, "contact": handoff.needs_contact(store, bot._load(cid))}, "sources": []}
        if qid not in quick_to_model:
            raise HTTPException(404, "unknown")
        return conversation(bot.message, cid, quick_to_model[qid]).as_dict()

    @app.post("/api/chat/{cid}/verify")
    def chat_verify(cid: str, body: Code, request: Request):
        d.limit("verify:" + d.client(request), 10, 600)
        return conversation(bot.verify, cid, body.code)

    @app.post("/api/chat/{cid}/actions/{aid}")
    def chat_action(cid: str, aid: str, body: Decision, request: Request):
        d.limit("msg:" + d.client(request), lim["messages_per_ip_per_minute"], 60)
        return conversation(bot.confirm, cid, aid, body.accept).as_dict()

    # ---------------------------------------------------------------- hand-off (WP5): call-back mobile, staff replies
    @app.post("/api/chat/{cid}/contact")
    def chat_contact(cid: str, body: Mobile, request: Request):
        """The mobile typed in the hand-off box: stored on the open request only (deleted on resolve), never in the
        conversation, the log or the model's view."""
        d.limit("contact:" + d.client(request), 5, 600)
        phone = handoff.clean_mobile(body.mobile)
        if not phone:
            raise HTTPException(400, "رقم الجوال غير صحيح")
        if not conversation(lambda c, p: handoff.set_contact(store, c, p), cid, phone):
            raise HTTPException(404, "ما فيه طلب مفتوح")
        return {"ok": True, "end": phone[-2:]}

    @app.get("/api/chat/{cid}/updates")
    def chat_updates(cid: str, after: int = 0):
        """The page asks every few seconds while a hand-off is open: staff replies written after reply `after`, as staff
        wrote them (channels/outbox.staff_outbox; the message log keeps them masked)."""
        d.limit("poll:" + cid, 40, 60)
        conversation(bot._load, cid)
        msgs = outbox.web_updates(store, cid, after)
        with store.db() as c:
            waiting = bool(c.execute("SELECT 1 FROM handoffs WHERE conversation_id=? AND status='open'", (cid,)).fetchone())
        return {"messages": msgs, "waiting": waiting}
