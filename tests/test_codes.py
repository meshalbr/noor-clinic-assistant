"""One-time codes go to the phone ON THE FILE: WhatsApp first, SMS only as a backup, never to made-up demo numbers."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.channels.codes import CodeDelivery
from conftest import FakeLLM, send, start

ME = "0500000009"           # the owner's test phone
TEST_ID = "1999999999"      # demo file with that phone
SEED_ID = "1012345678"      # seed patient, made-up phone 0551234567


@pytest.fixture()
def both(tmp_path, monkeypatch):
    for k, v in {"SMS_PROVIDER": "taqnyat", "SMS_SENDER": "AlWaha", "TAQNYAT_TOKEN": "t", "CODE_TEST_NUMBERS": ME}.items():
        monkeypatch.setenv(k, v)
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "c.db", llm=llm)
    wa, sms = app.state.whatsapp, app.state.sms
    wa_out, sms_out = [], []
    wa.code_template, wa.wa["template_language"] = "clinic_code", "ar"
    wa.send = lambda payload: wa_out.append(payload)
    sms.http = httpx.Client(transport=httpx.MockTransport(lambda r: (sms_out.append(r), httpx.Response(201, json={}))[1]))
    app.state.bot.code_sender = CodeDelivery(True, [("whatsapp", wa.send_code), ("sms", sms.send_code)], {"966500000009"})
    return app, TestClient(app), llm, wa_out, sms_out


def ask(client, llm, nid):
    cid = start(client)
    llm.call("start_verification", national_id=nid).say("إذا الرقم مسجل وصلك رمز.")
    return send(client, cid, f"هويتي {nid}، ورقمي 0599999999 أرسله هنا")   # a typed number is never used


def test_code_goes_by_whatsapp_to_the_phone_on_file_not_by_sms(both):
    app, client, llm, wa_out, sms_out = both
    out = ask(client, llm, TEST_ID)
    assert len(wa_out) == 1 and sms_out == []
    t = wa_out[0]
    assert t["type"] == "template" and t["template"]["name"] == "clinic_code" and t["to"] == "966500000009"   # the file's phone
    assert "demo_code" not in out["ui"]["verify"]


def test_sms_is_only_the_backup_when_whatsapp_fails(both):
    app, client, llm, wa_out, sms_out = both
    app.state.whatsapp.send = lambda payload: False          # e.g. the number has no WhatsApp
    ask(client, llm, TEST_ID)
    assert len(sms_out) == 1
    body = json.loads(sms_out[0].content)
    assert body["recipients"] == ["966500000009"] and "رمز التحقق" in body["body"] and "لا تشاركه" in body["body"]


def test_demo_never_messages_made_up_numbers_on_any_channel(both):
    """Found in review: the WhatsApp code sender had no demo guard (SMS had one)."""
    app, client, llm, wa_out, sms_out = both
    out = ask(client, llm, SEED_ID)
    assert wa_out == [] and sms_out == [] and out["ui"]["verify"]["demo_code"]
