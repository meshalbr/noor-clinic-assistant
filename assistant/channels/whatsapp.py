"""WhatsApp channel: the same assistant (ai/agent.py), every rule unchanged, reached through the WhatsApp Business
Platform (Meta Cloud API). Patients write to the clinic's WhatsApp number; nothing to install.

How each part of the web chat looks on WhatsApp:
    reply text            text message (first reply of a conversation starts with the AI disclosure line)
    free slots            a list message ("المواعيد المتاحة", up to 10 rows: time + day, doctor · branch), and in the
                          rows left a «دكاترة ثانيين» row per doctor whose times are not shown (channels/doctor_tap.py)
    Confirm / Cancel      two reply buttons; only the patient's tap changes anything (actions.confirm checks the
                          action belongs to this conversation)
    one-time code         the code box does not exist here: a message that is only the 4-8 digits, while a code is
                          pending, goes straight to identity.verify and never reaches the model
    identity              WhatsApp proves the sender's number. Sender = phone on the file -> verified without a code
                          (ai/identity.py). Another number -> the code goes to the phone on the file.
    voice notes, photos   politely asked to write instead (nothing is downloaded or stored)

Security:
    - every webhook POST must carry Meta's X-Hub-Signature-256 (HMAC of the body with the app secret): without it
      anyone could post "a message from patient X's number". No secret configured -> nothing is accepted.
    - Meta may deliver the same message twice: message ids are remembered (hashed) for 3 days and handled once.
    - the sender's number is kept only as an HMAC hash (conversation link and proof of phone), never in clear.
    - per-sender rate limit, same daily model budget and kill switch as the web chat (they live in the agent).
Policy: Meta allows business-specific assistants (booking, support); general-purpose AI chatbots are not allowed on the
WhatsApp Business Platform since 2026. The assistant already refuses off-topic chat (ai/prompts.py), which keeps it in.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Callable

import httpx

from ..core import logs
from .common import action_tap, conversation_for, day_month, first_time, only_code, slot_tap, text_turn  # noqa: F401 (only_code re-exported)
from ..ai.i18n import ch, language_of
from .doctor_tap import doctor_tap, other_doctors
from .sms import international
from .outbox import note_contact
from .voice import Transcriber

log = logs.get("whatsapp")

MAX_TEXT = 4096            # WhatsApp text body limit
MAX_ROWS = 10              # list message: 10 rows in total
ROW_TITLE, ROW_DESC, BUTTON_TITLE = 24, 72, 20


def verify_signature(body: bytes, header: str | None, app_secret: str) -> bool:
    """Meta signs every webhook POST: X-Hub-Signature-256: sha256=<HMAC-SHA256 of the raw body with the app secret>."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


# ----------------------------------------------------------------------------------------------- rendering (pure)
def _text(to: str, body: str) -> dict:
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "text",
            "text": {"preview_url": False, "body": body[:MAX_TEXT]}}


def _slot_row(s: dict, lang: str = "ar") -> dict:
    day, _, hour = (s.get("day_en") or s["day"]).partition(" at ") if lang == "en" else s["day"].partition(" الساعة ")
    weekday, _, date = day.partition(" ")
    weekday = weekday[:3] if lang == "en" else weekday
    title = f"{hour} {weekday} {day_month(date)}".strip() if hour else s["day"]   # 05/12: day first, as Saudis read it
    who = " · ".join(x for x in (s["doctor"], s.get("title"), s["branch"]) if x)
    return {"id": f"slot|{s['slot_id']}", "title": title[:ROW_TITLE], "description": who[:ROW_DESC]}   # the tap carries the slot


