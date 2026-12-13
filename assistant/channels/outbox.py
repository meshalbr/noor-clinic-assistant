"""Staff replies to a hand-off, sent back through the patient's own channel (api/inbox.py).

    note_contact   called by WhatsApp and Instagram/Messenger right before an answer is sent: the sender's address is
                   kept on every open request of the conversation that has none (handoffs.channel_address), so
                   reception can answer there. Whether or not this answer made the request: a request the server made
                   on its own (a code it could not send) needs the address too, and the outward answer stays the same
                   for every ID, so nothing leaks. A conversation without an open request keeps the sender as a hash
                   only (channels/whatsapp.py). The address is deleted on resolve and by the purge.
    Outbox.send    whatsapp / messenger / instagram: a text to the kept address, inside Meta's 24-hour window after the
                   patient's last message; web: the chat page fetches it (GET /api/chat/{cid}/updates, web_updates);
                   phone: staff call back on the number on the request.
    staff_outbox   the web reply in clear text, for delivery only (the message log and the audit keep it masked: staff
                   may give the patient a number to call). Deleted on resolve, after a day, and by the purge.
    patient_wrote  a patient writing into a conversation staff hold: handoffs.patient_wrote_at, the inbox badge;
                   cleared by the next staff reply. An emergency also marks the request «طارئ». A hold staff
                   left unanswered for a day goes back to the assistant (release_if_due).
The model never sees an address: it lives only in the hand-off row.
"""

from __future__ import annotations

import time

from ..ai.i18n import ch
from ..core import logs

log = logs.get("outbox")
WINDOW_SECONDS = 24 * 3600   # Meta: a business may write freely only within 24 h of the person's last message
WEB_KEEP_SECONDS = 24 * 3600  # a web reply waits this long for the page; the chat page polls every 5 s
RESOLVE_GRACE_SECONDS = 15 * 60   # a reply sent just before «تم الحل» can still be fetched
EMERGENCY_MARK = "طارئ: "

SCHEMA = """
CREATE TABLE IF NOT EXISTS staff_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, at REAL NOT NULL,
    text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_staff_outbox_conv ON staff_outbox(conversation_id, id);
"""
COLUMNS = [("handoffs", "patient_wrote_at", "REAL"),            # added to an existing database if missing
           ("conversations", "web_polled_at", "REAL")]          # the chat page's last /updates call (web_open)
WEB_OPEN_SECONDS = 30   # the page asks every 5 s while a request is open: silent longer than this, it was closed
_ready: set = set()


def ensure(store) -> None:
    """This module's table and column, made once per database (like clinic_tools/calendar.ensure)."""
    if store in _ready:
        return
    with store.db() as c:
        c.executescript(SCHEMA)
        for table, column, spec in COLUMNS:
            if column not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")
    _ready.add(store)


def note_contact(store, conv: dict, result: dict | None, address: str) -> bool:
    """Keeps the sender's address on the conversation's open requests. Returns False when there is nothing to send:
    staff hold the conversation, so the bot stays silent (the channel must not even send an empty message), except
    for an emergency, which always gets the 997 answer."""
    if address:
        with store.db() as c:
            c.execute("UPDATE handoffs SET channel_address=? WHERE conversation_id=? AND status='open' AND channel_address IS NULL",
                      (address, conv["id"]))
    ui = (result or {}).get("ui") or {}
    return not ui.get("with_staff") or bool(ui.get("emergency") and (result or {}).get("reply"))


def patient_wrote(store, cid: str, emergency: bool = False) -> None:
    """The patient wrote into a conversation staff hold: the inbox shows it first, with a badge."""
    ensure(store)
    with store.db() as c:
        c.execute("UPDATE handoffs SET patient_wrote_at=? WHERE conversation_id=? AND status='open'", (time.time(), cid))
        if emergency:   # the category stays; the reason says it first
            c.execute("UPDATE handoffs SET reason=? || reason WHERE conversation_id=? AND status='open' AND reason NOT LIKE ?",
                      (EMERGENCY_MARK, cid, EMERGENCY_MARK + "%"))


def staff_answered(store, cid: str) -> None:
    ensure(store)
    with store.db() as c:
        c.execute("UPDATE handoffs SET patient_wrote_at=NULL WHERE conversation_id=? AND status='open'", (cid,))


