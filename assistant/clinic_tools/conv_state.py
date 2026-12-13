"""A conversation's identity steps that must survive between messages (table id_pending): the ID the customer typed
(the model only sees «[رقم الهوية]»), the mobile they typed (the model only sees «[رقم الجوال]», REVIEW-2 N2-10), a
registration waiting for its mobile code, the files on a shared WhatsApp number, and whether the privacy notice was
shown. The personal fields are cleared after an hour (here and by Store.purge_old). Re-exported by
clinic_tools/patients.py (patients.pending, patients.set_pending).
"""

from __future__ import annotations

import json
import time
import weakref

SCHEMA = """CREATE TABLE IF NOT EXISTS id_pending(conversation_id TEXT PRIMARY KEY, kind TEXT, number TEXT, reg TEXT,
    state TEXT, choose TEXT, notice INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL DEFAULT 0, mobile TEXT)"""
KEEP_SECONDS = 3600
PERSONAL = "kind=NULL, number=NULL, reg=NULL, state=NULL, mobile=NULL"   # what goes after KEEP_SECONDS
_ready: "weakref.WeakSet" = weakref.WeakSet()


def _make(conn) -> None:
    conn.execute(SCHEMA)
    if "mobile" not in {r[1] for r in conn.execute("PRAGMA table_info(id_pending)")}:   # a database made before N2-10
        conn.execute("ALTER TABLE id_pending ADD COLUMN mobile TEXT")


def _db(store, conn=None):
    """The table, made on first use (inside a transaction on its own connection: DDL is allowed there)."""
    if store not in _ready:
        if conn is not None:
            _make(conn)
        else:
            with store.db() as c:
                _make(c)
        _ready.add(store)
    return store


def pending(store, cid: str, conn=None) -> dict:
    """This conversation's identity steps (empty dict if none). Sensitive parts older than an hour are dropped.
    Inside a transaction pass its `conn` (a second connection would wait for the write lock)."""
    if conn is not None:
        _db(store, conn)
        r = conn.execute("SELECT * FROM id_pending WHERE conversation_id=? AND at>=?", (cid, time.time() - KEEP_SECONDS)).fetchone()
    else:
        with _db(store).db() as c:
            c.execute(f"UPDATE id_pending SET {PERSONAL} WHERE at<? AND (number IS NOT NULL OR reg IS NOT NULL OR "
                      "mobile IS NOT NULL)", (time.time() - KEEP_SECONDS,))
            c.execute("DELETE FROM id_pending WHERE at<?", (time.time() - 90 * 86400,))   # the conversation is long gone
            r = c.execute("SELECT * FROM id_pending WHERE conversation_id=?", (cid,)).fetchone()
    out = dict(r) if r else {}
    out["reg"] = json.loads(out["reg"]) if out.get("reg") else None
    return out


def set_pending(store, cid: str, conn=None, **fields) -> None:
    if "reg" in fields and fields["reg"] is not None:
        fields["reg"] = json.dumps(fields["reg"], ensure_ascii=False)
    cols = list(fields) + ["at"]
    sql = (f"INSERT INTO id_pending(conversation_id, {', '.join(cols)}) VALUES (?{',?' * len(cols)}) ON CONFLICT(conversation_id) "
           f"DO UPDATE SET {', '.join(f'{k}=excluded.{k}' for k in cols)}")
    args = (cid, *fields.values(), time.time())
    if conn is not None:
        _db(store, conn)   # the table exists before the write
        conn.execute(sql, args)
        return
    with _db(store).db() as c:
        c.execute(sql, args)
