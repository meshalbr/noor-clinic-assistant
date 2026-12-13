"""Hand-off inbox (WP5): categories, the patient's contact (kept only while the request is open), staff replies through
the patient's own channel, the bot silent while staff hold the conversation, and the phone transfer that falls back to
a call-back."""

import json
import types
from datetime import datetime

from conftest import send, start, verify_as
from test_meta_dm import deliver as dm_deliver
from test_phone import twilio
from test_staff_and_library import login, make_user
from test_whatsapp import deliver as wa_deliver
from test_whatsapp import text

WA_NUMBER_ID, WA_SECRET = "1234567890", "test-app-secret"
STRANGER_WA = "966500000001"
PAGE, META_SECRET = "PAGE1", "meta-secret"
ABDULLAH = "1012345678"
TOKEN = "twilio-test-token"


def whatsapp(app):
    w = app.state.whatsapp
    w.enabled, w.phone_number_id, w.app_secret = True, WA_NUMBER_ID, WA_SECRET
    sent = []
    w.send = sent.append
    return sent


def messenger(app):
    m = app.state.meta
    m.ids, m.app_secret = {PAGE: "messenger"}, META_SECRET
    out = []
    m.send = lambda channel, account, recipient, message: out.append((channel, account, recipient, message))
    return out


def rows(app, sql, *args):
    with app.state.store.db() as c:
        return [dict(r) for r in c.execute(sql, args)]


def dump(app, *tables):
    with app.state.store.db() as c:
        return "\n".join(str(tuple(r)) for t in tables for r in c.execute(f"SELECT * FROM {t}"))


def reception(app, client):
    make_user(app, "rec", "reception")
    return login(client, "rec")


def wa_handoff(app, client, llm, sent):
    llm.call("transfer_to_human", reason="يبي يكلم موظف").say("حولتك لموظف.")
    wa_deliver(client, STRANGER_WA, text("أبي أكلم موظف"))
    return rows(app, "SELECT * FROM handoffs")[-1]


# ------------------------------------------------------------------------------------------------ contacts
def test_web_handoff_asks_for_a_mobile_and_the_model_never_sees_it(env):
    app, client, llm = env
    cid = start(client)
    llm.call("transfer_to_human", reason="يبي موظف").say("حولتك لموظف.")
    out = send(client, cid, "أبي أكلم موظف")
    assert out["ui"]["handoff"] and out["ui"]["contact"]                       # the page shows the mobile box
    assert client.post(f"/api/chat/{cid}/contact", json={"mobile": "12345678"}).status_code == 400
    r = client.post(f"/api/chat/{cid}/contact", json={"mobile": "+966 55 111 2299"})
    assert r.status_code == 200 and r.json()["end"] == "99"
    assert rows(app, "SELECT callback_phone FROM handoffs")[0]["callback_phone"] == "0551112299"
    llm.say("أبشر.")
    send(client, cid, "شكرا")
    seen = json.dumps(llm.calls, ensure_ascii=False)
    assert "551112299" not in seen and "1112299" not in seen
    assert "551112299" not in dump(app, "conversations", "messages", "audit")
    # a verified patient with a phone on the file is not asked again
    cid2 = start(client)
    verify_as(client, llm, cid2, ABDULLAH)
    llm.call("transfer_to_human", reason="يبي موظف").say("حولتك لموظف.")
    out = send(client, cid2, "أبي أكلم موظف")
    assert out["ui"]["handoff"] and not out["ui"].get("contact")
    assert client.post(f"/api/chat/{start(client)}/contact", json={"mobile": "0551112299"}).status_code == 404   # no open request


def test_whatsapp_handoff_keeps_the_number_until_resolved(env):
    app, client, llm = env
    sent = whatsapp(app)
    h = wa_handoff(app, client, llm, sent)
    assert h["channel_address"] == STRANGER_WA and h["category"] == "human"
    hdr = reception(app, client)
    listed = client.get("/api/staff/handoffs").json()[0]
    assert listed["call"] == "0500000001" and listed["channel"] == "whatsapp" and "conversation_id" not in listed
    assert client.post(f"/api/staff/handoffs/{h['id']}/resolve", headers=hdr).json()["ok"]
    assert rows(app, "SELECT channel_address FROM handoffs")[0]["channel_address"] is None
    assert STRANGER_WA not in dump(app, "handoffs", "conversations", "channel_links", "messages", "audit")
    # an old request nobody closed: the purge deletes the number too
    with app.state.store.db() as c:
        c.execute("INSERT INTO handoffs(conversation_id, created_at, reason, channel_address) VALUES ('x', 0, 'r', ?)", (STRANGER_WA,))
    app.state.store.purge_old(30)
    assert STRANGER_WA not in dump(app, "handoffs")


