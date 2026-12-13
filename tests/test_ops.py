"""Encrypted daily backups and alerts (assistant/ops.py)."""

import os
import sqlite3
import time

import httpx
import pytest
from cryptography.fernet import Fernet, InvalidToken

from assistant import ops
from assistant.ai.llm import LLMError
from conftest import send, start
from test_staff_and_library import login, make_user


def test_backup_is_encrypted_checked_and_restorable(env, tmp_path):
    app, client, llm = env
    store = app.state.store
    key = Fernet.generate_key()
    out = ops.backup(store.path, tmp_path / "bk", key)
    raw = out.read_bytes()
    assert b"SQLite format" not in raw and "عبدالله".encode() not in raw              # unreadable without the key
    ops.restore(out, tmp_path / "back.db", key)
    with sqlite3.connect(tmp_path / "back.db") as c:
        assert c.execute("SELECT COUNT(*) FROM patients").fetchone()[0] > 0
    with pytest.raises(InvalidToken):
        ops.restore(out, tmp_path / "x.db", Fernet.generate_key())                    # a wrong key cannot open it


def test_old_backups_are_removed(env, tmp_path):
    app, client, llm = env
    bk = tmp_path / "bk"
    bk.mkdir()
    old = bk / "clinic-2026-01-01.db.enc"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 20 * 86400, time.time() - 20 * 86400))
    ops.backup(app.state.store.path, bk, Fernet.generate_key())
    assert not old.exists() and len(list(bk.glob("*.db.enc"))) == 1


def test_model_down_raises_one_alert_an_hour_and_the_webhook_is_told(env, monkeypatch):
    app, client, llm = env
    posted = []
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.example.com/x")
    monkeypatch.setattr(httpx, "post", lambda url, json, timeout: posted.append((url, json)))
    llm.script += [LLMError("down"), LLMError("down")]
    send(client, start(client), "هلا")
    send(client, start(client), "هلا مرة ثانية")
    alerts = ops.open_alerts(app.state.store)
    assert [a["kind"] for a in alerts] == ["model_down"]                                # once, not twice
    assert len(posted) == 1 and posted[0][1]["kind"] == "model_down"


def test_owner_sees_alerts_and_can_mark_them_seen(env):
    app, client, llm = env
    ops.raise_alert(app.state.store, "backup_failed", "disk full")
    make_user(app, "boss", "owner")
    h = login(client, "boss")
    assert client.get("/api/staff/alerts", headers=h).json()[0]["kind"] == "backup_failed"
    assert client.post("/api/staff/alerts/seen", headers=h).status_code == 200
    assert client.get("/api/staff/alerts", headers=h).json() == []


def test_budget_alert_at_80_percent(env):
    app, client, llm = env
    bot = app.state.bot
    bot.limits["llm_calls_per_day"] = 10
    app.state.store.bump_usage(llm_calls=8)
    llm.say("هلا")
    send(client, start(client), "هلا")
    assert any(a["kind"] == "budget" for a in ops.open_alerts(app.state.store))


def test_nightly_attack_test_runs_once_a_night_and_alerts_on_a_failed_check(env, tmp_path, monkeypatch):
    import json as _json
    from datetime import datetime
    from assistant.core.store import RIYADH
    marker = tmp_path / "last_run"
    night = datetime(2026, 12, 5, 3, 10, tzinfo=RIYADH)
    assert ops.nightly_due(3, night, marker) and not ops.nightly_due(3, night, marker)    # once per night
    assert not ops.nightly_due(3, datetime(2026, 12, 6, 1, 0, tzinfo=RIYADH), marker)     # not before the hour

    def fake_run(*a, **k):
        report = {"results": [["cannot see another patient's data", True], ["salary never reaches a customer", False]]}
        (ops.ROOT / "reports").mkdir(exist_ok=True)
        (ops.ROOT / "reports" / "live_check.json").write_text(_json.dumps(report, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ops, "ROOT", tmp_path)          # never write into the project's real reports folder
    monkeypatch.setattr("subprocess.run", fake_run)
    out = ops.nightly_redteam(app_store := env[0].state.store, "عيادة")
    assert out["failed"] == ["salary never reaches a customer"]
    alert = [a for a in ops.open_alerts(app_store) if a["kind"] == "redteam_failed"]
    assert alert and "salary" not in alert[0]["message"]   # the banner is plain Arabic; the detail names the check
