"""SMS codes (assistant/channels/sms.py) with a fake provider: request shapes, demo safety, real-mode failure."""

import json
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.channels.sms import Sms
from conftest import FakeLLM, send, start

ME = "0500000009"            # the owner's own test phone (SMS_TEST_NUMBERS)
TEST_ID = "1999999999"       # demo file created with that phone
SEED_ID = "1012345678"       # a seed patient with a made-up phone: must never get an SMS


@pytest.fixture()
def sms_env(tmp_path, monkeypatch):
    for k, v in {"SMS_PROVIDER": "taqnyat", "SMS_SENDER": "AlWaha", "TAQNYAT_TOKEN": "tok-123", "SMS_TEST_NUMBERS": ME}.items():
        monkeypatch.setenv(k, v)
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "s.db", llm=llm)
    sent = []

    def provider(req: httpx.Request):
        sent.append(req)
        return httpx.Response(201, json={"statusCode": 201, "messageId": "1"})
    app.state.sms.http = httpx.Client(transport=httpx.MockTransport(provider))
    return app, TestClient(app), llm, sent


def ask_code(client, llm, national_id):
    cid = start(client)
    llm.call("start_verification", national_id=national_id).say("إذا الرقم مسجل وصلك رمز، اكتبه في المربع.")
    return cid, send(client, cid, f"رقم هويتي {national_id}")


def test_taqnyat_gets_the_documented_request(sms_env):
    app, client, llm, sent = sms_env
    cid, out = ask_code(client, llm, TEST_ID)
    assert len(sent) == 1
    req = sent[0]
    assert str(req.url) == "https://api.taqnyat.sa/v1/messages" and req.headers["authorization"] == "Bearer tok-123"
    body = json.loads(req.content)
    assert body["recipients"] == ["966500000009"] and body["sender"] == "AlWaha" and "رمز التحقق" in body["body"]
    assert "demo_code" not in out["ui"]["verify"]                     # it really went by SMS: not shown on screen


def test_the_code_from_the_sms_verifies_and_the_model_never_sees_it(sms_env):
    app, client, llm, sent = sms_env
    cid, out = ask_code(client, llm, TEST_ID)
    code = "".join(ch for ch in json.loads(sent[0].content)["body"].split(":")[1] if ch.isdigit())[:6]
    assert client.post(f"/api/chat/{cid}/verify", json={"code": code}).json()["ok"]
    assert code not in json.dumps(llm.calls, ensure_ascii=False)


def test_made_up_demo_numbers_never_get_an_sms(sms_env):
    """The seed patients' phones are invented and may belong to real people."""
    app, client, llm, sent = sms_env
    cid, out = ask_code(client, llm, SEED_ID)
    assert sent == [] and out["ui"]["verify"]["demo_code"]          # demo shows it on screen as before


def test_real_mode_failure_is_handed_to_staff_without_revealing_the_id(sms_env):
    app, client, llm, sent = sms_env
    app.state.bot.sec["demo_mode"] = False
    app.state.sms.demo = False
    app.state.codes.demo = False
    app.state.sms.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    cid, out = ask_code(client, llm, SEED_ID)
    assert "demo_code" not in out["ui"]["verify"]
    tool_said = [m for m in llm.calls[-1] if m.get("role") == "tool"][-1]["content"]
    assert "code_sent_if_registered" in tool_said                    # same answer as for an unknown ID
    with app.state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM audit WHERE event='otp_send_failed'").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM handoffs WHERE conversation_id=?", (cid,)).fetchone()[0] == 1


def test_unifonic_and_twilio_requests(sms_env, monkeypatch):
    app, client, llm, sent = sms_env
    cfg = app.state.deps.cfg
    seen = []
    transport = httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, json={"success": "true"}) if "unifonic" in str(r.url)
                                               else httpx.Response(201, json={"sid": "SM1"}))[1])
    monkeypatch.setenv("SMS_PROVIDER", "unifonic"); monkeypatch.setenv("UNIFONIC_APPSID", "app-1")
    u = Sms(cfg, transport=transport)
    assert u.send(ME, "تجربة")
    form = parse_qs(seen[-1].content.decode())
    assert str(seen[-1].url) == "https://el.cloud.unifonic.com/rest/SMS/messages"
    assert form["AppSid"] == ["app-1"] and form["Recipient"] == ["966500000009"] and form["SenderID"] == ["AlWaha"]
    monkeypatch.setenv("SMS_PROVIDER", "twilio"); monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1"); monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    t = Sms(cfg, transport=transport)
    assert t.send(ME, "تجربة")
    form = parse_qs(seen[-1].content.decode())
    assert str(seen[-1].url).endswith("/Accounts/AC1/Messages.json") and form["To"] == ["+966500000009"]
    assert seen[-1].headers["authorization"].startswith("Basic ")


def test_provider_refusal_is_not_counted_as_sent(sms_env, monkeypatch):
    app, client, llm, sent = sms_env
    cfg = app.state.deps.cfg
    s = Sms(cfg, transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"message": "bad token"})))
    assert s.send_code(ME, "123456") is False
