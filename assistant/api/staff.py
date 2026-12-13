"""Staff routes: dashboard overview, the bot switch, conversations, the day's appointments, documents, audit log, the
staff assistant, alerts and reports. Login, two-step, the session and users: api/staff_auth.py.

Every route checks: a valid session cookie (HttpOnly, SameSite=Strict), the CSRF token on any change, and the
role's permission (PERMS). Every change is written to the audit log.
"""

import time

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from ..core.store import now_riyadh
from ..knowledge.library import ROLE_LABELS, UploadError
from . import staff_auth
from .staff_auth import PERMS, SETUP_PATHS, UPLOAD_LABELS  # noqa: F401 (re-exported: the old import path)

MAX_UPLOAD = 6 * 1024 * 1024


class Setting(BaseModel):
    bot_enabled: bool


class Access(BaseModel):
    access: str


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def register(app: FastAPI, d) -> None:
    staff_auth.register(app, d)            # login, two-step, session, users: api/staff_auth.py
    staff, need = app.state.staff_auth
    store, library, bot = d.store, d.library, d.bot

    def audit(actor: str, event: str, detail: dict | None = None, cid: str | None = None):
        with store.db() as c:
            store.audit(c, actor, event, cid, detail)

    # ------------------------------------------------------------------------------------------ dashboard
    @app.get("/api/staff/overview")
    def overview(user=Depends(staff)):
        need(user, "overview")
        day_ago = time.time() - 86400
        with store.db() as c:
            q = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
            data = {
                "conversations_24h": q("SELECT COUNT(*) FROM conversations WHERE kind='customer' AND created_at>?", day_ago),
                "booked_by_assistant_24h": q("SELECT COUNT(*) FROM appointments WHERE source='assistant' AND created_at>?", day_ago),
                "open_handoffs": q("SELECT COUNT(*) FROM handoffs WHERE status='open'"),
                # the day's visits: still to come, and those already arrived or seen at the desk (api/reception.py)
                "appointments_today": q("SELECT COUNT(*) FROM appointments a JOIN slots s ON s.id=a.slot_id WHERE a.status "
                                        "IN ('booked','arrived','done') AND substr(s.start,1,10)=?", now_riyadh().date().isoformat()),
            }
        return {**data, "usage": store.usage_today(), "bot_enabled": store.setting("bot_enabled", "1") == "1"}

    @app.post("/api/staff/settings")
    def settings(body: Setting, user=Depends(staff)):
        need(user, "settings")
        store.set_setting("bot_enabled", "1" if body.bot_enabled else "0")
        audit(user["username"], "bot_enabled" if body.bot_enabled else "bot_paused")
        return {"bot_enabled": body.bot_enabled}

    @app.get("/api/staff/conversations")
    def conversations(user=Depends(staff)):
        need(user, "conversations")
        with store.db() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT c.id, c.created_at, c.seen_at, c.user_messages, c.verified_patient_id IS NOT NULL AS verified, "
                "c.tokens_in, c.tokens_out, c.cached_in, (SELECT text FROM messages m WHERE m.conversation_id=c.id AND m.role='user' "
                "ORDER BY m.id LIMIT 1) AS first FROM conversations c WHERE c.kind='customer' AND c.user_messages > 0 "
                # a visitor who opened the page and wrote nothing is not a conversation (seen: rows of empty visits)
                "ORDER BY c.seen_at DESC LIMIT 100")]
        for r in rows:
            r["ref"] = r.pop("id")[:8]   # the full id is a secret key: staff see a short reference only
        return rows

    @app.get("/api/staff/conversations/{ref}")
    def conversation(ref: str, user=Depends(staff)):
        need(user, "conversations")
        if len(ref) != 8:
            raise HTTPException(404, "غير موجود")
        with store.db() as c:
            conv = c.execute("SELECT id FROM conversations WHERE kind='customer' AND substr(id,1,8)=?", (ref,)).fetchone()
            if not conv:
                raise HTTPException(404, "غير موجود")
            msgs = [dict(r) for r in c.execute("SELECT at, role, text, meta FROM messages WHERE conversation_id=? ORDER BY id",
                                               (conv["id"],))]
            store.audit(c, user["username"], "viewed_conversation", conv["id"], {})
        return msgs

    # hand-offs (list, resolve, thread, staff reply): api/inbox.py

    @app.get("/api/staff/appointments")
    def appointments(day: str | None = None, user=Depends(staff)):
        need(user, "appointments")
        day = (day or now_riyadh().date().isoformat())[:10]
        with store.db() as c:
            return [dict(r) for r in c.execute(
                "SELECT a.id, s.start, d.name AS doctor, d.specialty, p.name AS patient, a.status, a.source, a.reason, a.reminder_sent, a.confirmed_at "
                "FROM appointments a JOIN slots s ON s.id=a.slot_id JOIN doctors d ON d.id=s.doctor_id "
                "JOIN patients p ON p.id=a.patient_id WHERE substr(s.start,1,10)=? ORDER BY s.start", (day,))]

    _documents(app, library, staff, need)

    # ------------------------------------------------------------------------------------------ audit
    @app.get("/api/staff/audit")
    def audit_log(user=Depends(staff)):
        need(user, "audit")
        with store.db() as c:
            return [dict(r) | {"ref": (r["conversation_id"] or "")[:8]} for r in c.execute(
                "SELECT at, actor, event, conversation_id, detail FROM audit ORDER BY id DESC LIMIT 200")]

    # ------------------------------------------------------------------------------------------ staff assistant
    @app.post("/api/staff/assistant")
    def staff_chat_start(user=Depends(staff)):
        need(user, "assistant")
        return bot.start("", "staff", user["username"])

    @app.post("/api/staff/assistant/{cid}")
    def staff_chat(cid: str, body: Text, user=Depends(staff)):
        need(user, "assistant")
        d.limit("staff:" + user["username"], 20, 60)
        try:
            return bot.staff_message(cid, user["username"], user["role"], body.text).as_dict()
        except KeyError:
            raise HTTPException(404, "ابدأ محادثة جديدة") from None

    @app.get("/api/staff/alerts")
    def alerts(user=Depends(staff)):
        need(user, "overview")
        from ..ops import open_alerts
        return open_alerts(store)

    @app.post("/api/staff/alerts/seen")
    def alerts_seen(user=Depends(staff)):
        need(user, "overview")
        from ..ops import mark_seen
        mark_seen(store, user["username"])
        return {"ok": True}

    @app.get("/api/staff/reports")
    def reports(days: int = 30, user=Depends(staff)):
        need(user, "reports")
        from ..reports import compute
        return compute(store, d.cfg, max(1, min(days, 365)))


