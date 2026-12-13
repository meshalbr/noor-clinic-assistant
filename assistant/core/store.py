"""The database: the clinic's booking data and the assistant's own records, in one SQLite file.

Every request opens its own connection (safe across threads). WAL mode lets the dashboard read while the
chat writes. Booking uses a conditional UPDATE, so two people can never take the same slot.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

RIYADH = timezone(timedelta(hours=3))  # Saudi Arabia has no daylight saving time

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients(id INTEGER PRIMARY KEY, national_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
    phone TEXT, birth_date TEXT NOT NULL, guardian_id INTEGER REFERENCES patients(id));
CREATE TABLE IF NOT EXISTS doctors(id INTEGER PRIMARY KEY, name TEXT NOT NULL, specialty TEXT NOT NULL, branch TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS slots(id INTEGER PRIMARY KEY, doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    start TEXT NOT NULL, booked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS appointments(id INTEGER PRIMARY KEY AUTOINCREMENT, patient_id INTEGER NOT NULL REFERENCES patients(id),
    slot_id INTEGER NOT NULL REFERENCES slots(id), status TEXT NOT NULL, reason TEXT, source TEXT NOT NULL DEFAULT 'assistant',
    created_at REAL NOT NULL DEFAULT (unixepoch()));

CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, created_at REAL NOT NULL, seen_at REAL NOT NULL,
    ip_hash TEXT, status TEXT NOT NULL DEFAULT 'open', kind TEXT NOT NULL DEFAULT 'customer', staff_user TEXT, verified_patient_id INTEGER, allowed_ids TEXT NOT NULL DEFAULT '[]',
    otp_hash TEXT, otp_patient_id INTEGER, otp_expires REAL, otp_attempts INTEGER NOT NULL DEFAULT 0,
    otp_sends INTEGER NOT NULL DEFAULT 0, history TEXT NOT NULL DEFAULT '[]', user_messages INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0, cached_in INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, at REAL NOT NULL,
    role TEXT NOT NULL, text TEXT NOT NULL, meta TEXT);
CREATE TABLE IF NOT EXISTS pending_actions(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, created_at REAL NOT NULL,
    tool TEXT NOT NULL, args TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', result TEXT);
CREATE TABLE IF NOT EXISTS handoffs(id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT, created_at REAL NOT NULL,
    reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', resolved_at REAL, resolved_by TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
    conversation_id TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS admins(username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'reception',
    created_at REAL NOT NULL, failed INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS admin_sessions(token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, csrf TEXT NOT NULL,
    created_at REAL NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS login_tickets(ticket_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS answer_cache(key TEXT PRIMARY KEY, reply TEXT NOT NULL, created_at REAL NOT NULL, hits INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS usage_daily(day TEXT PRIMARY KEY, llm_calls INTEGER NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0, cached_in INTEGER NOT NULL DEFAULT 0, cache_hits INTEGER NOT NULL DEFAULT 0,
    fast_answers INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0, fallbacks INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_links(channel TEXT NOT NULL, sender_hash TEXT NOT NULL, conversation_id TEXT NOT NULL,
    updated_at REAL NOT NULL, PRIMARY KEY(channel, sender_hash));
CREATE TABLE IF NOT EXISTS channel_seen(msg_hash TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS waitlist(id INTEGER PRIMARY KEY AUTOINCREMENT, patient_id INTEGER NOT NULL REFERENCES patients(id),
    specialty TEXT NOT NULL, date_from TEXT, date_to TEXT, created_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
    offered_slot INTEGER, offered_at REAL);
CREATE TABLE IF NOT EXISTS waitlist_offers(entry_id INTEGER NOT NULL, slot_id INTEGER NOT NULL, at REAL NOT NULL, PRIMARY KEY(entry_id, slot_id));
CREATE TABLE IF NOT EXISTS freed_slots(slot_id INTEGER NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL,
    detail TEXT, seen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, at REAL NOT NULL, conversation_id TEXT, source TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT 'open', seconds REAL);
CREATE INDEX IF NOT EXISTS ix_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS ix_slots_doctor ON slots(doctor_id, start);
CREATE UNIQUE INDEX IF NOT EXISTS ux_slots_doctor_start ON slots(doctor_id, start);
CREATE INDEX IF NOT EXISTS ix_appt_patient ON appointments(patient_id);
"""

