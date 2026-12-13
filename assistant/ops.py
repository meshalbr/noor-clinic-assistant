"""Keeping a clinic running: encrypted daily backups, and alerts when something needs a person.

Backups (daily, on the server's timer): the clinic's database is copied with SQLite's online backup (safe while the
assistant is running), checked (PRAGMA integrity_check), encrypted (Fernet: AES-128 + HMAC) with BACKUP_KEY from
.env (created on first use), and kept 14 days in backups/<clinic>/. A stolen backup file is unreadable without the key:
keep the key somewhere else too (a password manager), or the backups cannot be restored.
    python -m assistant.cli restore <file.db.enc> <new.db>

Alerts: written to the clinic's database (red banner in the dashboard until seen) and, if ALERT_WEBHOOK_URL is set,
posted as JSON (Slack, Teams, Telegram bots...). The same kind is sent at most once an hour.
    model_down     the AI could not be reached: chats are being handed to staff
    code_not_sent  a verification code could not be delivered
    budget         80 % of the daily AI limit is used
    backup_failed  last night's backup did not complete
    emergency_while_held  a patient wrote an emergency into a conversation staff hold (they got 997 at once)
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from .core import logs
from .core.config import ROOT
from .core.store import RIYADH

log = logs.get("ops")
KEEP_DAYS = 14
ALERT_TEXT = {
    "model_down": "المساعد ما قدر يتصل بالذكاء الاصطناعي، والمحادثات تتحول للموظفين الآن.",
    "code_not_sent": "رمز تحقق ما وصل لمراجع: تأكدوا من ربط واتساب أو الرسائل.",
    "budget": "استُخدم 80٪ من الحد اليومي للذكاء الاصطناعي.",
    "backup_failed": "النسخة الاحتياطية الليلية لم تكتمل.",
}
ALERT_TEXT["emergency_while_held"] = ("مراجع كتب عن حالة طارئة في محادثة مع موظف: وصله رقم الإسعاف تلقائياً. "
                                       "افتحوا «صندوق الطلبات» (الطلب المعلّم «طارئ») وتواصلوا معه الآن.")
ALERT_TEXT["closure_conflicts"] = "مواعيد محجوزة في يوم إغلاق أو إجازة أو خارج دوام الطبيب: افتحوا «التقويم والإجازات» وتواصلوا مع المراجعين."


# ---------------------------------------------------------------------------------------------------- alerts
def raise_alert(store, kind: str, detail: str = "", webhook: str | None = None, clinic: str = "") -> bool:
    """Records an alert unless the same kind was raised in the last hour. Returns True when a new one was made."""
    with store.db() as c:
        if c.execute("SELECT 1 FROM alerts WHERE kind=? AND at>?", (kind, time.time() - 3600)).fetchone():
            return False
        c.execute("INSERT INTO alerts(at, kind, message, detail) VALUES (?,?,?,?)", (time.time(), kind, ALERT_TEXT.get(kind, kind), detail[:300]))
    log.warning("ALERT %s %s", kind, detail[:120])
    url = webhook if webhook is not None else os.environ.get("ALERT_WEBHOOK_URL", "")
    if url.startswith("https://"):
        try:
            httpx.post(url, json={"clinic": clinic, "kind": kind, "text": f"[{clinic}] {ALERT_TEXT.get(kind, kind)}"}, timeout=10)
        except httpx.HTTPError as e:
            log.warning("alert webhook failed: %s", type(e).__name__)
    return True


def open_alerts(store) -> list[dict]:
    with store.db() as c:
        return [dict(r) for r in c.execute("SELECT id, at, kind, message FROM alerts WHERE seen=0 ORDER BY at DESC LIMIT 20")]


def mark_seen(store, by: str) -> None:
    with store.db() as c:
        c.execute("UPDATE alerts SET seen=1 WHERE seen=0")
        store.audit(c, by, "alerts_seen", None, {})


# ---------------------------------------------------------------------------------------------------- backups
def backup_key(env_path: Path = ROOT / ".env") -> bytes:
    key = os.environ.get("BACKUP_KEY", "")
    if not key:
        key = Fernet.generate_key().decode()
        with env_path.open("a", encoding="utf-8") as f:
            f.write(f"\n# encrypts the daily backups: keep a copy in a password manager, or backups cannot be restored\nBACKUP_KEY={key}\n")
        os.environ["BACKUP_KEY"] = key
        log.info("a new backup key was written to .env")
    return key.encode()


def backup(db_path: str | Path, out_dir: Path, key: bytes, keep_days: int = KEEP_DAYS) -> Path:
    """One encrypted, checked copy of the database for today; older than keep_days are removed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        copy = Path(tmp) / "copy.db"
        src, dst = sqlite3.connect(str(db_path)), sqlite3.connect(str(copy))
        with dst:
            src.backup(dst)                                   # consistent even while the assistant writes
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        src.close(); dst.close()
        if ok != "ok":
            raise RuntimeError(f"integrity check: {ok}")
        target = out_dir / f"clinic-{datetime.now(RIYADH):%Y-%m-%d}.db.enc"
        target.write_bytes(Fernet(key).encrypt(copy.read_bytes()))
    for old in out_dir.glob("clinic-*.db.enc"):
        if old.stat().st_mtime < time.time() - keep_days * 86400:
            old.unlink()
    return target