def _documents(app: FastAPI, library, staff, need) -> None:
    """Company files: list (a role never sees titles above its level), upload with an access label, relabel, delete."""
    def doc_or_403(doc_id: int, user: dict) -> dict:
        cur = next((x for x in library.list() if x["id"] == doc_id), None)
        if not cur or cur["access"] not in UPLOAD_LABELS.get(user["role"], set()):
            raise HTTPException(403, "ما عندك صلاحية لهذا")
        return cur

    @app.get("/api/staff/documents")
    def documents(user=Depends(staff)):
        need(user, "documents")
        mine = ROLE_LABELS.get(user["role"], set())
        return [x for x in library.list() if x["access"] in mine]   # a role never even sees titles above its level

    @app.post("/api/staff/documents")
    async def upload(file: UploadFile = File(...), title: str = Form(""), access: str = Form("staff"), user=Depends(staff)):
        need(user, "upload")
        if access not in UPLOAD_LABELS.get(user["role"], set()):
            raise HTTPException(403, "ما تقدر تعطي هذا المستوى")
        data = await file.read(MAX_UPLOAD)
        try:
            return library.add(file.filename or "file.txt", data, title, access, user["username"])
        except UploadError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/staff/documents/{doc_id}/access")
    def doc_access(doc_id: int, body: Access, user=Depends(staff)):
        need(user, "upload")
        doc_or_403(doc_id, user)
        if body.access not in UPLOAD_LABELS.get(user["role"], set()):
            raise HTTPException(403, "ما تقدر تعطي هذا المستوى")
        try:
            library.set_access(doc_id, body.access, user["username"])
        except UploadError as e:
            raise HTTPException(400, str(e)) from None
        return {"ok": True}

    @app.post("/api/staff/documents/{doc_id}/delete")
    def doc_delete(doc_id: int, user=Depends(staff)):
        need(user, "upload")
        doc_or_403(doc_id, user)
        library.delete(doc_id, user["username"])
        return {"ok": True}
