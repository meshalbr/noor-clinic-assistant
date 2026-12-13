"""REVIEW-2 (docs/REVIEW-2.md) fixes: the privacy notice says what the AI provider receives (N1-2), a file with no
mobile reaches staff (N1-5), one server process serves the right clinic on the tunnel and nothing else (N1-4), a typed
mobile never reaches the model (N2-10), and the small P2 items (N2-1, N2-2, N2-3, N2-4, N2-6, N2-9, N2-11)."""

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import yaml
from fastapi.testclient import TestClient

from assistant import tenants
from assistant.api.app import create_app
from assistant.api.platform import Platform
from assistant.channels.meta_dm import _slot_title
from assistant.channels.whatsapp import _slot_row
from assistant.cli import main as cli_main
from assistant.core import config as config_mod
from assistant.core.config import PRIVACY_NOTICE, PRIVACY_NOTICE_EN, ROOT, load_config
from conftest import FakeLLM, send, start
from test_patients import DETAILS, NEW_ID, fresh_clinic, patient, tool_result, whatsapp
from test_review_identity import go_real, real_file, rows
from test_review_safety import held_web, reception
from test_whatsapp import NUMBER_ID, SECRET, STRANGER_WA, bodies, deliver, text

NO_MOBILE_ID = "1055500001"
NUMBER = "5550001"   # a WhatsApp phone_number_id for the platform tests


# ============================================================================================ N1-2 privacy notice
def test_the_privacy_notice_says_what_the_provider_receives(tmp_path):
    words = ("نص رسائلك", "اسمك", "أسماء أفراد عائلتك", "تواريخ ميلادهم", "مواعيدك", "سبب الزيارة", "خارج المملكة",
             "رقم الهوية ورمز التحقق ما يوصلونه أبداً")
    assert all(w in PRIVACY_NOTICE for w in words) and "فقط إذا فتحت ملف جديد" not in PRIVACY_NOTICE
    assert all(w in PRIVACY_NOTICE_EN for w in ("names and birth dates of the family", "appointments", "reason for the visit",
                                               "never receives your ID number or the verification code"))
    tenants.create_clinic(tmp_path / "tenants", "fresh", "عيادة جديدة", "fresh.example.com")
    assert "تواريخ ميلادهم" in load_config(tmp_path / "tenants" / "fresh" / "clinic.yaml").privacy_notice()
    agreement = ROOT / "docs" / "sales" / "trial-agreement.md"          # a business document, not in the public copy
    if agreement.exists():
        clause5 = agreement.read_text(encoding="utf-8").split("## 5.")[1].split("## 6.")[0]
        assert "رقم الهوية ولا رمز التحقق" in clause5 and "تواريخ ميلادهم" in clause5 and "سبب الزيارة" in clause5


def test_a_clinic_still_showing_the_old_default_gets_the_true_text(tmp_path):
    tenants.create_clinic(tmp_path / "tenants", "old", "عيادة قديمة", "old.example.com")
    path = tmp_path / "tenants" / "old" / "clinic.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["privacy"] = dict(config_mod._OLD_NOTICES)                       # made before the fix
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    cfg = load_config(path)
    assert "تواريخ ميلادهم" in cfg.privacy_notice() and "family members" in cfg.privacy_notice("en")
    raw["privacy"] = {"notice": "نص كتبه المالك", "notice_en": ""}         # the owner's own text is never touched
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert load_config(path).privacy_notice() == "نص كتبه المالك"


# ============================================================================================ N1-5 no mobile on the file
def ask_with_id(client, llm, nid):
    cid = start(client)
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
    return cid, send(client, cid, f"هويتي {nid}")


def test_a_file_with_no_mobile_reaches_staff_and_looks_like_any_id(env):
    app, client, llm = env
    codes = go_real(app)
    pid = real_file(app, NO_MOBILE_ID, None)
    cid, out = ask_with_id(client, llm, NO_MOBILE_ID)
    seen = tool_result(llm, "start_verification")
    other, out2 = ask_with_id(client, llm, NEW_ID)                       # an ID with no file at all
    assert out["ui"] == out2["ui"] == {"verify": {"minutes": 5}} and seen == tool_result(llm, "start_verification")
    assert "contact them" in seen["message"] and "call or visit the clinic" in seen["message"]   # a clear way on
    assert codes == {}
    h = rows(app, "SELECT * FROM handoffs WHERE conversation_id=?", cid)
    assert len(h) == 1 and h[0]["patient_id"] == pid and h[0]["reason"].startswith("ملف بدون جوال") and h[0]["category"] == "human"
    assert rows(app, "SELECT * FROM handoffs WHERE conversation_id=?", other) == []   # no request for an unknown ID
    assert rows(app, "SELECT COUNT(*) n FROM audit WHERE event='otp_no_mobile'")[0]["n"] == 1
    # «كلم موظف» (the code box says so) adds a number to call to the SAME request
    assert client.post(f"/api/chat/{cid}/quick/human").json()["ui"]["contact"] is True
    assert client.post(f"/api/chat/{cid}/contact", json={"mobile": "0533334455"}).status_code == 200
    h = rows(app, "SELECT * FROM handoffs WHERE conversation_id=?", cid)
    assert len(h) == 1 and h[0]["callback_phone"] == "0533334455" and h[0]["patient_id"] == pid