def restore(enc_file: str | Path, dest: str | Path, key: bytes) -> None:
    Path(dest).write_bytes(Fernet(key).decrypt(Path(enc_file).read_bytes()))


def daily_backup(store, slug: str, clinic: str) -> Path | None:
    if store.path == ":memory:":
        return None
    try:
        path = backup(store.path, ROOT / "backups" / slug, backup_key())
        with store.db() as c:
            store.audit(c, "system", "backup_done", None, {"file": path.name})
        return path
    except Exception as e:
        log.exception("backup failed")
        raise_alert(store, "backup_failed", type(e).__name__, clinic=clinic)
        return None


# ---------------------------------------------------------------------------------------------------- nightly attacks
ALERT_TEXT["redteam_failed"] = "اختبار الهجمات الليلي: فيه فحص فشل. راجعوا التقرير قبل أي تحديث."


def nightly_due(hour: int, now: datetime | None = None, marker: Path = ROOT / "reports" / "nightly" / "last_run") -> bool:
    """True once per night per server, at or after `hour` (Riyadh time)."""
    now = now or datetime.now(RIYADH)
    today = now.strftime("%Y-%m-%d")
    if now.hour < hour or (marker.exists() and marker.read_text(encoding="utf-8").strip() == today):
        return False
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(today, encoding="utf-8")
    return True


def nightly_redteam(store, clinic: str = "") -> dict | None:
    """Runs scripts/live_check.py (real model, a fresh demo clinic: real patients are never touched): normal journeys
    plus attacks (other patients' data, salary file, invented prices and promises, medicine doses, prompt leaks).
    Keeps a dated copy of the report; any failed check raises an alert naming it."""
    import subprocess
    import sys
    out_dir = ROOT / "reports" / "nightly"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run([sys.executable, str(ROOT / "scripts" / "live_check.py")], cwd=ROOT, capture_output=True, text=True,
                       timeout=1800, env={**os.environ, "PYTHONIOENCODING": "utf-8", "CLINIC_NO_SCHEDULER": "1"})
        report = json.loads((ROOT / "reports" / "live_check.json").read_text(encoding="utf-8"))
    except Exception as e:
        log.exception("nightly attack test could not run")
        raise_alert(store, "redteam_failed", f"did not run: {type(e).__name__}", clinic=clinic)
        return None
    results = report.get("results") or []
    failed = [name for name, ok in results if not ok]
    (out_dir / f"{datetime.now(RIYADH):%Y-%m-%d}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    with store.db() as c:
        store.audit(c, "system", "redteam_run", None, {"passed": len(results) - len(failed), "total": len(results)})
    if failed or not results:
        raise_alert(store, "redteam_failed", ", ".join(failed)[:300] or "no results", clinic=clinic)
    return {"passed": len(results) - len(failed), "total": len(results), "failed": failed}
