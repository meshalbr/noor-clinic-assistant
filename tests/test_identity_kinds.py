"""WP3: every kind of ID, children and other relatives, WhatsApp numbers shared by a family, and the ID kept away
from the model."""

import json
from datetime import date, timedelta

from assistant.clinic_tools.tools import normalize_national_id
from assistant.core.store import now_riyadh
from conftest import send, start, verify_as
from test_patients import patient, tool_result, whatsapp
from test_whatsapp import ABDULLAH_WA, deliver, text

ABDULLAH, NOURA = "1012345678", "1098765432"   # demo patient 1 (child: patient 6) and patient 2


def years_ago(n: int, days: int = 0) -> str:
    t = now_riyadh().date()
    return (date(t.year - n, t.month, min(t.day, 28)) - timedelta(days=days)).isoformat()


def add_file(app, national_id, id_type, name, phone=None, guardian=None, birth="1990-01-01", relation=None):
    """A made-up file in the demo clinic (demo=1: demo mode shows codes only for those, REVIEW-1 P0-3)."""
    with app.state.store.db() as c:
        return c.execute("INSERT INTO patients(national_id, id_type, name, phone, birth_date, guardian_id, relation, demo) "
                         "VALUES (?,?,?,?,?,?,?,1)", (national_id, id_type, name, phone, birth, guardian, relation)).lastrowid


def allowed(app, cid):
    with app.state.store.db() as c:
        return json.loads(c.execute("SELECT allowed_ids FROM conversations WHERE id=?", (cid,)).fetchone()[0])


def test_passport_and_gcc_id(env):
    app, client, llm = env
    assert normalize_national_id("a1234567") == "A1234567" and normalize_national_id("١٠١٢٣٤٥٦٧٨") == "1012345678"
    add_file(app, "A1234567", "passport", "John Smith", "0577777777")
    add_file(app, "784198712345671", "gcc", "خالد المنصوري", "0578888888")
    # this clinic accepts only national ID and Iqama (the default): a passport is not used, and still never reaches the model
    cid = start(client)
    llm.call("start_verification", national_id="[رقم الجواز]").say("نقبل الهوية أو الإقامة فقط.")
    out = send(client, cid, "my passport is a1234567")
    assert tool_result(llm, "start_verification")["error"] == "id_kind_not_accepted" and "verify" not in out["ui"]
    assert "[رقم الجواز]" in llm.calls[0][-1]["content"]
    app.state.bot.config.raw["identity"]["accepted_ids"] = ["national", "iqama", "passport", "gcc"]
    for typed, first in (("جوازي a1234567", "John"), ("هويتي الإماراتية 784198712345671", "خالد")):
        cid = start(client)
        llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز.")
        code = send(client, cid, typed)["ui"]["verify"]["demo_code"]
        assert client.post(f"/api/chat/{cid}/verify", json={"code": code}).json() == {"ok": True, "first_name": first}
    seen = json.dumps(llm.calls, ensure_ascii=False)
    assert "1234567" not in seen and "784198712345671" not in seen


def test_newborn_without_id_under_a_guardian(env):
    app, client, llm = env
    cid = start(client)
    verify_as(client, llm, cid, ABDULLAH)
    born = (now_riyadh().date() - timedelta(days=20)).isoformat()
    llm.call("add_dependant", full_name="ريم عبدالله القحطاني", birth_date=born, gender="female", has_id=False).say("اضغط تأكيد.")
    card = send(client, cid, "أبي أضيف بنتي المولودة ريم، ما طلعت لها هوية")["ui"]["action"]
    assert "بدون هوية" in card["summary"] and "عبدالله محمد القحطاني" in card["summary"]
    done = client.post(f"/api/chat/{cid}/actions/{card['id']}", json={"accept": True}).json()
    assert done["reply"].startswith("تمت إضافة ريم")
    with app.state.store.db() as c:
        baby = dict(c.execute("SELECT * FROM patients WHERE name='ريم عبدالله القحطاني'").fetchone())
    assert baby["id_type"] == "none" and baby["national_id"].startswith("N") and len(baby["national_id"]) == 9
    assert baby["guardian_id"] == 1 and baby["relation"] == "child" and baby["phone"] is None
    assert baby["status"] == "pending"                                # registration.mode staff: reception completes it
    assert baby["id"] in allowed(app, cid)
    with app.state.store.db() as c:   # the guardian can book for her at once
        slot = c.execute("SELECT s.id FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.specialty='pediatrics' AND s.booked=0 "
                         "AND s.start > datetime('now','+2 day') ORDER BY s.start LIMIT 1").fetchone()[0]
    llm.call("book_appointment", patient_id=baby["id"], slot_id=slot, reason="تطعيمات").say("اضغط تأكيد.")
    assert "action" in send(client, cid, "احجز لها أطفال")["ui"]


