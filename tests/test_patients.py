"""WP3: patient files from a CSV, new patients opening a file from the chat, reception's patients page, privacy line."""

import json
from datetime import timedelta

import pytest
import yaml
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.cli import main as cli_main
from assistant.core.config import ROOT
from assistant.core.store import now_riyadh
from assistant.tenants import create_clinic, go_live
from conftest import FakeLLM, send, start
from test_staff_and_library import login, make_user
from test_whatsapp import NUMBER_ID, SECRET, bodies, deliver, text

NEW_ID = "1077777777"            # no file anywhere
ABDULLAH, ABDULLAH_PHONE = "1012345678", "0551234567"   # demo patient 1
DETAILS = dict(full_name="سعد علي الحربي", birth_date="1992-04-05", gender="male", mobile="0501112233")


def tool_result(llm, name):
    for msgs in reversed(llm.calls):
        for m in reversed(msgs):
            if m["role"] == "tool" and m.get("name") == name:
                return json.loads(m["content"])
    raise AssertionError(f"no result for {name}")


def patient(app, national_id):
    with app.state.store.db() as c:
        r = c.execute("SELECT * FROM patients WHERE national_id=?", (national_id,)).fetchone()
    return dict(r) if r else None


def fresh_clinic(tmp_path, mode="self"):
    """A clinic made with new-clinic (no patients), registration.mode set, gone live (a new clinic starts in demo
    mode, where no real patient may register: REVIEW-1 P0-3), one doctor with one free slot. The codes the clinic
    sends are kept in app.state.codes_sent {phone: code}."""
    create_clinic(tmp_path / "tenants", "fresh", "عيادة جديدة", "fresh.example.com")
    path = tmp_path / "tenants" / "fresh" / "clinic.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["registration"]["mode"] = mode
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    go_live(path, path.parent / "data" / "clinic.db")
    llm = FakeLLM()
    app = create_app(config_path=str(path), db_path=path.parent / "data" / "clinic.db", llm=llm)
    app.state.codes_sent = {}
    app.state.bot.code_sender = lambda phone, code: app.state.codes_sent.__setitem__(phone, code) or True
    start_at = (now_riyadh() + timedelta(days=3)).strftime("%Y-%m-%d 10:00")
    with app.state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 0
        doc = c.execute("INSERT INTO doctors(name, specialty, branch) VALUES ('د. سلمى', 'family_medicine', 'main')").lastrowid
        slot = c.execute("INSERT INTO slots(doctor_id, start) VALUES (?,?)", (doc, start_at)).lastrowid
    return app, TestClient(app), llm, slot


def whatsapp(app):
    w = app.state.whatsapp
    w.enabled, w.phone_number_id, w.app_secret, w.verify_token = True, NUMBER_ID, SECRET, "t"
    sent = []
    w.send = sent.append
    return sent


CSV = """national_id,name,phone,birth_date,gender,guardian_national_id,relation
1155555555,ليان سعد العمري,,2018-03-01,أنثى,1044444444,child
1044444444,سعد محمد العمري,0541234567,1985-02-10,ذكر,,
2077777777,Ahmed Khan,+923001234567,15/06/1990,male,,
B7654321,Maria Santos,0567654321,1993-09-09,female,,
1012345678,شخص يكرر ملف,0500000000,1990-01-01,ذكر,,
12345,رقم ناقص,0500000001,1990-01-01,ذكر,,
1066666666,تاريخ خطأ,0500000002,1990-13-01,ذكر,,
1188888888,طفل بلا ولي,,2019-01-01,ذكر,1000000000,child
"""


