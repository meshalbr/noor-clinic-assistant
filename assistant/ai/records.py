"""Conversation records (mixed into Assistant, ai/agent.py): a new conversation, loading it, the identity a tool call
sees (Ctx), the masked message log, notes in the model's view, the stored history and the part the model is sent."""

from __future__ import annotations

import json
import secrets
import time

from ..clinic_tools.tools import Ctx
from ..core import logs
from ..core.store import now_riyadh
from ..core.text import mask_personal
from . import handoff, prompts

log = logs.get("agent")


class RecordsMixin:
    """Uses self.store, self.config, self.clinic, self.library, self.branch_names, self.limits."""

    def start(self, ip_hash: str = "", kind: str = "customer", staff_user: str | None = None,
              channel: str = "web", channel_phone_hash: str | None = None) -> dict:
        """A new conversation. `channel_phone_hash`: the sender's phone as proven by the channel (WhatsApp), hashed."""
        cid = secrets.token_urlsafe(24)   # unguessable: the id is the conversation's only key
        now = time.time()
        with self.store.db() as c:
            c.execute("INSERT INTO conversations(id, created_at, seen_at, ip_hash, kind, staff_user, channel, channel_phone_hash) "
                      "VALUES (?,?,?,?,?,?,?,?)", (cid, now, now, ip_hash, kind, staff_user, channel, channel_phone_hash))
        greeting = prompts.GREETING_CUSTOMER.format(assistant=self.config["brand"]["assistant_name"], clinic=self.clinic["name"]) \
            if kind == "customer" else prompts.GREETING_STAFF
        log.info("conversation started (%s) %s", kind, cid[:8])
        return {"conversation": cid, "greeting": greeting}

    def _load(self, cid: str, kind: str = "customer") -> dict:
        with self.store.db() as c:
            r = c.execute("SELECT * FROM conversations WHERE id=? AND kind=?", (cid, kind)).fetchone()
        if not r:
            raise KeyError("conversation")
        return dict(r)

    def _ctx(self, conv: dict, labels: set[str] | None = None) -> Ctx:
        return Ctx(self.store, self.config, self.library, conv["id"], now_riyadh(), conv["verified_patient_id"],
                   json.loads(conv["allowed_ids"]), self.branch_names, labels or {"public"})

    def _log(self, cid: str, role: str, text: str, meta: dict | None = None):
        meta = {**(meta or {}), "trace": logs.trace_id.get()}
        with self.store.db() as c:
            c.execute("INSERT INTO messages(conversation_id, at, role, text, meta) VALUES (?,?,?,?,?)",
                      (cid, time.time(), role, mask_personal(text), json.dumps(meta, ensure_ascii=False)))

    def _note(self, cid: str, text: str):
        """Add a line to the model's view of the conversation (e.g. 'the customer confirmed')."""
        conv = self._load(cid)
        hist = json.loads(conv["history"]) + [{"role": "system", "content": text}]
        with self.store.db() as c:
            c.execute("UPDATE conversations SET history=? WHERE id=?", (json.dumps(hist[-60:], ensure_ascii=False), cid))

    def _handoff(self, cid: str | None, reason: str, category: str = "human") -> int:
        return handoff.create(self.store, cid, reason, category)   # ai/handoff.py: category, patient, one per category

    def _lang(self, cid: str) -> str:
        with self.store.db() as c:
            r = c.execute("SELECT lang FROM conversations WHERE id=?", (cid,)).fetchone()
        return r["lang"] if r else "ar"

    def _window(self, history: list) -> list:
        """The recent part of the conversation (fewer tokens), never starting in the middle of a tool exchange."""
        win = history[-self.limits["history_messages"]:]
        while win and win[0]["role"] != "user":
            win = win[1:]
        return win or history[-1:]

    def _save_history(self, cid: str, history: list, usage: dict):
        """Stored history keeps IDs and phone numbers masked: verification is server-side, the model no longer needs them."""
        for m in history:
            if m["role"] == "user" and m.get("content"):
                m["content"] = mask_personal(m["content"])
            for c in m.get("tool_calls") or []:
                c["function"]["arguments"] = mask_personal(c["function"]["arguments"])
        with self.store.db() as c:
            c.execute("UPDATE conversations SET history=?, tokens_in=tokens_in+?, tokens_out=tokens_out+?, cached_in=cached_in+? "
                      "WHERE id=?", (json.dumps(history[-60:], ensure_ascii=False), usage["in"], usage["out"], usage["cached"], cid))