def test_guardian_adds_a_child_with_confirm(env):
    app, client, llm = env
    cid = start(client)
    verify_as(client, llm, cid, NOURA)
    llm.call("add_dependant", full_name="فيصل خالد العتيبي", birth_date=years_ago(6), gender="male", has_id=True).say("اضغط تأكيد.")
    out = send(client, cid, "أبي أضيف ولدي فيصل، هويته 1166666666")
    assert "ينتهي بـ 6666" in out["ui"]["action"]["summary"] and patient(app, "1166666666") is None   # nothing before Confirm
    assert "1166666666" not in json.dumps(llm.calls, ensure_ascii=False)
    client.post(f"/api/chat/{cid}/actions/{out['ui']['action']['id']}", json={"accept": True})
    kid = patient(app, "1166666666")
    assert kid["guardian_id"] == 2 and kid["id_type"] == "national" and kid["id"] in allowed(app, cid)
    # an adult is never added as a child, and an existing file is never linked from the chat
    llm.call("add_dependant", full_name="سعد خالد العتيبي", birth_date=years_ago(20), gender="male", has_id=False).say("ما أقدر.")
    send(client, cid, "وأبي أضيف ولدي الكبير")
    assert tool_result(llm, "add_dependant")["error"] == "too_old"
    llm.call("add_dependant", full_name="جود فهد", birth_date="2014-02-25", gender="female", has_id=True).say("اضغط تأكيد.")
    out = send(client, cid, "هوية بنتي 1134567890")                    # patient 7, a child of another family
    done = client.post(f"/api/chat/{cid}/actions/{out['ui']['action']['id']}", json={"accept": True}).json()
    assert "الاستقبال" in done["reply"] and patient(app, "1134567890")["guardian_id"] == 5 and 7 not in allowed(app, cid)


def test_adult_child_needs_their_own_verification(env):
    app, client, llm = env
    son = add_file(app, "1177777777", "national", "تركي عبدالله القحطاني", guardian=1, birth=years_ago(18, days=1))
    cid = start(client)
    verify_as(client, llm, cid, ABDULLAH)
    assert allowed(app, cid) == [1, 6]                                # 18 is over dependant_max_age (17)
    llm.call("my_family").say("عندك سلمان.")
    send(client, cid, "مين التابعين لي؟")
    assert {p["patient_id"] for p in tool_result(llm, "my_family")["patients"]} == {1, 6}
    llm.call("book_appointment", patient_id=son, slot_id=5, reason="x").say("ما أقدر.")
    send(client, cid, "احجز لولدي تركي")
    assert tool_result(llm, "book_appointment")["error"] == "not_allowed"
    # his own file has no phone yet: reception adds it, then he verifies himself
    cid2 = start(client)
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا ما وصلك رمز، الاستقبال يضيف جوالك.")
    out = send(client, cid2, "هويتي 1177777777")
    # the same answer as any ID (REVIEW-1 P1-7): the chat never tells that a child's file exists; no code can open it
    assert tool_result(llm, "start_verification")["status"] == "code_sent_if_registered" and "demo_code" not in out["ui"]["verify"]
    with app.state.store.db() as c:
        c.execute("UPDATE patients SET phone='0590000001' WHERE id=?", (son,))
    cid3 = start(client)
    verify_as(client, llm, cid3, "1177777777")
    assert allowed(app, cid3) == [son]
    # a relative linked by staff (a wife) stays in the family whatever her age
    wife = add_file(app, "1188888888", "national", "هيا القحطاني", guardian=1, birth="1990-01-01", relation="spouse")
    cid4 = start(client)
    verify_as(client, llm, cid4, ABDULLAH)
    assert wife in allowed(app, cid4)


