"""data/operator.db: the operator's own database, separate from every client's database.

    operators       the operator account(s): scrypt password hash, authenticator key (required), recovery codes, lockout
    op_sessions     login sessions (token stored as a hash) with their CSRF token; op_tickets: password ok, code next
    plans           plans and add-ons with their monthly price (seeded with today's values; edit the table to change)
    clients         per client: sector, plan, monthly price, add-ons, status, trial dates, paid until, notes
    audit           every operator action (who, what, which client, the fields changed)
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from ..core.store import Store
from ..tenants import TENANTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS operators(username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, totp_secret TEXT NOT NULL,
    totp_last INTEGER NOT NULL DEFAULT 0, recovery TEXT, failed INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS op_sessions(token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, csrf TEXT NOT NULL,
    created_at REAL NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS op_tickets(ticket_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'plan', name TEXT NOT NULL,
    monthly_price REAL NOT NULL, sort INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS clients(slug TEXT PRIMARY KEY, sector TEXT NOT NULL DEFAULT 'clinic', plan TEXT NOT NULL DEFAULT 'basic',
    price REAL, addons TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'trial', trial_start TEXT, trial_end TEXT,
    paid_until TEXT, notes TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
    client TEXT, detail TEXT);
"""
# today's offer (the sales sheet): the table is the source; these rows are only written into an empty table
SEED_PLANS = [("basic", "plan", "أساسية", 299, 1), ("professional", "plan", "احترافية", 599, 2),
              ("complex", "plan", "مجمع", 999, 3), ("phone", "addon", "الرد على المكالمات", 299, 10)]
STATUSES = ("trial", "paying", "paused", "ended")


def operator_db_path(tenants_dir: Path = TENANTS) -> Path:
    """OPERATOR_DB, else data/operator.db next to the tenants/ folder (the CLI and the server agree on it)."""
    return Path(os.environ.get("OPERATOR_DB") or Path(tenants_dir).parent / "data" / "operator.db")


class OpStore(Store):
    """Same connection and transaction helpers as a client's Store (core/store.py), its own tables."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as c:
            c.executescript(SCHEMA)
            if not c.execute("SELECT 1 FROM plans").fetchone():
                c.executemany("INSERT INTO plans(id, kind, name, monthly_price, sort) VALUES (?,?,?,?,?)", SEED_PLANS)

    def audit(self, conn, actor: str, event: str, client: str | None = None, detail: dict | None = None):
        conn.execute("INSERT INTO audit(at, actor, event, client, detail) VALUES (?,?,?,?,?)",
                     (time.time(), actor, event, client, json.dumps(detail or {}, ensure_ascii=False)))

    def plans(self) -> list[dict]:
        with self.db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM plans ORDER BY sort, id")]

    def client(self, slug: str, sector: str = "clinic") -> dict:
        """The client's commercial row (a client not yet in the table: the defaults, no dates)."""
        with self.db() as c:
            r = c.execute("SELECT * FROM clients WHERE slug=?", (slug,)).fetchone()
        row = dict(r) if r else {"slug": slug, "sector": sector, "plan": "basic", "price": None, "addons": "[]",
                                 "status": "trial", "trial_start": None, "trial_end": None, "paid_until": None, "notes": ""}
        row["addons"] = json.loads(row["addons"] or "[]")
        return row

    def save_client(self, conn, slug: str, fields: dict) -> None:
        cols = {**{k: v for k, v in self.client(slug).items() if k != "updated_at"}, **fields, "slug": slug}
        cols["addons"] = json.dumps(cols["addons"])
        cols["updated_at"] = time.time()
        names = list(cols)
        conn.execute(f"INSERT INTO clients({', '.join(names)}) VALUES ({', '.join('?' * len(names))}) ON CONFLICT(slug) DO UPDATE SET "
                     + ", ".join(f"{n}=excluded.{n}" for n in names if n != "slug"), [cols[n] for n in names])