# Columns added after the first release: added to an existing database if missing (never removes or changes data).
#   conversations.channel            web | whatsapp
#   conversations.channel_phone_hash HMAC of the sender's phone (WhatsApp): proves who is writing, see ai/identity.py
MIGRATIONS = [("conversations", "channel", "TEXT NOT NULL DEFAULT 'web'"), ("conversations", "channel_phone_hash", "TEXT"),
              # doctors set up from the dashboard (clinic_setup.py): weekly schedule, appointment length, on/off
              ("doctors", "schedule", "TEXT"), ("doctors", "slot_minutes", "INTEGER NOT NULL DEFAULT 30"),
              ("doctors", "active", "INTEGER NOT NULL DEFAULT 1"),
              # reminders (reminders.py): when the WhatsApp reminder went out, when the patient confirmed attendance
              ("appointments", "reminder_sent", "REAL"), ("appointments", "confirmed_at", "REAL"),
              # staff two-step login (api/totp.py): app key, key being set up, last used step, hashed recovery codes
              ("admins", "totp_secret", "TEXT"), ("admins", "totp_pending", "TEXT"), ("admins", "totp_last", "INTEGER NOT NULL DEFAULT 0"),
              ("admins", "recovery", "TEXT"),
              # the patient's language (ai/i18n.py): 'ar' or 'en', switched by the language they write in
              ("conversations", "lang", "TEXT NOT NULL DEFAULT 'ar'"),
              # phone calls (channels/phone.py): the number to call back, only on a staff request made by phone;
              # cleared when the request is resolved or after keep_conversations_days
              ("handoffs", "callback_phone", "TEXT"),
              # the upgrade wave (docs/UPGRADE-PLAN.md): doctor choice, patient kinds and family, hand-off contact,
              # waiting for one doctor, desk notes. All empty or defaulted: an existing database works unchanged
              ("doctors", "gender", "TEXT"), ("doctors", "title", "TEXT"), ("doctors", "fee", "REAL"),
              ("patients", "id_type", "TEXT NOT NULL DEFAULT 'national'"), ("patients", "gender", "TEXT"),
              ("patients", "relation", "TEXT"), ("patients", "status", "TEXT NOT NULL DEFAULT 'active'"),
              ("patients", "phone_hash", "TEXT"),
              ("handoffs", "category", "TEXT"), ("handoffs", "patient_id", "INTEGER"), ("handoffs", "channel_address", "TEXT"),
              ("waitlist", "doctor_id", "INTEGER"), ("waitlist", "branch", "TEXT"), ("waitlist", "period", "TEXT"),
              ("appointments", "note", "TEXT"),
              # a made-up file (seed_demo, upsert_test_patient): the only files whose code demo mode shows on screen
              ("patients", "demo", "INTEGER NOT NULL DEFAULT 0")]


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as c:
            c.executescript(SCHEMA)
            for table, column, spec in MIGRATIONS:
                if column not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")
                    if (table, column) == ("patients", "demo"):   # a demo database from before: its made-up files
                        for nid, name in [(p[1], p[2]) for p in DEMO_PATIENTS] + [(self.TEST_PATIENT_ID, TEST_PATIENT_NAME)]:
                            c.execute("UPDATE patients SET demo=1 WHERE national_id=? AND name=?", (nid, name))

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def tx(self):
        """One atomic transaction (BEGIN IMMEDIATE: takes the write lock at the start)."""
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    # -- small helpers ----------------------------------------------------------------------------------------
    def audit(self, conn, actor: str, event: str, conversation_id: str | None = None, detail: dict | None = None):
        conn.execute("INSERT INTO audit(at, actor, event, conversation_id, detail) VALUES (?,?,?,?,?)",
                     (time.time(), actor, event, conversation_id, json.dumps(detail or {}, ensure_ascii=False)))

    def setting(self, key: str, default: str) -> str:
        with self.db() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_setting(self, key: str, value: str) -> None:
        with self.db() as c:
            c.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, value))

    def bump_usage(self, **fields: int) -> None:
        day = now_riyadh().date().isoformat()
        cols = ", ".join(f"{k}={k}+?" for k in fields)
        with self.db() as c:
            c.execute("INSERT OR IGNORE INTO usage_daily(day) VALUES (?)", (day,))
            c.execute(f"UPDATE usage_daily SET {cols} WHERE day=?", (*fields.values(), day))

    def usage_today(self) -> dict:
        day = now_riyadh().date().isoformat()
        with self.db() as c:
            r = c.execute("SELECT * FROM usage_daily WHERE day=?", (day,)).fetchone()
        return dict(r) if r else {"day": day, "llm_calls": 0}

    TEST_PATIENT_ID = "1999999999"   # national ID of the demo file that carries the owner's own phone (SMS tests)

    def upsert_test_patient(self, phone: str) -> None:
        """Demo only: a patient file with the owner's real phone, so a real SMS code can be received and checked.
        The seed patients keep their made-up numbers and never get an SMS."""
        with self.db() as c:
            c.execute("INSERT INTO patients(national_id, name, phone, birth_date, demo) VALUES (?,?,?,?,1) "
                      "ON CONFLICT(national_id) DO UPDATE SET phone=excluded.phone WHERE demo=1",
                      (self.TEST_PATIENT_ID, TEST_PATIENT_NAME, phone, "1990-01-01"))

    def purge_if_due(self, days: int, every_seconds: float = 86400) -> int | None:
        """purge_old at most once a day (the time is kept in settings, so restarts do not matter). The app calls this
        while it runs: before, the purge ran only at startup, so a server that never restarted never deleted anything."""
        last = float(self.setting("last_purge", "0") or 0)
        if time.time() - last < every_seconds:
            return None
        self.set_setting("last_purge", str(time.time()))
        return self.purge_old(days)

    def purge_old(self, days: int) -> int:
        """Delete conversations (and their messages and actions) older than `days`. Returns how many."""
        cutoff = time.time() - days * 86400
        with self.tx() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM conversations WHERE seen_at < ?", (cutoff,))]
            # tables other modules make on first use: the typed ID (clinic_tools/patients.py), staff replies waiting
            # for the web page (channels/outbox.py)
            later = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                                                  "('id_pending', 'staff_outbox')")}
            for cid in ids:
                c.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
                c.execute("DELETE FROM pending_actions WHERE conversation_id=?", (cid,))
                c.execute("DELETE FROM channel_links WHERE conversation_id=?", (cid,))
                for table in later:
                    c.execute(f"DELETE FROM {table} WHERE conversation_id=?", (cid,))
                c.execute("DELETE FROM conversations WHERE id=?", (cid,))
            if "id_pending" in later:   # a typed ID, mobile or registration is kept an hour, whoever reads it next (PDPL)
                mobile = "mobile" in {r[1] for r in c.execute("PRAGMA table_info(id_pending)")}   # clinic_tools/conv_state.py
                c.execute("UPDATE id_pending SET kind=NULL, number=NULL, reg=NULL, state=NULL" + (", mobile=NULL" if mobile else "")
                          + " WHERE at<? AND (number IS NOT NULL OR reg IS NOT NULL" + (" OR mobile IS NOT NULL)" if mobile else ")"),
                          (time.time() - 3600,))
            if "staff_outbox" in later:   # a staff reply the web page never fetched
                c.execute("DELETE FROM staff_outbox WHERE at<?", (cutoff,))
            c.execute("DELETE FROM channel_seen WHERE at < ?", (time.time() - 3 * 86400,))   # duplicate deliveries come within minutes
            c.execute("DELETE FROM admin_sessions WHERE expires < ?", (time.time(),))
            c.execute("DELETE FROM answer_cache WHERE created_at < ?", (time.time() - 86400,))
            c.execute("UPDATE handoffs SET callback_phone=NULL, channel_address=NULL WHERE (callback_phone IS NOT NULL OR "
                      "channel_address IS NOT NULL) AND (status='resolved' OR created_at < ?)", (cutoff,))   # contacts (WP5)
            if ids:
                self.audit(c, "system", "purge", None, {"conversations": len(ids), "older_than_days": days})
        return len(ids)