# ------------------------------------------------------------------------------------------------ staff replies
def test_staff_reply_reaches_whatsapp_messenger_and_the_web_chat(env):
    app, client, llm = env
    sent, out = whatsapp(app), messenger(app)
    wa = wa_handoff(app, client, llm, sent)
    llm.call("transfer_to_human", reason="شكوى", category="complaint").say("حولتك لموظف.")
    dm_deliver(client, "page", PAGE, "u9", {"text": "عندي شكوى"})
    dm = rows(app, "SELECT * FROM handoffs WHERE category='complaint'")[0]
    assert dm["channel_address"] == f"{PAGE}|u9"
    cid = start(client)
    llm.call("transfer_to_human", reason="فاتورة", category="billing").say("حولتك لموظف.")
    send(client, cid, "عندي سؤال عن فاتورة")
    web = rows(app, "SELECT * FROM handoffs WHERE category='billing'")[0]
    hdr = reception(app, client)

    def reply(hid, msg):
        r = client.post(f"/api/staff/inbox/{hid}/reply", json={"text": msg}, headers=hdr)
        assert r.status_code == 200, r.text
        return r.json()["delivery"]

    assert reply(wa["id"], "هلا، معك نورة من الاستقبال") == "sent"
    assert sent[-1]["to"] == STRANGER_WA and "معك نورة من الاستقبال" in sent[-1]["text"]["body"]
    assert "فريق العيادة" in sent[-1]["text"]["body"]                       # the patient knows a person is writing
    assert reply(dm["id"], "نعتذر لك، وش صار؟") == "sent"
    assert out[-1][:3] == ("messenger", PAGE, "u9") and "نعتذر لك" in out[-1][3]["text"]
    assert reply(web["id"], "الفاتورة جاهزة في الاستقبال") == "web"
    got = client.get(f"/api/chat/{cid}/updates", params={"after": 0}).json()
    assert [m["text"] for m in got["messages"]] == ["الفاتورة جاهزة في الاستقبال"] and got["waiting"]
    assert client.get(f"/api/chat/{cid}/updates", params={"after": got["messages"][0]["id"]}).json()["messages"] == []
    assert client.post(f"/api/staff/inbox/{wa['id']}/reply", json={"text": "x"}).status_code == 403   # CSRF


def test_the_bot_is_silent_while_staff_hold_the_conversation(env):
    app, client, llm = env
    sent = whatsapp(app)
    h = wa_handoff(app, client, llm, sent)
    hdr = reception(app, client)
    client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "معك الاستقبال"}, headers=hdr)
    calls, n_sent = len(llm.calls), len(sent)
    wa_deliver(client, STRANGER_WA, text("أبي موعد بكرة الساعة 5"))           # nothing scripted: a model call would fail
    assert len(llm.calls) == calls and len(sent) == n_sent                    # no model call, no bot message
    thread = client.get(f"/api/staff/inbox/{h['id']}").json()["messages"]
    assert thread[-1]["role"] == "user" and "بكرة الساعة 5" in thread[-1]["text"]   # kept for staff
    # the web chat the same way
    cid = start(client)
    llm.call("transfer_to_human", reason="يبي موظف").say("حولتك لموظف.")
    send(client, cid, "أبي موظف")
    web = rows(app, "SELECT id FROM handoffs WHERE conversation_id=?", cid)[0]
    client.post(f"/api/staff/inbox/{web['id']}/reply", json={"text": "تفضل"}, headers=hdr)
    calls = len(llm.calls)
    out = send(client, cid, "أبي أحجز")
    assert out["reply"] == "" and out["ui"].get("with_staff") and len(llm.calls) == calls


def test_resolve_gives_the_conversation_back_and_deletes_the_contact(env):
    app, client, llm = env
    sent = whatsapp(app)
    h = wa_handoff(app, client, llm, sent)
    hdr = reception(app, client)
    client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "معك الاستقبال"}, headers=hdr)
    assert rows(app, "SELECT status FROM conversations")[0]["status"] == "staff"
    assert client.post(f"/api/staff/handoffs/{h['id']}/resolve", headers=hdr).json()["ok"]
    assert rows(app, "SELECT status FROM conversations")[0]["status"] == "open"
    h2 = rows(app, "SELECT * FROM handoffs")[0]
    assert h2["status"] == "resolved" and h2["channel_address"] is None and h2["callback_phone"] is None
    llm.say("حياك، وش أقدر أخدمك؟")
    wa_deliver(client, STRANGER_WA, text("شكرًا، عندي سؤال ثاني"))
    assert "حياك" in sent[-1]["text"]["body"]                                 # the assistant answers again
    assert "closed it" in json.dumps(llm.calls[-1], ensure_ascii=False)       # and knows staff handled it
    assert client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "x"}, headers=hdr).status_code == 409
    assert client.post("/api/staff/handoffs/999/resolve", headers=hdr).status_code == 404


