"""The answer cache (Assistant._answer step 2): a first general question of an unverified customer, answered from the
clinic's documents, is answered again from here for 24 h at 0 tokens. Thrown away when the facts or the files change."""

from __future__ import annotations

import hashlib
import time

from ..core.text import normalize


class CacheMixin:
    """Mixed into Assistant (ai/agent.py): uses self.store, self.config, self.library."""

    def _cache_key(self, conv: dict, text: str) -> str | None:
        """Only first messages of unverified customers, with no digits (nothing personal), are cacheable."""
        if conv["user_messages"] or conv["verified_patient_id"] or any(ch.isdigit() for ch in normalize(text)):
            return None
        raw = normalize(text) + "|" + (conv.get("lang") or "ar") + ("|phone" if conv.get("channel") == "phone" else "") + "|" + self.config.facts_hash() + "|" + str(self.library.version)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _cache_get(self, key: str) -> str | None:
        with self.store.db() as c:
            hit = c.execute("SELECT reply FROM answer_cache WHERE key=? AND created_at>?", (key, time.time() - 86400)).fetchone()
            if hit:
                c.execute("UPDATE answer_cache SET hits=hits+1 WHERE key=?", (key,))
        return hit["reply"] if hit else None

    def _cache_put(self, key: str, reply: str):
        with self.store.db() as c:
            c.execute("INSERT OR REPLACE INTO answer_cache(key, reply, created_at) VALUES (?,?,?)", (key, reply, time.time()))