def test_csv_import_creates_patients_and_reports_bad_rows(env, tmp_path, monkeypatch):
    app, client, llm = env
    f = tmp_path / "old-system.csv"
    f.write_text(CSV, encoding="utf-8-sig")
    monkeypatch.setenv("CLINIC_DB", str(tmp_path / "t.db"))            # the same database as the app
    # real files only outside demo mode (REVIEW-1 P0-3): the app and the CLI's settings file both gone live
    real = tmp_path / "clinic.yaml"
    real.write_text((ROOT / "config" / "clinic.yaml").read_text(encoding="utf-8").replace("demo_mode: true", "demo_mode: false"),
                    encoding="utf-8")
    monkeypatch.setenv("CLINIC_CONFIG", str(real))
    app.state.bot.sec["demo_mode"] = False
    codes = {}
    app.state.bot.code_sender = lambda phone, code: codes.__setitem__(phone, code) or True
    assert cli_main(["import-patients", str(f)]) == 1                   # 1 = some rows were not added
    child, father = patient(app, "1155555555"), patient(app, "1044444444")
    assert child["guardian_id"] == father["id"] and child["relation"] == "child" and child["phone"] is None
    assert father["phone"] == "0541234567" and father["phone_hash"] and father["gender"] == "male"
    assert patient(app, "2077777777")["id_type"] == "iqama" and patient(app, "2077777777")["birth_date"] == "1990-06-15"
    assert patient(app, "B7654321")["id_type"] == "passport"           # the letters are kept
    assert patient(app, ABDULLAH)["name"] == "عبدالله محمد القحطاني"     # an existing file is never changed
    # the same file through the dashboard: every bad row reported with its line, nothing added twice
    make_user(app, "rec", "reception")
    h = login(client, "rec")
    r = client.post("/api/staff/patients/import", headers=h, files={"file": ("p.csv", CSV.encode("utf-8"), "text/csv")}).json()
    assert r["created"] == 0 and [e["line"] for e in r["errors"]] == [2, 3, 4, 5, 6, 7, 8, 9]
    first = {e["line"]: e["error"] for e in json.loads(json.dumps(r["errors"]))}
    assert "له ملف" in first[6] and "غير صحيح" in first[7] and "تاريخ" in first[8] and "ولي الأمر" in first[9]
    # an imported patient verifies with a code to the phone that came from the old system
    cid = start(client)
    llm.call("start_verification", national_id="[رقم الهوية]").say("أرسلت لك رمز، اكتبه في المربع.")
    assert "demo_code" not in send(client, cid, "رقم هويتي 1044444444")["ui"]["verify"]
    assert client.post(f"/api/chat/{cid}/verify", json={"code": codes["0541234567"]}).json()["ok"]
    with app.state.store.db() as c:
        assert json.loads(c.execute("SELECT allowed_ids FROM conversations WHERE id=?", (cid,)).fetchone()[0]) == [father["id"], child["id"]]