# ------------------------------------------------------------------------------------------------ categories (G21)
def test_results_request_needs_verification_and_carries_the_patient(env):
    app, client, llm = env
    fixed = "النتائج توصلك برسالة نصية أول ما تجهز، وبيتواصل معك موظف المختبر."
    app.state.deps.cfg.raw["requests"] = {"results": {"verified": True, "reply": fixed}}
    cid = start(client)
    llm.call("transfer_to_human", reason="يسأل عن نتيجة التحليل", category="results").say("أحتاج أتحقق منك أول.")
    send(client, cid, "طلعت نتيجة التحليل؟")
    assert "verification_required" in json.dumps(llm.calls[-1], ensure_ascii=False)
    assert rows(app, "SELECT * FROM handoffs") == []
    verify_as(client, llm, cid, ABDULLAH)
    llm.call("transfer_to_human", reason="يسأل عن نتيجة التحليل", category="results").say("بشوف لك.")
    out = send(client, cid, "طلعت نتيجة التحليل؟")
    assert out["reply"] == fixed and out["ui"]["handoff"]                     # the clinic's own answer, not the model's
    h = rows(app, "SELECT * FROM handoffs")[0]
    assert h["category"] == "results" and h["patient_id"] == 1
    hdr = reception(app, client)
    listed = client.get("/api/staff/handoffs", headers=hdr).json()[0]
    assert listed["patient"] == "عبدالله محمد القحطاني" and listed["call"] == "0551234567" and listed["category_ar"]


def test_reception_sees_the_thread_and_hr_does_not(env):
    app, client, llm = env
    cid = start(client)
    llm.call("transfer_to_human", reason="شكوى").say("حولتك لموظف.")
    send(client, cid, f"عندي شكوى، رقم هويتي {ABDULLAH}")
    hid = rows(app, "SELECT id FROM handoffs")[0]["id"]
    make_user(app, "hr1", "hr")
    hr = login(client, "hr1")
    for r in (client.get(f"/api/staff/inbox/{hid}"), client.get("/api/staff/handoffs"),
              client.post(f"/api/staff/inbox/{hid}/reply", json={"text": "x"}, headers=hr)):
        assert r.status_code == 403
    hdr = reception(app, client)
    r = client.get(f"/api/staff/inbox/{hid}", headers=hdr)
    assert r.status_code == 200 and "عندي شكوى" in r.text
    assert ABDULLAH not in r.text and cid not in r.text                        # masked ID, short reference only
    ev = rows(app, "SELECT actor, conversation_id FROM audit WHERE event='viewed_conversation'")
    assert ev == [{"actor": "rec", "conversation_id": cid}]


# ------------------------------------------------------------------------------------------------ phone (G22)
def phone(app, monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", TOKEN)
    eng = app.state.phone
    eng.enabled = True
    eng.textback = lambda caller, lang: True
    eng.pc["transfer_to"] = "0112345678"
    return eng


def test_unanswered_transfer_becomes_a_call_back(env, monkeypatch):
    app, client, llm = env
    phone(app, monkeypatch)._open_now = lambda: True
    for sid, status in (("CA1", "no-answer"), ("CA2", "completed")):
        twilio(client, "/api/phone/twilio/voice", {"CallSid": sid, "From": "+966500000001" if sid == "CA1" else "+966500000002"})
        llm.call("transfer_to_human", reason="يبي موظف").say("أحولك لموظف.")
        r = twilio(client, "/api/phone/twilio/turn", {"CallSid": sid, "SpeechResult": "أبي أكلم موظف"})
        assert 'action="/api/phone/twilio/dial"' in r.text and "0112345678" in r.text
        r = twilio(client, "/api/phone/twilio/dial", {"CallSid": sid, "DialCallStatus": status})
        assert "<Hangup/>" in r.text
        if sid == "CA1":
            assert "بيتصل عليك" in r.text                                     # the call-back is said
    phones = [h["callback_phone"] for h in rows(app, "SELECT callback_phone FROM handoffs ORDER BY id")]
    assert phones == ["0500000001", None]                                    # answered: nothing to call back


def test_no_transfer_in_the_midday_break(env, monkeypatch):
    app, client, llm = env
    from assistant import hours
    from assistant.core.store import RIYADH
    phone(app, monkeypatch)
    app.state.deps.cfg.clinic["opening"] = {d: [["09:00", "12:00"], ["16:00", "21:00"]] for d in ("sat", "sun", "mon", "tue", "wed", "thu")}
    at = {"t": datetime(2026, 12, 5, 14, 0, tzinfo=RIYADH).timestamp()}   # Saturday 14:00, between the two periods
    monkeypatch.setattr(hours, "time", types.SimpleNamespace(time=lambda: at["t"]))
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CB1", "From": "+966500000001"})
    llm.call("transfer_to_human", reason="يبي موظف").say("أحولك لموظف.")
    r = twilio(client, "/api/phone/twilio/turn", {"CallSid": "CB1", "SpeechResult": "أبي أكلم موظف"})
    assert "<Dial" not in r.text and "بيتصل عليك" in r.text
    assert rows(app, "SELECT callback_phone FROM handoffs")[0]["callback_phone"] == "0500000001"
    at["t"] = datetime(2026, 12, 5, 10, 0, tzinfo=RIYADH).timestamp()        # the morning period: transferred
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CB2", "From": "+966500000003"})
    llm.call("transfer_to_human", reason="يبي موظف").say("أحولك لموظف.")
    assert "<Dial" in twilio(client, "/api/phone/twilio/turn", {"CallSid": "CB2", "SpeechResult": "أبي أكلم موظف"}).text
