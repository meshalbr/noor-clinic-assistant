"""Staff two-step login (api/totp.py + api/staff.py): password + authenticator code; recovery codes; enforced roles."""

import base64
import re
import time

import pytest
from fastapi.testclient import TestClient

from assistant.api import totp
from assistant.api.app import create_app
from assistant.core.config import ROOT
from conftest import FakeLLM
from test_staff_and_library import PASSWORD, make_user


def test_codes_match_the_rfc_6238_test_vectors():
    s = base64.b32encode(b"12345678901234567890").decode()
    assert [totp.code_at(s, t // 30, 8) for t in (59, 1111111109, 2000000000)] == ["94287082", "07081804", "69279037"]


@pytest.fixture()
def strict(tmp_path):
    cfg = re.sub(r"staff_2fa_roles: \[[^\]]*\]", 'staff_2fa_roles: ["owner", "manager", "hr"]', (ROOT / "config" / "clinic.yaml").read_text(encoding="utf-8"))
    path = tmp_path / "clinic.yaml"
    path.write_text(cfg, encoding="utf-8")
    app = create_app(config_path=str(path), db_path=tmp_path / "t.db", llm=FakeLLM())
    return app, TestClient(app)


def password_login(client, user):
    r = client.post("/api/staff/login", json={"username": user, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()


def enroll(client, user):
    """Log in, set up two-step login, return (secret, recovery codes)."""
    r = password_login(client, user)
    h = {"x-csrf-token": r["csrf"]}
    assert client.get("/api/staff/overview").status_code == 403                 # must set it up first
    me = client.get("/api/staff/me").json()
    assert me["needs_2fa_setup"]
    secret = client.post("/api/staff/2fa/start", headers=h).json()["secret"]
    done = client.post("/api/staff/2fa/confirm", json={"code": totp.code_at(secret, int(time.time() // 30))}, headers=h).json()
    assert len(done["recovery"]) == 8
    assert client.get("/api/staff/overview").status_code == 200
    client.post("/api/staff/logout", headers=h)
    client.cookies.clear()
    return secret, done["recovery"]


def test_owner_must_set_it_up_then_the_password_alone_is_not_enough(strict):
    app, client = strict
    make_user(app, "boss", "owner")
    secret, _ = enroll(client, "boss")
    r = password_login(client, "boss")
    assert r.get("need_2fa") and "csrf" not in r
    assert client.get("/api/staff/me").status_code == 401                       # no session from the password alone
    bad = client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": "000000"})
    assert bad.status_code == 401
    # the code of the step after the one used at setup (a code can never be used twice)
    nxt = totp.code_at(secret, int(time.time() // 30) + 1)
    ok = client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": nxt})
    assert ok.status_code == 200 and client.get("/api/staff/me").status_code == 200


def test_a_code_cannot_be_used_twice(strict):
    app, client = strict
    make_user(app, "boss", "owner")
    secret, _ = enroll(client, "boss")
    used_at_setup = totp.code_at(secret, int(time.time() // 30))
    r = password_login(client, "boss")
    assert client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": used_at_setup}).status_code == 401


def test_a_recovery_code_works_once(strict):
    app, client = strict
    make_user(app, "boss", "owner")
    secret, rec = enroll(client, "boss")
    r = password_login(client, "boss")
    assert client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": rec[0]}).status_code == 200
    client.cookies.clear()
    r = password_login(client, "boss")
    assert client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": rec[0]}).status_code == 401


def test_wrong_codes_lock_the_account(strict):
    app, client = strict
    make_user(app, "boss", "owner")
    enroll(client, "boss")
    for _ in range(3):
        r = password_login(client, "boss")
        for _ in range(2):
            client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": "111111"})
    r = client.post("/api/staff/login", json={"username": "boss", "password": PASSWORD})
    assert r.status_code == 429                                                  # 5 wrong codes = locked like 5 wrong passwords


def test_reception_is_not_forced_and_owner_can_reset_a_lost_phone(strict):
    app, client = strict
    make_user(app, "front", "reception")
    r = password_login(client, "front")
    assert "csrf" in r and client.get("/api/staff/appointments").status_code == 200   # not a required role
    client.cookies.clear()
    make_user(app, "mgr", "manager")
    enroll(client, "mgr")
    make_user(app, "boss", "owner")
    secret, _ = enroll(client, "boss")
    r = password_login(client, "boss")
    s = client.post("/api/staff/login/2fa", json={"ticket": r["ticket"], "code": totp.code_at(secret, int(time.time() // 30) + 1)}).json()
    assert client.post("/api/staff/users/mgr/reset-2fa", headers={"x-csrf-token": s["csrf"]}).status_code == 200
    client.cookies.clear()
    r = password_login(client, "mgr")
    assert "csrf" in r and client.get("/api/staff/me").json()["needs_2fa_setup"]  # must set it up again on the new phone