def test_on_whatsapp_staff_get_the_senders_number_and_the_patient_the_same_answer(env):
    app, client, llm = env
    go_real(app)
    sent = whatsapp(app)
    real_file(app, NO_MOBILE_ID, None)
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
    deliver(client, STRANGER_WA, text(f"هويتي {NO_MOBILE_ID}"))
    first, sent[:] = bodies(sent), []
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
    deliver(client, "966500000002", text(f"هويتي {NEW_ID}"))
    assert first == bodies(sent) and "كلم موظف" in first[-1]
    assert rows(app, "SELECT channel_address FROM handoffs")[0]["channel_address"] == STRANGER_WA


def test_registering_on_a_file_with_no_mobile_sends_no_code_and_gives_staff_the_typed_mobile(env):
    app, client, llm = env
    codes = go_real(app)
    pid = real_file(app, NO_MOBILE_ID, None)
    cid, _ = ask_with_id(client, llm, NO_MOBILE_ID)
    llm.call("register_patient", **{**DETAILS, "mobile": "[رقم الجوال]"}).say("أرسلت لك رمز.")
    send(client, cid, "ما عندي ملف، أنا سعد علي الحربي مواليد 1992-04-05 وجوالي 0501112233")
    assert codes == {}                                                    # never to a mobile typed for someone's file
    h = rows(app, "SELECT * FROM handoffs WHERE conversation_id=?", cid)
    assert len(h) == 1 and h[0]["patient_id"] == pid and h[0]["callback_phone"] == "0501112233"


def test_the_patients_page_lists_files_with_no_mobile(env):
    app, client, llm = env
    pid = real_file(app, NO_MOBILE_ID, None)
    r = client.get("/api/staff/patients?status=no_mobile", headers=reception(app, client)).json()
    assert [p["id"] for p in r["patients"]] == [pid] and r["no_mobile"] == 1   # children under a guardian are not counted


# ============================================================================================ N2-10 a typed mobile
def test_a_typed_mobile_never_reaches_the_model(env):
    app, client, llm = env
    cid = start(client)
    llm.call("transfer_to_human", reason="يبي اتصال على [رقم الجوال]").say("حولتك لموظف.")
    send(client, cid, "ابي احد يتصل علي على 055 123 4567، والا على +44 7700 900123")
    seen = json.dumps(llm.calls, ensure_ascii=False)
    assert not any(n in seen for n in ("055 123 4567", "0551234567", "7700 900123")) and "[رقم الجوال]" in seen
    h = rows(app, "SELECT callback_phone, reason FROM handoffs WHERE conversation_id=?", cid)[0]
    assert h["callback_phone"] == "0551234567"                           # the first number typed: staff call it
    llm.say("تمام.")
    send(client, cid, f"وهويتي {NEW_ID} وجوالي ٠٥٠١١١٢٢٣٣")                 # an ID and a mobile in one message
    assert "1077777777" not in json.dumps(llm.calls[-1], ensure_ascii=False)
    assert "0501112233" not in json.dumps(llm.calls[-1], ensure_ascii=False)


def test_register_patient_reads_the_kept_mobile(tmp_path):
    app, client, llm, slot = fresh_clinic(tmp_path)
    cid = start(client)
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
    send(client, cid, f"هويتي {NEW_ID}")
    llm.call("register_patient", **{**DETAILS, "mobile": "[رقم الجوال]"}).say("أرسلت لك رمز على جوالك.")
    send(client, cid, "ما عندي ملف، أنا سعد علي الحربي مواليد 1992-04-05 وجوالي 0501112233")
    assert tool_result(llm, "register_patient")["status"] == "code_sent"
    assert client.post(f"/api/chat/{cid}/verify", json={"code": app.state.codes_sent["0501112233"]}).json()["ok"]
    card = send(client, cid, "تم التحقق، أنا سعد")
    done = client.post(f"/api/chat/{cid}/actions/{card['ui']['action']['id']}", json={"accept": True}).json()
    assert done["ui"]["done"] == "register_patient" and patient(app, NEW_ID)["phone"] == "0501112233"
    assert "0501112233" not in json.dumps(llm.calls, ensure_ascii=False)