def now_riyadh() -> datetime:
    return datetime.now(RIYADH).replace(tzinfo=None, second=0, microsecond=0)


# -- demo data (fictional people; dates are relative to today so the demo never goes stale) -----------------------

DEMO_PATIENTS = [
    (1, "1012345678", "عبدالله محمد القحطاني", "0551234567", "1988-03-14", None),
    (2, "1098765432", "نورة سعد العتيبي", "0559876543", "1995-07-02", None),
    (3, "2034567890", "أحمد حسن علي", "0561112233", "1990-11-20", None),
    (4, "1045678901", "ريم خالد الزهراني", "0547778899", "2001-01-09", None),
    (5, "1056789012", "فهد عبدالرحمن الدوسري", "0533334444", "1979-05-30", None),
    (6, "1123456789", "سلمان عبدالله القحطاني", None, "2019-06-11", 1),
    (7, "1134567890", "جود فهد الدوسري", None, "2014-02-25", 5),
]
TEST_PATIENT_NAME = "مراجع تجريبي"
DEMO_DOCTORS = [
    (1, "د. سارة الغامدي", "dermatology", "rakah"),
    (2, "د. خالد الشهري", "dermatology", "aqrabiya"),
    (3, "د. منى الحربي", "dentistry", "rakah"),
    (4, "د. ماجد العنزي", "dentistry", "aqrabiya"),
    (5, "د. هند السبيعي", "pediatrics", "rakah"),
    (6, "د. تركي المطيري", "family_medicine", "aqrabiya"),
    (7, "د. لمى القرشي", "ophthalmology", "rakah"),
    (8, "د. يوسف البقمي", "orthopedics", "aqrabiya"),
    (9, "د. أحمد الزهراني", "orthopedics", "rakah"),      # a second doctor: the call offers every doctor of a specialty
]
TIMES = ["09:00", "10:00", "11:00", "16:00", "17:00", "19:00", "20:00"]


