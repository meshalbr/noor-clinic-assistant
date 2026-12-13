"""Many clinics on one server (api/platform.py): every request reaches only its own clinic; nothing crosses over."""

import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from assistant.api.platform import Platform
from assistant.tenants import create_clinic
from conftest import FakeLLM

A, B = {"host": "alef.localhost"}, {"host": "baa.localhost"}


@pytest.fixture()
def two(tmp_path, monkeypatch):
    tenants = tmp_path / "tenants"
    pw_a = create_clinic(tenants, "alef", "عيادة ألف", "alef.example.com")
    pw_b = create_clinic(tenants, "baa", "عيادة باء", "baa.example.com")
    llm = FakeLLM()
    plat = Platform(tenants, default_app=None, llm=llm)
    return plat, TestClient(plat), llm, pw_a, pw_b


def login(client, host, pw):
    return client.post("/api/staff/login", json={"username": "owner", "password": pw}, headers=host)


def test_each_address_reaches_only_its_own_clinic(two):
    plat, client, llm, pw_a, pw_b = two
    assert client.get("/api/config", headers=A).json()["clinic"] == "عيادة ألف"
    assert client.get("/api/config", headers=B).json()["clinic"] == "عيادة باء"
    assert client.get("/api/config", headers={"host": "alef.example.com"}).json()["clinic"] == "عيادة ألف"
    assert client.get("/api/config", headers={"host": "unknown.example.com"}).status_code == 404


def test_clinics_have_separate_databases_and_staff(two):
    plat, client, llm, pw_a, pw_b = two
    assert plat.apps["alef"].state.store.path != plat.apps["baa"].state.store.path
    assert login(client, A, pw_a).status_code == 200
    assert login(client, B, pw_a).status_code == 401                 # A's owner password means nothing at B
    client.cookies.clear()
    assert login(client, B, pw_b).status_code == 200
    me_b = client.get("/api/staff/me", headers=B)
    assert me_b.status_code == 200
    assert client.get("/api/staff/me", headers=A).status_code == 401  # B's session cookie is not a session at A


def test_a_conversation_of_one_clinic_does_not_exist_at_another(two):
    plat, client, llm, pw_a, pw_b = two
    cid = client.post("/api/chat", headers=A).json()["conversation"]
    llm.say("هلا")
    assert client.post(f"/api/chat/{cid}/message", json={"text": "هلا"}, headers=A).status_code == 200
    assert client.post(f"/api/chat/{cid}/message", json={"text": "هلا"}, headers=B).status_code == 404


def test_documents_of_one_clinic_never_reach_another(two):
    plat, client, llm, pw_a, pw_b = two
    plat.apps["alef"].state.library.add("salaries.txt", "رواتب عيادة ألف: الموظف 9000 ريال\n".encode() * 3, "رواتب ألف", "hr", "t")
    plat.apps["alef"].state.library.add("parking.txt", "مواقف عيادة ألف مجانية للمراجعين\n".encode() * 3, "مواقف ألف", "public", "t")
    assert plat.apps["baa"].state.library.list() == []
    assert not plat.apps["baa"].state.library.search("مواقف ألف", {"public", "staff", "hr", "management"})


def test_one_meta_app_routes_each_whatsapp_message_to_the_clinic_that_owns_the_number(two, monkeypatch):
    plat, client, llm, pw_a, pw_b = two
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "platform-secret")
    got = {"alef": [], "baa": []}
    for slug, number in (("alef", "111"), ("baa", "222")):
        wa = plat.apps[slug].state.whatsapp
        wa.enabled, wa.phone_number_id = True, number
        wa.send = got[slug].append
    llm.say("هلا والله")
    body = json.dumps({"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "222"}, "messages": [
        {"from": "966500000001", "id": "wamid.x1", "type": "text", "text": {"body": "السلام عليكم"}}]}}]}]}).encode()
    sig = "sha256=" + hmac.new(b"platform-secret", body, hashlib.sha256).hexdigest()
    r = client.post("/api/whatsapp/webhook", content=body, headers={"host": "platform.example.com", "x-hub-signature-256": sig})
    assert r.status_code == 200
    for _ in range(50):
        if got["baa"]:
            break
        time.sleep(0.05)
    assert got["baa"] and got["alef"] == []                           # clinic B's number -> only clinic B answered
    bad = client.post("/api/whatsapp/webhook", content=body, headers={"host": "platform.example.com", "x-hub-signature-256": "sha256=00"})
    assert bad.status_code == 401


def test_two_clinics_cannot_claim_the_same_address(tmp_path):
    tenants = tmp_path / "tenants"
    create_clinic(tenants, "alef", "ألف", "same.example.com")
    create_clinic(tenants, "baa", "باء", "same.example.com")
    with pytest.raises(ValueError):
        Platform(tenants, default_app=None, llm=FakeLLM())


def test_new_clinic_starts_without_fake_patients_and_with_a_strong_owner_password(two):
    plat, client, llm, pw_a, pw_b = two
    with plat.apps["alef"].state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 0
    assert len(pw_a) >= 16 and pw_a != pw_b
