"""The operator dashboard (assistant/operator/): one owner manages every client from its own address. Login needs the
authenticator code; clients' addresses and the channels-only server never reach it; it reads counts, never patients."""

import re
import time
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from assistant import cli, ops
from assistant.api import totp
from assistant.api.app import create_app
from assistant.api.platform import Platform
from assistant.core.config import PRIVACY_NOTICE
from assistant.core.store import now_riyadh
from assistant.operator import fleet
from assistant.operator.auth import init_operator
from assistant.tenants import create_clinic
from conftest import FakeLLM

OP, A, B = {"host": "ops.localhost"}, {"host": "alef.localhost"}, {"host": "baa.localhost"}
SECRET_BITS = ["سلطان الاختباري", "1234567890", "0551234567", "966551234567", "نص سري للمراجع", "ألم في الضرس الأيسر", "a1b2c3d4e5f6"]


@pytest.fixture()
def op(tmp_path, monkeypatch):
    for k in ("CLINIC_ROUTES", "OPERATOR_DB", "OPERATOR_HTTPS", "OPERATOR_HOST"):
        monkeypatch.delenv(k, raising=False)
    tenants = tmp_path / "tenants"
    create_clinic(tenants, "alef", "عيادة ألف", "alef.example.com")
    create_clinic(tenants, "baa", "عيادة باء", "baa.example.com")
    llm = FakeLLM()
    plat = Platform(tenants, default_app=None, llm=llm, operator_host="ops.localhost")
    creds = init_operator(plat.operator.state.store, "boss")
    return plat, TestClient(plat), creds, llm


