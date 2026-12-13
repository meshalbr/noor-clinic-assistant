"""Instagram and Facebook Messenger direct messages: the same assistant and rules, through Meta's Messenger Platform.

    webhook   /api/meta/webhook (GET verify, POST signed with the Meta app secret, like WhatsApp)
    objects   "page" = Messenger (entry id = the clinic's Facebook Page id)
              "instagram" = Instagram DMs (entry id = the clinic's Instagram account id)
    sending   POST https://graph.facebook.com/<version>/<page or IG id>/messages with the Page access token

Differences from WhatsApp:
    - quick replies instead of lists and buttons: at most 13 per message, titles cut at 20 characters; free slots are
      listed in the text and the buttons carry the short time
    - no phone number: the sender is an app-scoped id, so identity always uses the one-time code, which goes to the
      phone ON THE FILE (channels/codes.py: WhatsApp first); the patient types it here and the server checks it
      (channels/common.py), the model never sees it
    - voice messages (audio attachments) are heard like on WhatsApp; other files get a polite "please write"
Secrets (.env): META_PAGE_TOKEN, META_APP_SECRET (or WHATSAPP_APP_SECRET: same Meta app), META_VERIFY_TOKEN.
"""

from __future__ import annotations

import hashlib
import hmac

import httpx

from ..core import logs
from ..ai.i18n import ch, language_of
from ..clinic_tools.search import first_name
from .common import action_tap, conversation_for, day_month, disclosure, first_time, slot_tap, text_turn
from .doctor_tap import doctor_tap, other_doctors
from .outbox import note_contact
from .voice import Transcriber

log = logs.get("meta_dm")
MAX_TEXT, MAX_QR, QR_TITLE = 2000, 13, 20


def _slot_title(s: dict, lang: str = "ar") -> str:
    """«09:00 05/12 سارة»: time, day/month (common.day_month) and the doctor's first name, so two doctors free at one
    time differ."""
    day, _, hour = s["day"].partition(" الساعة ")
    date = day_month(day.split(" ")[-1])
    return f"{hour} {date} {first_name(s['doctor'])}".strip()[:QR_TITLE] if hour else s["day"][:QR_TITLE]


def _slot_titles(slots: list[dict], lang: str) -> list[str]:
    """Unique button titles: a number is added when two are still equal (same time, two doctors of one first name)."""
    out: list[str] = []
    for s in slots:
        t, n = _slot_title(s, lang), 2
        while t in out:
            t, n = f"{_slot_title(s, lang)[:QR_TITLE - 3]} {n}", n + 1
        out.append(t)
    return out


def render(result: dict, clinic: dict, *, first: bool = False, assistant_name: str = "المساعد", lang: str = "ar") -> list[dict]:
    """Result.as_dict() as Messenger/Instagram message bodies (without the recipient), in sending order."""
    ui, out = result.get("ui") or {}, []
    text = (result.get("reply") or "").strip()
    if ui.get("done") and text and "✅" not in text:   # «تم حجز موعدك ✅» already has one
        text = "✅ " + text
    if first:
        text = disclosure(clinic, assistant_name, lang) + text
    if ui.get("emergency"):
        text += "\n\n" + ch(lang, "emergency", number=clinic["emergency"])
    v = ui.get("verify")
    if v:
        text += "\n\n" + (ch(lang, "code_sent", end=v["phone_end"]) if v.get("phone_end") else ch(lang, "code_maybe"))
        text += " " + ch(lang, "code_type", minutes=v["minutes"])
        if v.get("demo_code"):
            text += "\n" + ch(lang, "demo_code", code=v["demo_code"])
    quick = []
    if ui.get("slots"):
        slots, titles = ui["slots"][:MAX_QR], _slot_titles(ui["slots"][:MAX_QR], lang)
        day = (lambda s: s.get("day_en") or s["day"]) if lang == "en" else (lambda s: s["day"])
        text += "\n\n" + ch(lang, "slots_body") + "\n" + "\n".join(f"• {day(s)}: {s['doctor']} · {s['branch']}" for s in slots)
        quick = [{"content_type": "text", "title": t, "payload": f"slot|{s['slot_id']}"} for t, s in zip(titles, slots)]
        others = other_doctors(ui)[:MAX_QR - len(quick)]   # «دكاترة ثانيين»: a button shows that doctor's times
        if others:
            text += "\n\n" + ch(lang, "more_doctors") + ": " + "، ".join(f"{d['name']} · {d['branch']}" for d in others)
            quick += [{"content_type": "text", "title": d["name"][:QR_TITLE], "payload": f"doc|{d['id']}"} for d in others]
    a = ui.get("action")
    if a:
        text += "\n\n" + ch(lang, "review") + "\n" + a["summary"]
        quick = [{"content_type": "text", "title": ch(lang, "confirm"), "payload": f"act|{a['id']}|1"},
                 {"content_type": "text", "title": ch(lang, "cancel"), "payload": f"act|{a['id']}|0"}]
    if ui.get("handoff"):
        text += "\n\n" + ch(lang, "handoff")
    parts = [text[i:i + MAX_TEXT] for i in range(0, len(text), MAX_TEXT)] or [""]
    for i, part in enumerate(parts):
        msg = {"text": part}
        if quick and i == len(parts) - 1:
            msg["quick_replies"] = quick
        out.append(msg)
    return out