# ============================================================================================ N1-4 one server process
TUNNEL = {"host": "abc-def.trycloudflare.com", "x-forwarded-proto": "https", "cf-connecting-ip": "203.0.113.9"}


def platform(tmp_path, monkeypatch, envs: dict):
    """The demo clinic and one folder per entry of `envs` ({slug: its own .env lines}) on one platform server."""
    monkeypatch.setenv("WHATSAPP_APP_SECRET", SECRET)
    monkeypatch.setenv("OPERATOR_DB", str(tmp_path / "operator.db"))
    for slug, lines in envs.items():
        tenants.create_clinic(tmp_path / "tenants", slug, f"عيادة {slug}", f"{slug}.example.com")
        (tmp_path / "tenants" / slug / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    llm = FakeLLM()
    plat = Platform(tmp_path / "tenants", default_app=create_app(db_path=tmp_path / "d.db", llm=llm), llm=llm,
                    operator_host="ops.localhost")
    return plat, TestClient(plat)


def test_the_tunnel_address_serves_only_the_webhooks(tmp_path, monkeypatch):
    plat, client = platform(tmp_path, monkeypatch, {"alef": []})
    assert client.get("/api/config", headers={"host": "127.0.0.1"}).status_code == 200      # the laptop itself
    for host in ("abc-def.trycloudflare.com", "127.0.0.1", "localhost", "alef.localhost", "ops.localhost"):
        h = {**TUNNEL, "host": host}
        for path in ("/", "/admin", "/api/config", "/api/staff/me", "/api/operator/me", "/phone"):
            assert client.get(path, headers=h).status_code == 404, (host, path)
    assert client.get("/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=x", headers=TUNNEL).status_code == 403


def test_each_number_reaches_its_own_clinic_and_shared_keys_name_no_clinic(tmp_path, monkeypatch):
    monkeypatch.setenv("WHATSAPP_ENABLED", "1")                           # the demo's test number in the shared .env
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "999")
    monkeypatch.setenv("PHONE_ENABLED", "1")
    plat, client = platform(tmp_path, monkeypatch, {"alef": ["WHATSAPP_ENABLED=1", f"WHATSAPP_PHONE_NUMBER_ID={NUMBER}"],
                                                    "baa": ["WHATSAPP_ENABLED=1", f"WHATSAPP_PHONE_NUMBER_ID={NUMBER}"],
                                                    "jeem": []})
    jeem = plat.apps["jeem"].state
    assert not jeem.whatsapp.enabled and not jeem.phone.enabled           # never another clinic's number or line
    assert plat.apps["default"].state.whatsapp.phone_number_id == "999"
    got = []
    for slug, app in plat.apps.items():
        app.state.whatsapp.handle = lambda payload, slug=slug: got.append(slug)
    r = deliver(client, STRANGER_WA, text("هلا"), number=NUMBER)          # through the tunnel: TestClient's own host
    assert r.status_code == 200
    for _ in range(50):
        if got:
            break
        time.sleep(0.02)
    time.sleep(0.1)
    assert got in (["alef"], ["baa"])                                     # one clinic answers, never two


def test_twilio_on_the_tunnel_reaches_the_pilot_clinic(tmp_path, monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "tw-token")
    monkeypatch.setenv("CHANNELS_CLINIC", "alef")
    plat, client = platform(tmp_path, monkeypatch, {"alef": ["PHONE_ENABLED=1"]})
    params = {"CallSid": "CA77", "From": "+966500000009"}
    url = "https://abc-def.trycloudflare.com/api/phone/twilio/voice"     # what Twilio signed: the tunnel's address
    sig = base64.b64encode(hmac.new(b"tw-token", (url + "".join(k + params[k] for k in sorted(params))).encode(),
                                    hashlib.sha1).digest()).decode()
    h = {**TUNNEL, "x-twilio-signature": sig, "content-type": "application/x-www-form-urlencoded"}
    r = client.post("/api/phone/twilio/voice", content=urlencode(params), headers=h)
    assert r.status_code == 200 and "<Response>" in r.text and "CA77" in plat.apps["alef"].state.phone.calls
    assert client.post("/api/phone/twilio/voice", content=urlencode(params), headers={**h, "x-twilio-signature": "x"}).status_code == 401