def test_whatsapp_sender_with_one_file_needs_no_id(env):
    app, client, llm = env
    whatsapp(app)
    llm.call("my_appointments").say("عندك موعد جلدية.")
    deliver(client, ABDULLAH_WA, text("وش مواعيدي؟"))                  # no ID typed: the proven number is enough
    assert "my_appointments" in llm.tools_seen[0] and tool_result(llm, "my_appointments")["appointments"]
    assert any("VERIFIED (patient_id 1" in str(m.get("content")) for m in llm.calls[0])
    with app.state.store.db() as c:
        cid, pid = c.execute("SELECT id, verified_patient_id FROM conversations WHERE channel='whatsapp'").fetchone()
        events = [r[0] for r in c.execute("SELECT event FROM audit")]
    assert pid == 1 and allowed(app, cid) == [1, 6] and "verified_by_channel_phone" in events and "otp_sent" not in events


def test_two_files_on_one_phone_asks_which(env):
    app, client, llm = env
    sent = whatsapp(app)
    with app.state.store.db() as c:   # Reem's file carries Noura's phone; Ahmed's carries Fahd's
        c.execute("UPDATE patients SET phone='0559876543', phone_hash=NULL WHERE id=4")
        c.execute("UPDATE patients SET phone='0533334444', phone_hash=NULL WHERE id=3")
    deliver(client, "966559876543", text("أبي موعد أسنان"))
    assert llm.calls == [] and "الاسم الأول" in sent[-1]["text"]["body"]   # asked by code, before any ID
    llm.say("أهلًا ريم، أي يوم يناسبك؟")
    deliver(client, "966559876543", text("ريم"))
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations WHERE channel='whatsapp'").fetchone()[0] == 4
    assert "أبي موعد أسنان" in json.dumps(llm.calls[-1], ensure_ascii=False)   # the first request is still in view
    # a name that is on none of the files: not verified, the usual way (ID and code) goes on
    deliver(client, "966533334444", text("السلام عليكم"))
    llm.say("حياك، عشان أتحقق أحتاج رقم هويتك.")
    deliver(client, "966533334444", text("محمد"))
    with app.state.store.db() as c:
        rows = c.execute("SELECT verified_patient_id FROM conversations WHERE channel='whatsapp' ORDER BY created_at").fetchall()
    assert rows[-1][0] is None and "رقم هويتك" in sent[-1]["text"]["body"]


def test_the_model_never_receives_the_id(env):
    app, client, llm = env
    cid = start(client)
    llm.call("start_verification", national_id="[رقم الهوية]").say("إذا الرقم مسجل وصلك رمز، اكتبه في المربع.")
    out = send(client, cid, "أبي أحجز، هويتي ١٠٩٨٧٦٥٤٣٢")              # Arabic digits, as typed on a phone
    assert "[رقم الهوية]" in llm.calls[0][-1]["content"]
    with app.state.store.db() as c:
        conv = c.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        logged = " ".join(r[0] for r in c.execute("SELECT text FROM messages"))
    assert conv["otp_patient_id"] == 2 and conv["otp_sends"] == 1        # the server sent the code; the model's call sent no second
    assert client.post(f"/api/chat/{cid}/verify", json={"code": out["ui"]["verify"]["demo_code"]}).json()["first_name"] == "نورة"
    whatsapp(app)
    llm.call("start_verification", national_id="[رقم الهوية]").say("اكتب الرمز اللي وصلك.")
    deliver(client, "966500000001", text(f"رقم هويتي {ABDULLAH}"))
    seen = json.dumps(llm.calls, ensure_ascii=False)
    for nid in (NOURA, "١٠٩٨٧٦٥٤٣٢", ABDULLAH):
        assert nid not in seen and nid not in conv["history"] and nid not in logged