def seed_demo(store: Store, today: date | None = None, days: int = 14) -> None:
    """Fill an empty database with the fictional clinic. Does nothing if patients already exist."""
    today = today or now_riyadh().date()
    with store.tx() as c:
        if c.execute("SELECT COUNT(*) FROM patients").fetchone()[0]:
            return
        c.executemany("INSERT INTO patients(id, national_id, name, phone, birth_date, guardian_id, demo) VALUES (?,?,?,?,?,?,1)",
                      DEMO_PATIENTS)
        c.executemany("INSERT INTO doctors(id, name, specialty, branch) VALUES (?,?,?,?)", DEMO_DOCTORS)
        work_days = [d for d in (today + timedelta(i) for i in range(days)) if d.weekday() != 4]  # Friday closed
        for doc, *_ in DEMO_DOCTORS:
            for di, d in enumerate(work_days):
                for ti, t in enumerate(TIMES):
                    busy = int((doc * 7 + di * 3 + ti) % 4 == 0)
                    c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (?,?,?)", (doc, f"{d.isoformat()} {t}", busy))
        # two existing appointments so "my appointments" has something to show
        for pid, doc, day_i, t, reason in [(1, 1, 3, "10:00", "حبوب في الوجه"), (2, 3, 5, "16:00", "تنظيف أسنان")]:
            start = f"{work_days[day_i].isoformat()} {t}"
            sid = c.execute("SELECT id FROM slots WHERE doctor_id=? AND start=?", (doc, start)).fetchone()[0]
            c.execute("UPDATE slots SET booked=1 WHERE id=?", (sid,))
            c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason, source) VALUES (?,?,?,?,?)",
                      (pid, sid, "booked", reason, "reception"))