class MetaDM:
    """Receives Messenger/Instagram webhook payloads for one clinic, answers through the assistant."""

    def __init__(self, cfg, bot, store, limiter, send=None):
        self.cfg, self.bot, self.store, self.limiter = cfg, bot, store, limiter
        ch = cfg.raw.get("channels") or {}
        self.ids = {}   # entry id -> channel name
        for name, key in (("messenger", "page_id"), ("instagram", "ig_id")):
            c = ch.get(name) or {}
            the_id = cfg.secret(f"{name.upper()}_{key.upper()}") or str(c.get(key) or "")
            if (c.get("enabled") or cfg.secret(f"{name.upper()}_ENABLED") == "1") and the_id:
                self.ids[the_id] = name
        self.version = (ch.get("whatsapp") or {}).get("graph_version", "v23.0")
        self.token = cfg.secret("META_PAGE_TOKEN")
        self.app_secret = cfg.secret("META_APP_SECRET") or cfg.secret("WHATSAPP_APP_SECRET")
        self.verify_token = cfg.secret("META_VERIFY_TOKEN") or cfg.secret("WHATSAPP_VERIFY_TOKEN")
        self.send = send or self._post
        self.http = httpx.Client(timeout=20)
        self.transcribe = Transcriber(cfg)
        self.fresh_hours = float((ch.get("whatsapp") or {}).get("new_conversation_after_hours", 12))

    @property
    def enabled(self) -> bool:
        return bool(self.ids)

    def _sender_hash(self, channel: str, sender: str) -> str:
        self.bot.phone_hash("0")                                   # makes sure the server secret exists
        key = self.store.setting("phone_secret", "").encode()       # same secret as phone hashes (identity.py)
        return hmac.new(key, f"{channel}:{sender}".encode(), hashlib.sha256).hexdigest()

    def handle(self, payload: dict) -> None:
        if payload.get("object") not in ("page", "instagram"):
            return
        for entry in payload.get("entry") or []:
            account = str(entry.get("id", ""))
            channel = self.ids.get(account)
            if not channel:
                continue   # not this clinic's page / account
            for ev in entry.get("messaging") or []:
                try:
                    self.handle_event(channel, account, ev)
                except Exception:
                    log.exception("%s event failed", channel)

    def handle_event(self, channel: str, account: str, ev: dict) -> None:
        sender = str((ev.get("sender") or {}).get("id", ""))
        msg, postback = ev.get("message") or {}, ev.get("postback") or {}
        if not sender or sender == account or msg.get("is_echo"):
            return   # our own messages echoed back
        mid = msg.get("mid") or postback.get("mid") or f"{sender}:{ev.get('timestamp')}"
        if not first_time(self.store, channel, mid):
            return
        sh = self._sender_hash(channel, sender)
        if not self.limiter.allow(f"{channel}:{sh}", self.cfg.limits["messages_per_ip_per_minute"], 60):
            self.send(channel, account, sender, {"text": ch("ar", "slow_down")})
            return
        conv, first = conversation_for(self.bot, self.store, channel, sh, self.fresh_hours)
        payload = (msg.get("quick_reply") or {}).get("payload") or postback.get("payload") or ""
        result = None
        if payload.startswith("slot|"):
            result = slot_tap(self.bot, conv, payload)   # the exact slot, like a tap on the web
        elif payload.startswith("act|"):
            result = action_tap(self.bot, conv, payload)
        elif payload.startswith("doc|"):
            result = doctor_tap(self.bot, conv, payload)
        elif msg.get("text"):
            result = text_turn(self.bot, conv, msg["text"])
        else:
            audio = next((a for a in msg.get("attachments") or [] if a.get("type") == "audio"), None)
            heard = self._hear(audio) if audio else None
            if not heard:
                self.send(channel, account, sender, {"text": ch(conv.get("lang", "ar"), "only_text")})
                return
            result = text_turn(self.bot, conv, heard)
            result["reply"] = ch(language_of(heard) or conv.get("lang", "ar"), "heard", text=heard) + "\n\n" + (result.get("reply") or "")
        if not note_contact(self.store, conv, result, f"{account}|{sender}"):   # hand-off address kept; staff hold it: silent
            return
        lang = self.bot._lang(conv["id"])
        for m in render(result, self.cfg.clinic, first=first, assistant_name=self.cfg["brand"]["assistant_name"], lang=lang):
            self.send(channel, account, sender, m)

    def _hear(self, attachment: dict) -> str | None:
        url = ((attachment or {}).get("payload") or {}).get("url", "")
        if not url.startswith("https://"):
            return None
        try:
            r = self.http.get(url)
        except httpx.HTTPError:
            return None
        if r.status_code != 200 or len(r.content) > 3 * 1024 * 1024:
            return None
        return self.transcribe(r.content, r.headers.get("content-type", "audio/mp4"))

    def _post(self, channel: str, account: str, recipient: str, message: dict) -> bool:
        if not self.token:
            log.warning("%s: META_PAGE_TOKEN missing", channel)
            return False
        r = self.http.post(f"https://graph.facebook.com/{self.version}/{account}/messages", headers={"Authorization": f"Bearer {self.token}"},
                           json={"recipient": {"id": recipient}, "messaging_type": "RESPONSE", "message": message})
        if r.status_code != 200:   # never log what we sent (patient text)
            log.warning("%s send failed: HTTP %s", channel, r.status_code)
            return False
        return True