def release_if_due(store, cid: str, hours: float) -> bool:
    """A hold whose last staff reply is older than `hours` (inbox.release_after_hours, default 24; 0 = never) goes back
    to the assistant. The request stays open in the inbox."""
    with store.db() as c:
        last = c.execute("SELECT MAX(at) AS at FROM messages WHERE conversation_id=? AND role='staff'", (cid,)).fetchone()["at"]
        if hours <= 0 or last is None or time.time() - last < hours * 3600:
            return False
        if not c.execute("UPDATE conversations SET status='open' WHERE id=? AND status='staff'", (cid,)).rowcount:
            return False
        store.audit(c, "system", "handoff_released", cid, {"after_hours": hours})
    return True


def keep_for_web(store, cid: str, text: str) -> int:
    """The staff reply in clear, for the web page to fetch (short-lived; the log keeps the masked copy)."""
    ensure(store)
    now = time.time()
    with store.db() as c:
        c.execute("DELETE FROM staff_outbox WHERE at < ?", (now - WEB_KEEP_SECONDS,))
        return c.execute("INSERT INTO staff_outbox(conversation_id, at, text) VALUES (?,?,?)", (cid, now, text)).lastrowid


def web_open(store, cid: str) -> bool:
    """The patient's chat page is still there: it asked for updates, or the patient wrote, in the last WEB_OPEN_SECONDS.
    A reply to a page closed hours ago is not «shown to the patient» and must not hold the chat (REVIEW-2 N2-2)."""
    ensure(store)
    with store.db() as c:
        r = c.execute("SELECT MAX(COALESCE(web_polled_at, 0), seen_at) AS at FROM conversations WHERE id=?", (cid,)).fetchone()
    return bool(r and r["at"] and time.time() - r["at"] <= WEB_OPEN_SECONDS)


def web_updates(store, cid: str, after: int = 0) -> list[dict]:
    """The page's poll (GET /api/chat/{cid}/updates): staff replies after `after`; the call itself shows the page is open."""
    ensure(store)
    with store.db() as c:
        c.execute("UPDATE conversations SET web_polled_at=? WHERE id=?", (time.time(), cid))
        return [dict(r) for r in c.execute("SELECT id, at, text FROM staff_outbox WHERE conversation_id=? AND id>? AND at>=? "
                                           "ORDER BY id LIMIT 20", (cid, after, time.time() - WEB_KEEP_SECONDS))]


def forget(store, cid: str) -> None:
    """On resolve: the clear-text replies go (a reply of the last minutes stays until the page has fetched it)."""
    ensure(store)
    with store.db() as c:
        c.execute("DELETE FROM staff_outbox WHERE conversation_id=? AND at < ?", (cid, time.time() - RESOLVE_GRACE_SECONDS))


def address_of(store, cid: str) -> str | None:
    with store.db() as c:
        r = c.execute("SELECT channel_address FROM handoffs WHERE conversation_id=? AND status='open' AND channel_address IS NOT NULL "
                      "ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    return r["channel_address"] if r else None


def local_phone(address: str | None) -> str | None:
    """A WhatsApp address (9665XXXXXXXX) as the number reception dials (05XXXXXXXX)."""
    if not address or not address.isdigit():
        return None
    return "0" + address[3:] if address.startswith("9665") and len(address) == 12 else "+" + address


class Outbox:
    HOLDS = ("sent", "web")   # only a reply the patient really gets hands the conversation to staff

    def __init__(self, store, whatsapp=None, meta=None):
        self.store, self.whatsapp, self.meta = store, whatsapp, meta

    def send(self, conv: dict, text: str) -> str:
        """Delivers a staff reply. Returns sent | web | web_closed | call | no_address | window_closed | failed."""
        channel = conv.get("channel") or "web"
        if channel == "web":
            keep_for_web(self.store, conv["id"], text)   # kept a day all the same, in case the page is still open
            return "web" if web_open(self.store, conv["id"]) else "web_closed"
        if channel == "phone":
            return "call"
        address = address_of(self.store, conv["id"])
        if not address:
            return "no_address"
        if time.time() - conv["seen_at"] > WINDOW_SECONDS:
            return "window_closed"
        body = ch(conv.get("lang") or "ar", "staff_reply", text=text)
        try:
            if channel == "whatsapp" and self.whatsapp:
                from .whatsapp import _text
                ok = self.whatsapp.send(_text(address, body))
            elif channel in ("messenger", "instagram") and self.meta:
                account, _, recipient = address.partition("|")
                ok = self.meta.send(channel, account, recipient, {"text": body[:2000]})
            else:
                return "failed"
        except Exception:
            log.exception("staff reply on %s failed", channel)
            return "failed"
        return "failed" if ok is False else "sent"
