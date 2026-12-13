"""What every messaging channel (WhatsApp, Messenger, Instagram) does the same way, in one place:
one conversation per sender (a fresh one after a quiet period), duplicate deliveries handled once, and the rule that
a message which is only the one-time code goes to the server's check and never to the model."""

from __future__ import annotations

import hashlib
import re
import time

from ..ai.i18n import ch, pick_slot, verified_msg
from ..core.text import fold_digits

# a spoken or typed code: «484820», «4 8 4 8 2 0», «الرمز 484820», «أربعة ثمانية ...»
DIGIT_WORDS = {"صفر": "0", "واحد": "1", "اثنين": "2", "اثنان": "2", "ثنين": "2", "ثلاثة": "3", "ثلاث": "3", "اربعة": "4", "أربعة": "4",
               "اربع": "4", "أربع": "4", "خمسة": "5", "خمس": "5", "ستة": "6", "ست": "6", "سبعة": "7", "سبع": "7", "ثمانية": "8",
               "ثمان": "8", "ثماني": "8", "تسعة": "9", "تسع": "9"}
CODE_WORDS = {"الرمز", "رمز", "رمزي", "الكود", "كود", "هو", "code", "الرمز:", "رمز:", "code:"}


def only_code(text: str) -> str | None:
    """The digits if the message is nothing but a 4-8 digit code (typed with spaces or dashes, Arabic digits, a short
    «الرمز ...», or a voice note written as digits or number words). Seen in testing: a spoken code with spaces
    went to the model; now it goes to the server's check like the code box on the web page."""
    words = [w for w in re.split(r"[\s\-.,،]+", fold_digits(text or "").strip()) if w]
    out = ""
    for w in words:
        if w in CODE_WORDS:
            continue
        w = w.removeprefix("و") if w.removeprefix("و") in DIGIT_WORDS else w
        if w.isdigit():
            out += w
        elif w in DIGIT_WORDS:
            out += DIGIT_WORDS[w]
        else:
            return None
    return out if 4 <= len(out) <= 8 else None


def day_month(iso_date: str) -> str:
    """«2026-12-05» as «05/12»: day first, the way a Saudi reader reads it (12/05 reads as 12 May). REVIEW-2 N2-6."""
    return f"{iso_date[8:10]}/{iso_date[5:7]}" if len(iso_date) >= 10 else iso_date


def first_time(store, channel: str, msg_id: str) -> bool:
    """False if this message was already delivered (webhooks retry); message ids are kept hashed for 3 days."""
    key = hashlib.sha256(f"{channel}:{msg_id}".encode()).hexdigest()
    with store.db() as c:
        return c.execute("INSERT OR IGNORE INTO channel_seen(msg_hash, at) VALUES (?,?)", (key, time.time())).rowcount == 1


HELD_KEEP_HOURS = 72   # a request nobody closed for 3 quiet days no longer keeps the sender in its conversation


def conversation_for(bot, store, channel: str, sender_hash: str, fresh_after_hours: float, phone_hash: str | None = None) -> tuple[dict, bool]:
    """The sender's conversation (a new one after `fresh_after_hours` of quiet). Returns (conversation, is_new).
    A conversation staff hold, or with an open request, is kept (up to HELD_KEEP_HOURS of quiet): the patient's answer
    to a staff reply lands in the staff thread, not in a fresh conversation the bot answers. (Phone: staff call back;
    a later call starts its own conversation.)"""
    with store.db() as c:
        link = c.execute("SELECT conversation_id FROM channel_links WHERE channel=? AND sender_hash=?", (channel, sender_hash)).fetchone()
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (link["conversation_id"],)).fetchone() if link else None
        held = bool(conv) and channel != "phone" and (conv["status"] == "staff" or bool(c.execute(
            "SELECT 1 FROM handoffs WHERE conversation_id=? AND status='open'", (conv["id"],)).fetchone()))
    quiet = time.time() - conv["seen_at"] if conv else None
    keep = bool(conv) and (quiet < fresh_after_hours * 3600 or (held and quiet < max(fresh_after_hours, HELD_KEEP_HOURS) * 3600))
    # At the message limit a chat app cannot «start a new conversation» (the web page's way): a fresh one starts here
    # and the open requests move with the patient (REVIEW-2 N2-1). A conversation staff hold never meets the limit
    # (Assistant._held answers first), so it stays as it is.
    full = keep and channel != "phone" and conv["status"] != "staff" and conv["user_messages"] >= bot.limits["messages_per_conversation"]
    if keep and not full:
        return dict(conv), False
    cid = bot.start("", channel=channel, channel_phone_hash=phone_hash)["conversation"]
    with store.db() as c:
        if full:
            c.execute("UPDATE handoffs SET conversation_id=? WHERE conversation_id=? AND status='open'", (cid, conv["id"]))
            c.execute("UPDATE conversations SET lang=? WHERE id=?", (conv["lang"], cid))
        c.execute("INSERT INTO channel_links(channel, sender_hash, conversation_id, updated_at) VALUES (?,?,?,?) "
                  "ON CONFLICT(channel, sender_hash) DO UPDATE SET conversation_id=excluded.conversation_id, updated_at=excluded.updated_at",
                  (channel, sender_hash, cid, time.time()))
    return bot._load(cid), True


def text_turn(bot, conv: dict, text: str) -> dict:
    """A typed (or heard) message: the code goes to the server's check, never the model; anything else to the agent."""
    cid = conv["id"]
    digits = only_code(text)
    if digits and conv["otp_hash"] and (conv["otp_expires"] or 0) > time.time():
        r = bot.verify(cid, digits)
        if not r.get("ok"):
            return {"reply": r["message"], "ui": {}}
        res = bot.message(cid, verified_msg(bot._lang(cid), r["first_name"])).as_dict()
        res["reply"] = ch(bot._lang(cid), "verified") + "\n\n" + (res.get("reply") or "")
        return res
    return bot.message(cid, text).as_dict()


def slot_tap(bot, conv: dict, payload: str) -> dict:
    """A tapped time, payload «slot|<slot id>» (WhatsApp row, Messenger/Instagram button): the exact slot goes to the
    assistant. A button sent before the upgrade carries «slot|<day>|<doctor>» and is still understood as text."""
    ref = payload.split("|")
    if len(ref) == 2 and ref[1].isdigit():
        return bot.pick_slot(conv["id"], int(ref[1])).as_dict()
    _, day, doctor = (ref + ["", ""])[:3]
    return bot.message(conv["id"], pick_slot(conv.get("lang") or "ar", day, doctor)).as_dict()


def action_tap(bot, conv: dict, payload: str) -> dict:
    """A tap on a review card's button, payload «act|<action id>|1» (confirm) or «act|<action id>|0» (cancel)."""
    _, aid, yes = (payload.split("|") + ["", ""])[:3]
    return bot.confirm(conv["id"], aid, yes == "1").as_dict()


def disclosure(clinic: dict, assistant_name: str, lang: str = "ar") -> str:
    """First reply on any messaging channel: the patient must know they are talking to an AI."""
    return ch(lang, "disclosure", assistant=assistant_name, clinic=clinic["name"], emergency=clinic["emergency"]) + "\n\n"