def _slot_sections(slots: list[dict], lang: str, others: list[dict] = ()) -> list[dict]:
    """One section per doctor when several doctors are offered (a same-named doctor is told apart by the branch), then
    «دكاترة ثانيين»: a row per doctor with free times not shown (`others`), in the rows left of the 10."""
    groups: dict = {}
    for s in slots[:MAX_ROWS]:
        groups.setdefault((s["doctor"], s["branch"]), []).append(_slot_row(s, lang))
    names = [doc for doc, _ in groups]
    sections = ([{"title": ch(lang, "slots_section"), "rows": next(iter(groups.values()))}] if len(groups) == 1 else
                [{"title": (doc if names.count(doc) == 1 else f"{doc} {branch}")[:ROW_TITLE], "rows": rows}
                 for (doc, branch), rows in groups.items()])
    rows = [{"id": f"doc|{d['id']}", "title": d["name"][:ROW_TITLE], "description": d["branch"][:ROW_DESC]}
            for d in others[:MAX_ROWS - len(slots[:MAX_ROWS])]]   # the tap shows that doctor's times (doctor_tap.py)
    return sections + ([{"title": ch(lang, "more_doctors")[:ROW_TITLE], "rows": rows}] if rows else [])


def render(to: str, result: dict, clinic: dict, *, first: bool = False, assistant_name: str = "المساعد", lang: str = "ar") -> list[dict]:
    """The assistant's answer (Result.as_dict()) as WhatsApp Cloud API message bodies, in sending order. Every fixed
    word comes from ai/i18n.py (Arabic, or English for patients who write in English)."""
    ui, out = result.get("ui") or {}, []
    text = (result.get("reply") or "").strip()
    if ui.get("done") and text and "✅" not in text:   # «تم حجز موعدك ✅» already has one
        text = "✅ " + text
    if first:   # the patient must know they are talking to an AI, as on the web page
        text = ch(lang, "disclosure", assistant=assistant_name, clinic=clinic["name"], emergency=clinic["emergency"]) + "\n\n" + text
    if text:
        out.append(_text(to, text))
    if ui.get("emergency"):
        out.append(_text(to, ch(lang, "emergency", number=clinic["emergency"])))
    v = ui.get("verify")
    if v:
        msg = ch(lang, "code_sent", end=v["phone_end"]) if v.get("phone_end") else ch(lang, "code_maybe")
        msg += "\n" + ch(lang, "code_type", minutes=v["minutes"])
        if v.get("demo_code"):
            msg += "\n\n" + ch(lang, "demo_code", code=v["demo_code"])
        out.append(_text(to, msg))
    if ui.get("slots"):
        out.append({"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "interactive",
                    "interactive": {"type": "list", "body": {"text": ch(lang, "slots_body")},
                                    "action": {"button": ch(lang, "slots_button")[:BUTTON_TITLE],
                                               "sections": _slot_sections(ui["slots"], lang, other_doctors(ui))}}})
    a = ui.get("action")
    if a:
        out.append({"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "interactive",
                    "interactive": {"type": "button", "body": {"text": (ch(lang, "review") + "\n\n" + a["summary"])[:1024]},
                                    "action": {"buttons": [{"type": "reply", "reply": {"id": f"act|{a['id']}|1", "title": ch(lang, "confirm")}},
                                                           {"type": "reply", "reply": {"id": f"act|{a['id']}|0", "title": ch(lang, "cancel")}}]}}})
    if ui.get("handoff"):
        out.append(_text(to, ch(lang, "handoff")))
    return out