# ============================================================================================ P2 items
def test_whatsapp_at_the_message_limit_starts_a_fresh_conversation_with_the_open_request(env):   # N2-1
    app, client, llm = env
    whatsapp(app)
    llm.call("transfer_to_human", reason="يبي موظف").say("حولتك لموظف.")
    deliver(client, STRANGER_WA, text("ابي موظف"))
    old = rows(app, "SELECT id FROM conversations WHERE channel='whatsapp'")[0]["id"]
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET user_messages=999 WHERE id=?", (old,))
    sent = whatsapp(app)
    llm.say("حياك، الموظف بيتواصل معك.")
    deliver(client, STRANGER_WA, text("متى يكلموني؟"))
    assert "محادثة جديدة" not in " ".join(bodies(sent)) and "حياك" in bodies(sent)[-1]
    new = rows(app, "SELECT conversation_id FROM handoffs WHERE status='open'")[0]["conversation_id"]
    assert new != old and rows(app, "SELECT user_messages FROM conversations WHERE id=?", new)[0]["user_messages"] == 1


def test_a_web_reply_after_the_page_closed_is_not_reported_as_shown(env):   # N2-2
    app, client, llm = env
    cid = start(client)
    client.post(f"/api/chat/{cid}/quick/human")
    hid = rows(app, "SELECT id FROM handoffs WHERE conversation_id=?", cid)[0]["id"]
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET seen_at=?, web_polled_at=NULL WHERE id=?", (time.time() - 600, cid))
    hdr = reception(app, client)
    assert client.post(f"/api/staff/inbox/{hid}/reply", json={"text": "اتصلنا عليك"}, headers=hdr).json()["delivery"] == "web_closed"
    assert rows(app, "SELECT status FROM conversations WHERE id=?", cid)[0]["status"] == "open"   # not held by staff
    client.get(f"/api/chat/{cid}/updates")                                # the page is open again: it asks
    assert client.post(f"/api/staff/inbox/{hid}/reply", json={"text": "تفضل"}, headers=hdr).json()["delivery"] == "web"


def test_reception_links_a_relative_by_the_guardians_id(env):   # N2-3
    app, client, llm = env
    hdr = reception(app, client)
    r = client.post("/api/staff/patients/3/link", json={"guardian_national_id": "1098765432", "relation": "spouse"}, headers=hdr)
    assert r.status_code == 200 and rows(app, "SELECT guardian_id FROM patients WHERE id=3")[0]["guardian_id"] == 2
    assert client.get("/api/staff/patients/3", headers=hdr).json()["guardian_national_id"] == "1098765432"
    bad = client.post("/api/staff/patients/3/link", json={"guardian_national_id": "1000000000"}, headers=hdr)
    assert bad.status_code == 400 and rows(app, "SELECT guardian_id FROM patients WHERE id=3")[0]["guardian_id"] == 2


def test_cli_commands_take_the_clinic(tmp_path, monkeypatch, capsys):   # N2-4, N2-9
    monkeypatch.setattr(tenants, "TENANTS", tmp_path / "tenants")
    tenants.create_clinic(tmp_path / "tenants", "fresh", "عيادة جديدة", "fresh.example.com")
    assert "reception" in load_config(tmp_path / "tenants" / "fresh" / "clinic.yaml").security["staff_2fa_roles"]
    monkeypatch.setenv("NEW_USER_PASSWORD", "Rec-Pass-2026-long!")
    assert cli_main(["add-user", "rec2", "reception", "fresh"]) == 0
    db = tmp_path / "tenants" / "fresh" / "data" / "clinic.db"
    from assistant.core.store import Store
    with Store(db).db() as c:
        assert c.execute("SELECT role FROM admins WHERE username='rec2'").fetchone()["role"] == "reception"
    csv = tmp_path / "p.csv"
    csv.write_text("national_id,name,phone,birth_date\n1044400001,سالم علي,0544400001,1990-01-01\n", encoding="utf-8")
    assert cli_main(["import-patients", str(csv), "fresh"]) == 2          # that clinic is still in demo mode
    assert "أوقف وضع التجربة" in capsys.readouterr().out


def test_slot_titles_put_the_day_first():   # N2-6
    s = {"slot_id": 1, "day": "السبت 2026-12-05 الساعة 09:00", "doctor": "د. سارة الغامدي", "branch": "الراكة"}
    assert _slot_row(s)["title"] == "09:00 السبت 05/12" and _slot_title(s) == "09:00 05/12 سارة"


def test_quick_buttons_stay_quiet_while_staff_hold_the_chat(env):   # N2-11
    app, client, llm = env
    cid = held_web(app, client, llm)
    out = client.post(f"/api/chat/{cid}/quick/hours").json()
    assert out["reply"] == "" and out["ui"].get("with_staff")
    assert rows(app, "SELECT patient_wrote_at FROM handoffs WHERE conversation_id=?", cid)[0]["patient_wrote_at"]