@pytest.mark.parametrize("channel", ["web", "whatsapp"])
def test_new_patient_registers_books_and_is_verified(tmp_path, channel):
    """A fresh clinic with no patients: a new patient opens a file and books, the model never seeing the ID."""
    mode = "self" if channel == "web" else "staff"     # staff: the file waits for reception, booking already works
    app, client, llm, slot = fresh_clinic(tmp_path, mode=mode)
    if channel == "web":
        cid = start(client)
        llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
        assert "verify" in send(client, cid, f"هويتي {NEW_ID}")["ui"]
        llm.call("register_patient", **DETAILS).say("أرسلت لك رمز على جوالك، اكتبه في المربع.")
        out = send(client, cid, "ما عندي ملف، أنا سعد علي الحربي مواليد 1992-04-05 وجوالي 0501112233")
        assert tool_result(llm, "register_patient")["status"] == "code_sent" and "phone_end" not in out["ui"]["verify"]
        assert patient(app, NEW_ID) is None                               # nothing opens before the code and Confirm
        assert "demo_code" not in out["ui"]["verify"]                     # a real clinic: the code went to the mobile
        r = client.post(f"/api/chat/{cid}/verify", json={"code": app.state.codes_sent["0501112233"]}).json()
        assert r == {"ok": True, "first_name": "سعد"}
        calls = len(llm.calls)
        card = send(client, cid, "تم التحقق، أنا سعد")                      # what the page sends after the code
        assert len(llm.calls) == calls and "«تأكيد»" in card["reply"] and "ينتهي بـ 7777" in card["ui"]["action"]["summary"]
        done = client.post(f"/api/chat/{cid}/actions/{card['ui']['action']['id']}", json={"accept": True}).json()
        assert done["ui"]["done"] == "register_patient" and done["reply"].startswith("تم فتح ملفك ✅")
    else:
        sent = whatsapp(app)
        me = "966501112233"                                               # writes from the mobile they give
        llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
        deliver(client, me, text(f"هويتي {NEW_ID}"))
        llm.call("register_patient", **DETAILS).say("أرسلت لك رمز على جوالك، اكتبه هنا.")
        deliver(client, me, text("ما عندي ملف، أنا سعد علي الحربي مواليد 1992-04-05 وجوالي 0501112233"))
        # being the sender is no shortcut (it was one only for IDs with no file, REVIEW-1 P1-7): the code, as on the web
        assert not [m for m in sent if m.get("type") == "interactive"]
        deliver(client, me, text(app.state.codes_sent["0501112233"]))
        yes = next(m for m in sent if m.get("type") == "interactive")["interactive"]["action"]["buttons"][0]["reply"]
        deliver(client, me, {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": yes}})
        assert bodies(sent)[-1].startswith("تم فتح ملفك ✅") and bodies(sent)[-1].count("✅") == 1 and "أحضر هويتك" in bodies(sent)[-1]
        with app.state.store.db() as c:
            cid = c.execute("SELECT id FROM conversations WHERE channel='whatsapp'").fetchone()[0]
    new = patient(app, NEW_ID)
    assert new["status"] == ("active" if mode == "self" else "pending") and new["phone"] == "0501112233" and new["gender"] == "male" and new["id_type"] == "national"
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations WHERE id=?", (cid,)).fetchone()[0] == new["id"]
        assert c.execute("SELECT COUNT(*) FROM audit WHERE event='patient_registered'").fetchone()[0] == 1
    llm.call("book_appointment", patient_id=new["id"], slot_id=slot, reason="فحص عام").say("جهزت الطلب، اضغط تأكيد.")
    if channel == "web":
        aid = send(client, cid, "احجز لي الموعد")["ui"]["action"]["id"]
        assert client.post(f"/api/chat/{cid}/actions/{aid}", json={"accept": True}).json()["reply"].startswith("تم حجز موعدك")
    else:
        deliver(client, me, text("احجز لي الموعد"))
        yes = [m for m in sent if m.get("type") == "interactive"][-1]["interactive"]["action"]["buttons"][0]["reply"]
        deliver(client, me, {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": yes}})
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 1
    assert NEW_ID not in json.dumps(llm.calls, ensure_ascii=False)


def test_registration_off_hands_to_staff(env):
    app, client, llm = env
    app.state.bot.config.raw["registration"]["mode"] = "off"
    cid = start(client)
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
    send(client, cid, f"هويتي {NEW_ID}")
    llm.call("register_patient", **DETAILS).say("حولت طلبك للاستقبال وبيتواصلون معك.")
    out = send(client, cid, "أنا جديد أبي أفتح ملف")
    assert tool_result(llm, "register_patient")["status"] == "transferred" and out["ui"].get("handoff")
    assert patient(app, NEW_ID) is None and "verify" not in out["ui"]
    with app.state.store.db() as c:
        assert "مراجع جديد" in c.execute("SELECT reason FROM handoffs WHERE conversation_id=?", (cid,)).fetchone()[0]


def test_existing_id_cannot_be_registered_again_and_the_answer_is_the_same(env):
    """Someone types another person's ID and their own mobile. Real mode: the code goes to the phone ON THE FILE,
    the answer and the box are the same as for a new ID, no file is made and the existing one is unchanged."""
    app, client, llm = env
    bot = app.state.bot
    bot.sec["demo_mode"] = False
    codes = []
    bot.code_sender = lambda phone, code: codes.append(phone) or True
    seen = []
    for nid in (NEW_ID, ABDULLAH):
        cid = start(client)
        llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
        send(client, cid, f"هويتي {nid}")
        llm.call("register_patient", **{**DETAILS, "mobile": "0500000077"}).say("أرسلت لك رمز، اكتبه في المربع.")
        out = send(client, cid, "أنا جديد")
        seen.append((tool_result(llm, "register_patient"), out["ui"], out["reply"]))
    assert seen[0] == seen[1]
    assert codes == ["0500000077", ABDULLAH_PHONE, ABDULLAH_PHONE]      # new: the mobile given; existing: only the file's phone
    assert patient(app, NEW_ID) is None and patient(app, ABDULLAH)["phone"] == ABDULLAH_PHONE
    # on WhatsApp the attacker's own number as "their" mobile is no shortcut (REVIEW-1 P1-7: the card showed only for
    # an ID with no file): the code goes to the phone on the file, no card, and a staff request they never see
    sent = whatsapp(app)
    codes.clear()
    attacker = "966500000077"
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
    deliver(client, attacker, text(f"هويتي {ABDULLAH}"))
    llm.call("register_patient", **{**DETAILS, "mobile": "0500000077"}).say("أرسلت لك رمز، اكتبه هنا.")
    deliver(client, attacker, text("أنا جديد"))
    assert not [m for m in sent if m.get("type") == "interactive"] and codes == [ABDULLAH_PHONE, ABDULLAH_PHONE]
    with app.state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM patients WHERE national_id=?", (ABDULLAH,)).fetchone()[0] == 1
        conv = c.execute("SELECT id, verified_patient_id FROM conversations WHERE channel='whatsapp'").fetchone()
        assert conv["verified_patient_id"] is None
        h = c.execute("SELECT category, patient_id, callback_phone FROM handoffs WHERE conversation_id=?", (conv["id"],)).fetchall()
    assert [tuple(r) for r in h] == [("new_patient", 1, "0500000077")]
    assert patient(app, ABDULLAH)["phone"] == ABDULLAH_PHONE


def test_reception_can_add_and_edit_a_patient_and_hr_cannot(env):
    app, client, llm = env
    app.state.bot.sec["demo_mode"] = False     # real files only after going live (REVIEW-1 P0-3)
    make_user(app, "rec", "reception")
    make_user(app, "hr1", "hr")
    h = login(client, "rec")
    new = {"name": "منيرة سالم", "national_id": "1033333333", "phone": "0533333333", "birth_date": "1980-05-05", "gender": "أنثى"}
    assert client.post("/api/staff/patients", json={"patient": new}).status_code == 403          # no CSRF token
    pid = client.post("/api/staff/patients", headers=h, json={"patient": new}).json()["id"]
    dup = client.post("/api/staff/patients", headers=h, json={"patient": new})
    assert dup.status_code == 400 and "ملف" in dup.json()["detail"]
    bad = client.post("/api/staff/patients", headers=h, json={"patient": {**new, "national_id": "1033", "phone": "123"}})
    assert bad.status_code == 400
    found = client.get("/api/staff/patients?q=منيرة").json()["patients"]
    assert found[0]["national_id"] == "•••3333" and found[0]["phone"] == "•••33"                 # lists show last digits only
    assert client.put(f"/api/staff/patients/{pid}", headers=h, json={"patient": {"phone": "0544444444"}}).json()["ok"]
    assert client.get(f"/api/staff/patients/{pid}").json()["patient"]["phone"] == "0544444444"
    assert client.get("/api/staff/patients?q=0544444444").json()["patients"][0]["id"] == pid      # found by phone
    assert client.post(f"/api/staff/patients/{pid}/link", headers=h, json={"guardian_id": 1, "relation": "spouse"}).json()["ok"]
    with app.state.store.db() as c:
        events = {r[0]: json.loads(r[1]) for r in c.execute("SELECT event, detail FROM audit WHERE actor='rec'")}
    assert events["patient_edited"]["phone"] == "…33 -> …44" and "patient_added" in events and "viewed_patient" in events
    assert events["patient_linked"]["relation"] == "spouse"
    h2 = login(client, "hr1")
    assert client.get("/api/staff/patients").status_code == 403
    assert client.post("/api/staff/patients", headers=h2, json={"patient": new}).status_code == 403
    assert client.put(f"/api/staff/patients/{pid}", headers=h2, json={"patient": {"phone": "0555555555"}}).status_code == 403


def test_privacy_notice_shown_once(env):
    app, client, llm = env
    notice = "نستخدم بياناتك لحجز مواعيدك فقط، حسب نظام حماية البيانات الشخصية."
    app.state.bot.config.raw["privacy"]["notice"] = notice
    assert client.get("/api/config").json()["privacy"] == notice      # the web page shows it when the chat opens
    sent = whatsapp(app)
    stranger = "966500000001"
    llm.say("حياك الله، وش تحتاج؟").say("تمام.")
    deliver(client, stranger, text("السلام عليكم"))
    deliver(client, stranger, text("أبي موعد"))
    first, second = bodies(sent)
    assert notice in first and first.index("المساعد الذكي") < first.index(notice) < first.index("حياك الله")
    assert notice not in second
    assert notice not in json.dumps(llm.calls, ensure_ascii=False)     # shown by code, not by the model
