"""Phone routes. The call logic lives in assistant/channels/phone.py; this file only speaks each provider's language.

    POST /api/phone/twilio/voice    Twilio: a call came in            -> TwiML (greeting + listen)
    POST /api/phone/twilio/turn     Twilio: the caller spoke/pressed  -> TwiML (answer + listen / transfer / hang up)
    POST /api/phone/twilio/status   Twilio: the call ended            -> missed-call text-back if nothing was booked
    POST /api/phone/missed          the clinic's own phone system: "we missed a call from X" -> WhatsApp text-back
                                    (header X-Phone-Token = PHONE_MISSED_TOKEN in .env)
    GET  /phone                     browser phone (demo): talk to the assistant like a caller, no phone line needed
    POST /api/phone/sim/start, /api/phone/sim/{call}/turn   the browser phone's API (demo mode only)

Security: every Twilio request must carry X-Twilio-Signature (HMAC-SHA1 of the public URL + the sorted form fields
with TWILIO_AUTH_TOKEN). No token configured -> nothing is accepted. PHONE_PUBLIC_URL (the https address Twilio
calls, e.g. the tunnel) is used to rebuild the signed URL exactly.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape, quoteattr

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ..channels.phone import CallEngine, Step, for_voice, whatsapp_textback
from ..channels.sms import test_numbers
from ..channels.voice import Transcriber
from ..core import logs
from ..core.config import ROOT

log = logs.get("phone")
MAX_AUDIO = 3 * 1024 * 1024


# ------------------------------------------------------------------------------------------------ Twilio (pure)
def twilio_signature_ok(url: str, params: dict, header: str | None, token: str) -> bool:
    if not token or not header:
        return False
    data = url + "".join(k + params[k] for k in sorted(params))
    expected = base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(expected, header)


def twiml(step: Step, action: str, pc: dict) -> str:
    """A Step as TwiML. Speech is recognised by Twilio (ar-SA / en-US); keys always work too."""
    en = step.lang == "en"
    voice = pc.get("voice_en" if en else "voice", "Polly.Joanna-Neural" if en else "Polly.Hala-Neural")
    hear = "en-US" if en else pc.get("speech_language", "ar-SA")
    says = "".join(f"<Say voice={quoteattr(voice)}>{escape(for_voice(s))}</Say>" for s in step.say if s)
    if step.transfer:
        return (f'<?xml version="1.0" encoding="UTF-8"?><Response>{says}<Dial timeout="25" action="/api/phone/twilio/dial" '
                f'method="POST">{escape(step.transfer)}</Dial></Response>')   # no answer -> a call-back (CallEngine.dial_result)
    if step.hangup or step.listen == "none":
        return f'<?xml version="1.0" encoding="UTF-8"?><Response>{says}<Hangup/></Response>'
    if step.listen == "code":
        gather = f'<Gather input="dtmf" numDigits="{step.keys or 6}" timeout="12" finishOnKey="#" action={quoteattr(action)} method="POST" actionOnEmptyResult="true">'
    else:
        keys = f' numDigits="{step.keys}"' if step.keys else ""
        gather = (f'<Gather input="speech dtmf"{keys} language="{hear}" speechTimeout="auto" timeout="6" action={quoteattr(action)} '
                  f'method="POST" actionOnEmptyResult="true">')
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{gather}{says}</Gather></Response>'


class SimTurn(BaseModel):
    text: str | None = Field(default=None, max_length=500)
    digits: str | None = Field(default=None, max_length=12)   # an ID is 10 digits
    audio: str | None = Field(default=None, max_length=MAX_AUDIO * 4 // 3 + 16)   # base64
    mime: str = Field(default="audio/webm", max_length=60)


def register(app: FastAPI, d, full: bool = True) -> None:
    cfg = d.cfg
    pc = (cfg.raw.get("channels") or {}).get("phone") or {}
    engine = CallEngine(cfg, d.bot, d.store, whatsapp_textback(cfg, app.state.whatsapp, test_numbers(cfg)))
    app.state.phone = engine
    engine.enabled = bool(pc.get("enabled")) or cfg.own_secret("PHONE_ENABLED") == "1"

    async def twilio_form(request: Request) -> dict:
        if not engine.enabled:
            raise HTTPException(404, "not found")
        params = dict(parse_qsl((await request.body()).decode("utf-8", "replace"), keep_blank_values=True))
        # The address Twilio signed: PHONE_PUBLIC_URL when set, else the address the request came to (the one server
        # process behind a tunnel whose address changes each time, README "Going live"). Every candidate still needs
        # the HMAC with the auth token, so trying the request's own address weakens nothing.
        base = (cfg.secret("PHONE_PUBLIC_URL") or "").rstrip("/")
        tail = request.url.path + (("?" + request.url.query) if request.url.query else "")
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        urls = ([base + tail] if base else []) + [str(request.url.replace(scheme=proto)), str(request.url.replace(scheme="https"))]
        header, token = request.headers.get("x-twilio-signature"), cfg.secret("TWILIO_AUTH_TOKEN")
        if not any(twilio_signature_ok(u, params, header, token) for u in dict.fromkeys(urls)):
            raise HTTPException(401, "bad signature")   # not from Twilio: ignore completely
        return params

    def xml(body: str) -> Response:
        return Response(body, media_type="application/xml")

    @app.post("/api/phone/twilio/voice")
    async def twilio_voice(request: Request):
        p = await twilio_form(request)
        # a call Noor places (a test call, a call-back) is "outbound-api": the person is the one called, not our number
        person = p.get("To") if p.get("Direction", "").startswith("outbound") else p.get("From")
        return xml(twiml(engine.start(p.get("CallSid", ""), person), "/api/phone/twilio/turn", pc))

    @app.post("/api/phone/twilio/turn")
    async def twilio_turn(request: Request):
        p = await twilio_form(request)
        step = engine.turn(p.get("CallSid", ""), speech=p.get("SpeechResult"), digits=p.get("Digits"))
        return xml(twiml(step, "/api/phone/twilio/turn", pc))

    @app.post("/api/phone/twilio/dial")
    async def twilio_dial(request: Request):
        """Twilio: the transfer to reception ended. Not answered -> the caller's number is kept for a call-back."""
        p = await twilio_form(request)
        return xml(twiml(engine.dial_result(p.get("CallSid", ""), p.get("DialCallStatus", "")), "/api/phone/twilio/turn", pc))

    @app.post("/api/phone/twilio/status")
    async def twilio_status(request: Request, background: BackgroundTasks):
        p = await twilio_form(request)
        if p.get("CallStatus") in ("completed", "busy", "no-answer", "failed", "canceled"):
            background.add_task(engine.ended, p.get("CallSid", ""))
        return {"ok": True}

    @app.post("/api/phone/missed")
    async def missed(request: Request, background: BackgroundTasks):
        expected = cfg.secret("PHONE_MISSED_TOKEN")
        if not expected or not hmac.compare_digest(request.headers.get("x-phone-token", ""), expected):
            raise HTTPException(401, "bad token")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "bad json") from None
        caller = str(body.get("from") or "")
        if not any(ch.isdigit() for ch in caller):
            raise HTTPException(400, "from missing")
        background.add_task(engine.missed, caller, "en" if body.get("lang") == "en" else "ar")
        return {"ok": True}

    if not full:   # the webhook-only server (CLINIC_ROUTES=channels): no simulator, no pages
        return

    # ---------------------------------------------------------------------------- browser phone (demo only)
    sim_on = cfg.security["demo_mode"] or bool(pc.get("simulator"))
    hear = Transcriber(cfg)
    app.state.phone_hear = hear

    @app.get("/phone")
    def phone_page():
        if not sim_on:
            raise HTTPException(404, "not found")
        # the only page allowed to use the microphone (the global policy blocks it everywhere else)
        return FileResponse(ROOT / "web" / "phone.html", headers={"Permissions-Policy": "camera=(), microphone=(self), geolocation=(), payment=()"})

    @app.post("/api/phone/sim/start")
    def sim_start(request: Request):
        if not sim_on:
            raise HTTPException(404, "not found")
        d.limit("simcall:" + d.client(request), cfg.limits["conversations_per_ip_per_hour"], 3600)
        call = "sim-" + secrets.token_urlsafe(16)
        return {"call": call, "step": engine.start(call, None).as_dict()}

    @app.post("/api/phone/sim/{call}/turn")
    def sim_turn(call: str, body: SimTurn, request: Request):
        if not sim_on or not call.startswith("sim-") or call not in engine.calls:
            raise HTTPException(404, "not found")
        d.limit("sim:" + d.client(request), cfg.limits["messages_per_ip_per_minute"], 60)
        heard = body.text
        if body.audio and not heard:
            try:
                audio = base64.b64decode(body.audio, validate=True)
            except ValueError:
                raise HTTPException(400, "bad audio") from None
            if len(audio) > MAX_AUDIO:
                raise HTTPException(413, "too large")
            heard = hear(audio, body.mime) or ""
        step = engine.turn(call, speech=heard, digits=body.digits)
        if step.hangup or step.transfer:
            engine.ended(call)
        return {"heard": heard or "", "step": step.as_dict()}