def code_template(to: str, code: str, name: str, language: str) -> dict:
    """An approved AUTHENTICATION template: the code in the body and on the copy-code button (Meta's required shape)."""
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "template",
            "template": {"name": name, "language": {"code": language},
                         "components": [{"type": "body", "parameters": [{"type": "text", "text": code}]},
                                        {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": code}]}]}}


# ----------------------------------------------------------------------------------------------- the channel
class WhatsApp:
    """Receives webhook payloads, runs them through the assistant, sends the answers back."""

    def __init__(self, cfg, bot, store, limiter, send: Callable[[dict], None] | None = None):
        self.cfg, self.bot, self.store, self.limiter = cfg, bot, store, limiter
        self.wa = (cfg.raw.get("channels") or {}).get("whatsapp") or {}
        # .env may switch it on and name the number (scripts/whatsapp_connect.py writes them there; no YAML editing)
        self.enabled = bool(self.wa.get("enabled")) or cfg.own_secret("WHATSAPP_ENABLED") == "1"
        self.phone_number_id = cfg.own_secret("WHATSAPP_PHONE_NUMBER_ID") or str(self.wa.get("phone_number_id") or "")
        self.app_secret = cfg.secret("WHATSAPP_APP_SECRET")
        self.verify_token = cfg.secret("WHATSAPP_VERIFY_TOKEN")
        self.token = cfg.secret("WHATSAPP_TOKEN")
        self.send = send or self._post
        self.http = httpx.Client(timeout=15) if send is None else None
        # an APPROVED authentication template (copy-code button): codes for any channel go by WhatsApp (channels/codes.py)
        self.code_template = cfg.secret("WHATSAPP_CODE_TEMPLATE") or self.wa.get("code_template") or ""
        self.reminders = None   # set by api/app.py (reminders.py handles the reminder and waiting-list buttons)
        # voice notes (channels/voice.py): on unless the clinic turns them off; audio is never stored
        self.voice_notes = bool(self.wa.get("voice_notes", True))
        self.voice_max_bytes = int(float(self.wa.get("voice_max_mb", 3)) * 1024 * 1024)
        self.download = self._download
        self.transcribe = Transcriber(cfg)

    @property
    def can_send_codes(self) -> bool:
        return bool(self.enabled and self.code_template and (self.token or self.send != self._post))

    # -- conversations: one per sender, a fresh one after a quiet period -------------------------------------
    def _conversation(self, sender: str) -> tuple[dict, bool]:
        h = self.bot.phone_hash(sender)   # the sender's number, hashed: the link key and the proof of phone
        return conversation_for(self.bot, self.store, "whatsapp", h, float(self.wa.get("new_conversation_after_hours", 12)), phone_hash=h)

    def _lang_of(self, sender: str) -> str:
        with self.store.db() as c:
            r = c.execute("SELECT c.lang FROM channel_links l JOIN conversations c ON c.id=l.conversation_id "
                          "WHERE l.channel='whatsapp' AND l.sender_hash=?", (self.bot.phone_hash(sender),)).fetchone()
        return r["lang"] if r else "ar"

    def _first_time(self, msg_id: str) -> bool:
        return first_time(self.store, "wa", msg_id)

    # -- one webhook payload -----------------------------------------------------------------------------------
    def handle(self, payload: dict) -> None:
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                if str((value.get("metadata") or {}).get("phone_number_id", "")) != self.phone_number_id:
                    continue   # not our number
                for msg in value.get("messages") or []:
                    try:
                        self.handle_message(msg)
                    except Exception:
                        log.exception("whatsapp message failed")
                        sender = msg.get("from")
                        if sender:
                            self.send(_text(sender, f"صار خطأ عندنا، حاول مرة ثانية أو اتصل على {self.cfg.clinic['phone']}."))

    def handle_message(self, msg: dict) -> None:
        sender, mid, kind = msg.get("from"), msg.get("id"), msg.get("type")
        if not sender or not mid or not self._first_time(mid):
            return
        if not self.limiter.allow("wa:" + self.bot.phone_hash(sender), self.cfg.limits["messages_per_ip_per_minute"], 60):
            self.send(_text(sender, ch(self._lang_of(sender), "slow_down")))
            return
        conv, first = self._conversation(sender)
        cid = conv["id"]
        result: dict | None = None

        if kind == "text":
            result = self._text_turn(conv, (msg.get("text") or {}).get("body", ""))
            if result is None:
                return
        elif kind == "interactive":
            inter = msg.get("interactive") or {}
            rid = (inter.get("button_reply") or inter.get("list_reply") or {}).get("id", "")
            if rid.startswith("slot|"):
                result = slot_tap(self.bot, conv, rid)   # same as a tap on the web: the exact slot
            elif rid.startswith("act|"):
                result = action_tap(self.bot, conv, rid)
            elif rid.startswith("doc|"):
                result = doctor_tap(self.bot, conv, rid)   # «دكاترة ثانيين»: that doctor's times
        elif kind == "button":   # a quick-reply button of a template message (reminder / waiting-list offer)
            btn = msg.get("button") or {}
            payload = str(btn.get("payload") or "")
            if self.reminders and payload.startswith(("rem|", "wl|")):
                result = self.reminders.button(conv, payload)
            else:
                result = self.bot.message(cid, btn.get("text", "")).as_dict()
        elif kind == "audio" and self.voice_notes:
            heard = self._hear((msg.get("audio") or {}).get("id"))
            if not heard:
                self.send(_text(sender, ch(conv.get("lang", "ar"), "not_heard")))
                return
            prefix = ch(language_of(heard) or conv.get("lang", "ar"), "heard", text=heard) + "\n\n"
            result = self._text_turn(conv, heard)
            if result is None:
                return
            result["reply"] = prefix + (result.get("reply") or "")
        else:
            self.send(_text(sender, ch(conv.get("lang", "ar"), "only_text")))
            return

        if result is None:
            return
        if not note_contact(self.store, conv, result, sender):   # hand-off: number kept for reception; staff hold it: silent
            return
        lang = self.bot._lang(cid)   # the language this message switched the conversation to
        for m in render(sender, result, self.cfg.clinic, first=first, assistant_name=self.cfg["brand"]["assistant_name"], lang=lang):
            self.send(m)

    def _text_turn(self, conv: dict, text: str) -> dict | None:
        return text_turn(self.bot, conv, text)

    def _hear(self, media_id: str | None) -> str | None:
        """Downloads a voice note from WhatsApp (in memory only) and turns it into text."""
        if not media_id:
            return None
        audio, mime = self.download(media_id)
        return self.transcribe(audio, mime) if audio else None

    def _download(self, media_id: str) -> tuple[bytes | None, str]:
        if not self.token:
            return None, ""
        h = {"Authorization": f"Bearer {self.token}"}
        try:
            meta = self.http.get(f"https://graph.facebook.com/{self.wa.get('graph_version', 'v23.0')}/{media_id}", headers=h).json()
            if int(meta.get("file_size") or 0) > self.voice_max_bytes:
                log.info("voice note too large: %s bytes", meta.get("file_size"))
                return None, ""
            r = self.http.get(meta["url"], headers=h)
        except (httpx.HTTPError, KeyError, ValueError) as e:
            log.warning("voice note download failed: %s", type(e).__name__)
            return None, ""
        if r.status_code != 200 or len(r.content) > self.voice_max_bytes:
            return None, ""
        return r.content, meta.get("mime_type", "audio/ogg")

    # -- sending ------------------------------------------------------------------------------------------------
    def send_code(self, phone: str, code: str) -> bool:
        return self.send(code_template(international(phone), code, self.code_template, self.wa.get("template_language", "ar"))) is not False

    def _post(self, payload: dict) -> bool:
        if not (self.token and self.phone_number_id):
            raise RuntimeError("WhatsApp is not connected: WHATSAPP_TOKEN or phone_number_id missing")
        url = f"https://graph.facebook.com/{self.wa.get('graph_version', 'v23.0')}/{self.phone_number_id}/messages"
        r = self.http.post(url, json=payload, headers={"Authorization": f"Bearer {self.token}"})
        if r.status_code != 200:   # never log the body we sent (patient text); Meta's error code is enough to trace
            log.warning("whatsapp send failed: HTTP %s %s", r.status_code, (r.json().get("error") or {}).get("code") if r.content else "")
            return False
        return True
