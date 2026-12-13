"""Webhook routes for messaging channels (today: WhatsApp). The channel logic lives in assistant/channels/.

    GET  /api/whatsapp/webhook   Meta's one-time check when the clinic connects its number (hub.verify_token)
    POST /api/whatsapp/webhook   incoming messages: signature checked first, then answered in the background so Meta
                                 gets its 200 at once (it retries slow webhooks, which would duplicate work)
    GET/POST /api/meta/webhook   Instagram and Messenger DMs, the same way (channels/meta_dm.py)
"""

import hmac
import json

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from ..channels.meta_dm import MetaDM
from ..channels.whatsapp import WhatsApp, verify_signature


def register(app: FastAPI, d) -> None:
    wa = WhatsApp(d.cfg, d.bot, d.store, d.limiter)
    app.state.whatsapp = wa
    meta = MetaDM(d.cfg, d.bot, d.store, d.limiter)
    app.state.meta = meta

    @app.get("/api/meta/webhook")
    def meta_handshake(request: Request):
        q = request.query_params
        if meta.enabled and meta.verify_token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", ""), meta.verify_token):
            return PlainTextResponse(q.get("hub.challenge", ""))
        raise HTTPException(403, "forbidden")

    @app.post("/api/meta/webhook")
    async def meta_incoming(request: Request, background: BackgroundTasks):
        """Instagram and Messenger DMs (channels/meta_dm.py): signature first, then answered in the background."""
        if not meta.enabled:
            raise HTTPException(404, "not found")
        body = await request.body()
        if not verify_signature(body, request.headers.get("x-hub-signature-256"), meta.app_secret):
            raise HTTPException(401, "bad signature")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(400, "bad json") from None
        background.add_task(meta.handle, payload)
        return {"ok": True}

    @app.get("/api/whatsapp/webhook")
    def whatsapp_handshake(request: Request):
        q = request.query_params
        token = q.get("hub.verify_token", "")
        if wa.enabled and wa.verify_token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(token, wa.verify_token):
            return PlainTextResponse(q.get("hub.challenge", ""))
        raise HTTPException(403, "forbidden")

    @app.post("/api/whatsapp/webhook")
    async def whatsapp_incoming(request: Request, background: BackgroundTasks):
        if not wa.enabled:
            raise HTTPException(404, "not found")
        body = await request.body()
        if not verify_signature(body, request.headers.get("x-hub-signature-256"), wa.app_secret):
            raise HTTPException(401, "bad signature")   # not from Meta: ignore completely
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(400, "bad json") from None
        background.add_task(wa.handle, payload)
        return {"ok": True}