def code(secret, offset=0):
    return totp.code_at(secret, int(time.time() // totp.STEP) + offset)


def login(client, creds, offset=0):
    r = client.post("/api/operator/login", json={"username": "boss", "password": creds["password"]}, headers=OP)
    assert r.status_code == 200 and r.json()["need_2fa"], r.text
    r = client.post("/api/operator/login/2fa", json={"ticket": r.json()["ticket"], "code": code(creds["secret"], offset)}, headers=OP)
    assert r.status_code == 200, r.text
    return {**OP, "x-csrf-token": r.json()["csrf"]}


def events(plat):
    with plat.operator.state.store.db() as c:
        return [r[0] for r in c.execute("SELECT event FROM audit ORDER BY id")]


def test_login_requires_the_authenticator_code(op):
    plat, client, creds, _ = op
    r = client.post("/api/operator/login", json={"username": "boss", "password": creds["password"]}, headers=OP)
    assert r.json() == {"need_2fa": True, "ticket": r.json()["ticket"]}
    assert client.get("/api/operator/me", headers=OP).status_code == 401          # the password alone is no session
    bad = client.post("/api/operator/login/2fa", json={"ticket": r.json()["ticket"], "code": "000000"}, headers=OP)
    assert bad.status_code == 401
    ok = client.post("/api/operator/login/2fa", json={"ticket": r.json()["ticket"], "code": code(creds["secret"])}, headers=OP)
    assert ok.status_code == 200
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/operator/me", headers=OP).json()["username"] == "boss"
    assert {"login_2fa_failed", "login"} <= set(events(plat))


def test_lockout_after_five_failures(op):
    plat, client, creds, _ = op
    for _ in range(5):
        assert client.post("/api/operator/login", json={"username": "boss", "password": "wrong-password-xx"}, headers=OP).status_code == 401
    r = client.post("/api/operator/login", json={"username": "boss", "password": creds["password"]}, headers=OP)
    assert r.status_code == 429
    assert events(plat).count("login_failed") == 5


def test_no_default_account_and_init_shows_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPERATOR_DB", str(tmp_path / "data" / "operator.db"))
    assert cli.main(["operator-init", "boss"]) == 0
    out = capsys.readouterr().out
    assert "authenticator key" in out and "otpauth://" in out
    assert cli.main(["operator-init", "boss"]) == 2                                  # never overwritten silently
    assert cli.main(["operator-init", "boss", "--reset"]) == 0


def test_a_client_address_never_reaches_the_operator(op):
    plat, client, creds, _ = op
    login(client, creds)
    for host in (A, B, {"host": "alef.example.com"}, {"host": "unknown.example.com"}):
        assert client.get("/api/operator/overview", headers=host).status_code == 404
        assert client.post("/api/operator/login", json={"username": "boss", "password": creds["password"]}, headers=host).status_code == 404
    assert "operator" not in client.get("/", headers=A).text
    assert client.get("/api/operator/overview", headers=OP).status_code == 200
    with pytest.raises(ValueError):   # the operator address can never be a client's address
        Platform(plat.tenants_dir, default_app=None, llm=FakeLLM(), operator_host="alef.example.com")


def test_channels_only_server_has_no_operator(op, monkeypatch, tmp_path):
    plat, client, creds, _ = op
    monkeypatch.setenv("CLINIC_ROUTES", "channels")
    tunnel = Platform(plat.tenants_dir, default_app=None, llm=FakeLLM(), operator_host="ops.localhost")
    assert tunnel.operator is None
    assert TestClient(tunnel).get("/api/operator/me", headers=OP).status_code == 404
    single = create_app(db_path=tmp_path / "ch.db", llm=FakeLLM())
    assert not [r.path for r in single.routes if "operator" in getattr(r, "path", "")]


def test_csrf_is_required_on_every_post(op):
    plat, client, creds, _ = op
    h = login(client, creds)
    no_token = {"host": OP["host"]}
    assert client.post("/api/operator/clients/alef/assistant", json={"on": False}, headers=no_token).status_code == 403
    assert client.post("/api/operator/clients/alef/commercial", json={"plan": "basic", "status": "paying"}, headers=no_token).status_code == 403
    assert client.post("/api/operator/clients", json={"slug": "jeem", "name": "جيم", "host": "jeem.example.com"}, headers=no_token).status_code == 403
    assert client.post("/api/operator/logout", headers=no_token).status_code == 403
    assert plat.apps["alef"].state.store.setting("bot_enabled", "1") == "1"
    assert client.post("/api/operator/clients/alef/assistant", json={"on": False}, headers=h).status_code == 200


def test_security_headers_and_no_inline_scripts(op):
    plat, client, creds, _ = op
    r = client.get("/", headers=OP)
    assert "script-src 'self'" in r.headers["content-security-policy"] and r.headers["x-frame-options"] == "DENY"
    web = Path(__file__).resolve().parents[1] / "web"
    assert not re.search(r"<script(?![^>]*\bsrc=)", (web / "operator.html").read_text(encoding="utf-8"))
    for f in list(web.glob("operator*")) + list(Path(fleet.__file__).parent.glob("*.py")):
        assert len(f.read_text(encoding="utf-8").splitlines()) < 300, f


def seed_patient_data(store):
    with store.tx() as c:
        c.execute("INSERT INTO patients(id, national_id, name, phone, birth_date) VALUES (1,'1234567890','سلطان الاختباري','0551234567','1990-01-01')")
        c.execute("INSERT INTO doctors(id, name, specialty, branch) VALUES (1,'د. تجربة','dental','main')")
        c.execute("INSERT INTO slots(id, doctor_id, start, booked) VALUES (1,1,'2026-12-20T10:00',1)")
        c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason, source, created_at) VALUES (1,1,'booked','ألم في الضرس الأيسر','assistant',?)", (time.time(),))
        c.execute("INSERT INTO conversations(id, created_at, seen_at, user_messages, verified_patient_id) VALUES ('a1b2c3d4e5f6',?,?,1,1)", (time.time(), time.time()))
        c.execute("INSERT INTO messages(conversation_id, at, role, text) VALUES ('a1b2c3d4e5f6',?,'user','نص سري للمراجع 0551234567')", (time.time(),))
        c.execute("INSERT INTO messages(conversation_id, at, role, text) VALUES ('a1b2c3d4e5f6',?,'assistant','أهلاً سلطان الاختباري')", (time.time(),))
        c.execute("INSERT INTO handoffs(conversation_id, created_at, reason, callback_phone) VALUES ('a1b2c3d4e5f6',?,'سلطان الاختباري يطلب','966551234567')", (time.time(),))
        c.execute("INSERT INTO calls(id, at, conversation_id, source) VALUES ('x',?,'a1b2c3d4e5f6','answered')", (time.time(),))
    ops.raise_alert(store, "code_not_sent", "1234567890 0551234567 سلطان الاختباري", webhook="")
    store.bump_usage(llm_calls=3, tokens_in=1_000_000, cached_in=0, tokens_out=100_000)


def test_no_patient_data_in_any_operator_response(op):
    plat, client, creds, _ = op
    seed_patient_data(plat.apps["alef"].state.store)
    h = login(client, creds)
    client.post("/api/operator/clients/alef/assistant", json={"on": False}, headers=h)
    got = [client.get(p, headers=OP) for p in ("/api/operator/overview", "/api/operator/alerts", "/api/operator/audit",
                                               "/api/operator/me", "/api/operator/clients/alef/go-live")]
    assert all(r.status_code == 200 for r in got)
    for r in got:
        for bit in SECRET_BITS:
            assert bit not in r.text, (bit, r.request.url)
    alef = next(c for c in got[0].json()["clients"] if c["slug"] == "alef")
    assert {k: alef["usage"][k] for k in ("conversations", "messages", "actions_by_assistant",
        "calls_answered", "open_handoffs", "open_alerts", "ai_calls")} == {"conversations": 1, "messages": 2, "actions_by_assistant": 1,
        "calls_answered": 1, "open_handoffs": 1, "open_alerts": 1, "ai_calls": 3}
    assert alef["usage"]["ai_cost_sar"] == pytest.approx(0.84, abs=0.01)
    assert alef["sector"] == "clinic" and alef["last_activity"]
    assert [a["kind"] for a in got[1].json()] == ["code_not_sent"] and got[1].json()[0]["admin_url"].endswith("alef.localhost/admin")


def test_pause_and_resume_affect_only_that_client(op):
    plat, client, creds, llm = op
    h = login(client, creds)
    assert client.post("/api/operator/clients/alef/assistant", json={"on": False}, headers=h).json()["assistant_on"] is False
    a, b = plat.apps["alef"].state.store, plat.apps["baa"].state.store
    assert a.setting("bot_enabled", "1") == "0" and b.setting("bot_enabled", "1") == "1"
    cid = client.post("/api/chat", headers=A).json()["conversation"]
    paused = client.post(f"/api/chat/{cid}/message", json={"text": "أبغى موعد"}, headers=A).json()
    assert paused["ui"].get("handoff") and not llm.calls                      # alef: staff, no model call
    llm.say("هلا")
    cid_b = client.post("/api/chat", headers=B).json()["conversation"]
    assert client.post(f"/api/chat/{cid_b}/message", json={"text": "أبغى موعد"}, headers=B).json()["reply"] == "هلا"
    with a.db() as c:
        assert c.execute("SELECT actor FROM audit WHERE event='bot_paused'").fetchone()[0] == "operator:boss"   # the client sees who
    client.post("/api/operator/clients/alef/assistant", json={"on": True}, headers=h)
    assert a.setting("bot_enabled", "1") == "1"
    assert ["assistant_paused", "assistant_resumed"] == [e for e in events(plat) if e.startswith("assistant_")]


def test_monthly_revenue_and_trial_days_math(op):
    plat, client, creds, _ = op
    plans = {p["id"]: p for p in plat.operator.state.store.plans()}
    assert {k: plans[k]["monthly_price"] for k in plans} == {"basic": 299, "professional": 599, "complex": 999, "phone": 299}
    today = now_riyadh().date()
    d = lambda n: (today + timedelta(days=n)).isoformat()   # noqa: E731
    h = login(client, creds)
    body = {"plan": "professional", "addons": ["phone"], "status": "paying", "paid_until": d(3), "notes": "يدفع تحويل"}
    assert client.post("/api/operator/clients/alef/commercial", json=body, headers=h).status_code == 200
    body = {"plan": "basic", "price": 250, "status": "trial", "trial_start": d(-9), "trial_end": d(5)}
    assert client.post("/api/operator/clients/baa/commercial", json=body, headers=h).status_code == 200
    data = client.get("/api/operator/overview", headers=OP).json()
    rows = {c["slug"]: c for c in data["clients"]}
    assert rows["alef"]["monthly"] == 898 and rows["baa"]["monthly"] == 250 and rows["baa"]["trial_days_left"] == 5
    assert (data["totals"]["mrr"], data["totals"]["trials_ending"], data["totals"]["payments_due"]) == (898, 1, 1)
    c = lambda **k: {"plan": "basic", "price": None, "addons": [], "status": "trial", "trial_end": None, "paid_until": None, **k}   # noqa: E731
    clients = [c(status="paying", paid_until=d(30)), c(status="paying", price=100, addons=["phone"]), c(trial_end=d(0)),
               c(trial_end=d(8)), c(trial_end=d(-2)), c(status="paused")]
    t = fleet.totals(clients, plans, today)
    assert (t["mrr"], t["trials_ending"], t["payments_due"], t["paying"]) == (299 + 399, 1, 1, 2)
    assert fleet.trial_days_left(clients[4], today) == -2
    assert client.post("/api/operator/clients/alef/commercial", json={"plan": "gold", "status": "paying"}, headers=h).status_code == 400
    assert client.post("/api/operator/clients/alef/commercial", json={"plan": "basic", "status": "x"}, headers=h).status_code == 400
    assert events(plat).count("commercial_saved") == 2


def test_new_client_created_through_the_operator(op):
    plat, client, creds, _ = op
    h = login(client, creds)
    r = client.post("/api/operator/clients", json={"slug": "jeem", "name": "عيادة جيم", "host": "jeem.example.com", "plan": "complex"}, headers=h)
    assert r.status_code == 200, r.text
    pw = r.json()["owner_password"]
    assert client.get("/api/config", headers={"host": "jeem.example.com"}).json()["clinic"] == "عيادة جيم"
    assert client.post("/api/staff/login", json={"username": "owner", "password": pw}, headers={"host": "jeem.localhost"}).status_code == 200
    row = plat.operator.state.store.client("jeem")
    assert (row["status"], row["plan"], row["trial_end"]) == ("trial", "complex", (now_riyadh().date() + timedelta(days=14)).isoformat())
    assert client.post("/api/operator/clients", json={"slug": "dal", "name": "دال", "host": "jeem.example.com"}, headers=h).status_code == 400
    assert client.post("/api/operator/clients", json={"slug": "jeem", "name": "نسخة", "host": "other.example.com"}, headers=h).status_code == 400
    assert pw not in str(events(plat)) and "client_created" in events(plat)


def test_go_live_only_through_the_existing_checks(op):
    plat, client, creds, _ = op
    h = login(client, creds)
    path = plat.paths["alef"][0]
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["privacy"]["notice"] = ""
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    check = client.get("/api/operator/clients/alef/go-live", headers=OP).json()
    assert check["block"] and "privacy" in check["block"][0]
    r = client.post("/api/operator/clients/alef/go-live", headers=h)
    assert r.status_code == 400 and r.json()["detail"]["block"]
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["security"]["demo_mode"] is True
    raw["privacy"]["notice"] = PRIVACY_NOTICE   # fixed: now the same checks let it through
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    r = client.post("/api/operator/clients/alef/go-live", headers=h)
    assert r.status_code == 200 and r.json()["restart_needed"]
    alef = next(c for c in client.get("/api/operator/overview", headers=OP).json()["clients"] if c["slug"] == "alef")
    assert alef["live"] and alef["restart_needed"]
    assert ["go_live_refused", "went_live"] == [e for e in events(plat) if "live" in e]
