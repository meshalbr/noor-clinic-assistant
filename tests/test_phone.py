"""Phone calls (channels/phone.py, api/phone.py): Twilio's webhooks simulated with real signatures, the browser phone,
the keypad as the only way to confirm, the code typed on the keypad, staff call-back, missed-call text-back."""

import base64
import hashlib
import hmac
from urllib.parse import urlencode

import re

import pytest

from assistant.api.phone import twilio_signature_ok, twiml
from assistant.channels.phone import Step, speakable

TOKEN = "twilio-test-token"
ABDULLAH, ABDULLAH_TEL = "1012345678", "+966551234567"   # demo patient 1; this is the phone on his file


@pytest.fixture()
def ph(env, monkeypatch):
    app, client, llm = env
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", TOKEN)
    eng = app.state.phone
    eng.enabled = True
    texts = []
    eng.textback = lambda caller, lang: texts.append((caller, lang)) or True
    return app, client, llm, eng, texts


def twilio(client, path, params: dict, token=TOKEN):
    url = "http://testserver" + path
    data = url + "".join(k + params[k] for k in sorted(params))
    sig = base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()
    return client.post(path, content=urlencode(params), headers={"x-twilio-signature": sig, "content-type": "application/x-www-form-urlencoded"})


def plain(t: str) -> str:
    """Without vowel marks (the confirm line carries some so the voice says «واحد», not «وافد»)."""
    return re.sub("[ً-ْ]", "", t)


def sim_start(client):
    r = client.post("/api/phone/sim/start")
    assert r.status_code == 200, r.text
    return r.json()["call"], r.json()["step"]


def sim(client, call, **body):
    r = client.post(f"/api/phone/sim/{call}/turn", json=body)
    assert r.status_code == 200, r.text
    return r.json()["step"]


def ortho_slot(app):
    with app.state.store.db() as c:
        return c.execute("SELECT s.id FROM slots s JOIN doctors d ON d.id=s.doctor_id WHERE d.specialty='orthopedics' "
                         "AND s.booked=0 AND s.start > datetime('now','+2 day') ORDER BY s.start LIMIT 1").fetchone()[0]


# ------------------------------------------------------------------------------------------------ pure parts
def test_screen_text_becomes_something_a_voice_can_read():
    t = speakable("هذي أقرب المواعيد 👇 اضغط «تأكيد» في البطاقة.\nالخميس 2026-12-03 الساعة 17:30 ✅")
    assert "👇" not in t and "✅" not in t and "تأكيد" not in t and "البطاقة" not in t
    assert "3 ديسمبر" in t and "5 ونص مساءً" in t
    assert speakable("Thursday 2026-12-03 at 09:00", "en") == "Thursday 3 December at 9 AM"
    assert speakable("الساعة 12:00") == "الساعة 12 ظهراً"


def test_twilio_signature_and_twiml():
    params = {"CallSid": "CA1", "From": "+966500000001"}
    url = "https://x.test/api/phone/twilio/voice"
    good = base64.b64encode(hmac.new(b"k", (url + "CallSidCA1From+966500000001").encode(), hashlib.sha1).digest()).decode()
    assert twilio_signature_ok(url, params, good, "k")
    assert not twilio_signature_ok(url, params, good, "other") and not twilio_signature_ok(url, params, good, "")
    x = twiml(Step(["مرحبا <بك> & أهلا"], listen="menu", keys=1), "/api/phone/twilio/turn", {})
    assert '<Gather input="speech dtmf" numDigits="1" language="ar-SA"' in x and "&lt;بك&gt; &amp;" in x
    assert '<Gather input="dtmf" numDigits="6"' in twiml(Step(["الرمز"], listen="code", keys=6), "/t", {})
    assert "<Dial" in twiml(Step(["أحولك"], listen="none", transfer="0112345678"), "/t", {})
    assert "<Hangup/>" in twiml(Step(["مع السلامة"], listen="none", hangup=True), "/t", {})


# ------------------------------------------------------------------------------------------------ Twilio
def test_unsigned_or_disabled_twilio_calls_are_refused(ph):
    app, client, llm, eng, texts = ph
    assert twilio(client, "/api/phone/twilio/voice", {"CallSid": "CA1", "From": "+966500000001"}, token="wrong").status_code == 401
    assert client.post("/api/phone/twilio/voice", content="CallSid=CA1").status_code == 401
    eng.enabled = False
    assert twilio(client, "/api/phone/twilio/voice", {"CallSid": "CA1"}).status_code == 404
    assert llm.calls == []


def test_an_incoming_call_is_greeted_with_the_ai_disclosure_and_listens(ph):
    app, client, llm, eng, texts = ph
    r = twilio(client, "/api/phone/twilio/voice", {"CallSid": "CA2", "From": "+966500000001"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert "<Gather" in r.text and "ar-SA" in r.text and "المساعد الذكي" in r.text and "9 9 7" in r.text
    llm.say("الكشف عند الأخصائي بـ 250 ريال.")
    r = twilio(client, "/api/phone/twilio/turn", {"CallSid": "CA2", "SpeechResult": "كم سعر الكشف؟"})
    assert "250 ريال" in r.text and "<Gather" in r.text
    with app.state.store.db() as c:
        conv = c.execute("SELECT channel, channel_phone_hash FROM conversations WHERE channel='phone'").fetchone()
    assert conv["channel"] == "phone" and conv["channel_phone_hash"] is None       # caller ID is never proof
    assert "PHONE CALL" in llm.calls[-1][-1]["content"] or any("PHONE CALL" in str(m.get("content")) for m in llm.calls[-1])


def test_caller_id_is_not_proof_a_code_is_still_needed(ph):
    """WhatsApp proves the sender's number; a phone line does not (caller ID can be faked)."""
    app, client, llm, eng, texts = ph
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CA3", "From": ABDULLAH_TEL})
    llm.call("start_verification", national_id=ABDULLAH).say("أرسلت لك رمز.")
    r = twilio(client, "/api/phone/twilio/turn", {"CallSid": "CA3", "SpeechResult": f"رقم هويتي {ABDULLAH}"})
    assert '<Gather input="dtmf" numDigits="6"' in r.text
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations WHERE channel='phone'").fetchone()[0] is None
        events = [x[0] for x in c.execute("SELECT event FROM audit")]
    assert "otp_sent" in events and "verified_by_channel_phone" not in events


# ------------------------------------------------------------------------------------------------ a whole call
def test_a_whole_booking_by_phone_slots_by_key_code_on_keypad_confirm_only_by_key(ph):
    app, client, llm, eng, texts = ph
    call, step = sim_start(client)
    assert step["listen"] == "speech" and any("المساعد الذكي" in s for s in step["say"])

    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد 👇")
    step = sim(client, call, text="أبي موعد عظام")
    assert step["listen"] == "menu" and step["keys"] == 1
    # two orthopedic doctors: both named, then the times, each with the doctors free at it and their keys
    said = " ".join(plain(s) for s in step["say"])
    assert "عندنا دكتور" in said and "دكتور يوسف البقمي" in said and "دكتور أحمد الزهراني" in said
    assert "اضغط واحد" in said and "اضغط اثنين" in said
    assert not any(re.search(r"(^|\s)د\.", s) for s in step["say"])                 # «د.» read as a word
    assert not any("👇" in s for s in step["say"])

    llm.say("عشان أحجز أحتاج رقم هويتك.")
    first = eng.calls[call]["menu"]["slots"][0]["slot_id"]
    step = sim(client, call, digits="1")
    assert llm.calls[-1][-1]["content"].startswith("أبي موعد ")              # the same message as a tap on the web
    assert f"slot_id {first} " in llm.calls[-1][-2]["content"]               # and the exact slot, in a note

    llm.call("start_verification", national_id=ABDULLAH).say("أرسلت لك رمز.")
    step = sim(client, call, text=f"هويتي {ABDULLAH}")
    assert step["listen"] == "code" and step["keys"] == 6
    code = next(s for s in step["say"] if "الرمز هو" in s).split("الرمز هو ")[1].rstrip(".").replace(" ", "")
    n_calls = len(llm.calls)
    llm.say("أهلاً عبدالله، وش الموعد اللي تبيه؟")
    step = sim(client, call, digits=code)
    assert all(code not in str(m) for m in llm.calls[n_calls]), "the model must never see the code"
    with app.state.store.db() as c:
        assert c.execute("SELECT verified_patient_id FROM conversations WHERE channel='phone'").fetchone()[0] == 1

    slot = ortho_slot(app)
    llm.call("book_appointment", patient_id=1, slot_id=slot, reason="ألم في الركبة").say("جهزت الطلب، اضغط «تأكيد» في البطاقة.")
    step = sim(client, call, text="احجز لي أول موعد")
    assert step["listen"] == "menu" and "للتأكيد اضغط واحد" in plain(step["say"][-1])
    assert step["say"][0] == "جهزت لك الطلب."
    assert not any("البطاقة" in s for s in step["say"])

    before = len(llm.calls)
    step = sim(client, call, text="نعم أكد")                                  # a spoken yes is not the confirmation
    assert len(llm.calls) == before and "للتأكيد اضغط واحد" in plain(step["say"][-1])
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 0

    step = sim(client, call, digits="1")
    assert any("تم حجز موعدك" in s for s in step["say"])
    with app.state.store.db() as c:
        assert c.execute("SELECT booked FROM slots WHERE id=?", (slot,)).fetchone()[0] == 1
    eng.calls[call]["caller"] = "966500000001"
    assert eng.ended(call) == "booked" and texts == []                        # booked: no text-back


def test_two_silences_end_the_call_politely(ph):
    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    assert sim(client, call, text="")["hangup"] is False
    assert sim(client, call, text="")["hangup"] is True
    assert llm.calls == []


# ------------------------------------------------------------------------------------------------ staff + text-back
def test_asking_for_staff_transfers_during_opening_hours(ph):
    app, client, llm, eng, texts = ph
    eng.pc["transfer_to"] = "0112345678"
    eng._open_now = lambda: True
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CA4", "From": "+966500000001"})
    llm.call("transfer_to_human", reason="يبي يكلم موظف").say("أحولك لموظف.")
    r = twilio(client, "/api/phone/twilio/turn", {"CallSid": "CA4", "SpeechResult": "أبي أكلم موظف"})
    assert "<Dial" in r.text and "0112345678" in r.text


def test_after_hours_the_number_is_kept_for_a_call_back_and_deleted_when_resolved(ph):
    app, client, llm, eng, texts = ph
    eng._open_now = lambda: False
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CA5", "From": "+966500000001"})
    llm.call("transfer_to_human", reason="شكوى").say("أحولك لموظف.")
    r = twilio(client, "/api/phone/twilio/turn", {"CallSid": "CA5", "SpeechResult": "عندي شكوى أبي موظف"})
    assert "<Hangup/>" in r.text and "بيتصل عليك" in r.text
    with app.state.store.db() as c:
        h = c.execute("SELECT id, callback_phone FROM handoffs").fetchone()
    assert h["callback_phone"] == "0500000001"
    assert eng.ended("CA5") == "handoff" and texts == []                       # staff will call: no text-back too
    app.state.store.purge_old(30)
    with app.state.store.db() as c:
        c.execute("UPDATE handoffs SET status='resolved'")
    app.state.store.purge_old(30)
    with app.state.store.db() as c:
        assert c.execute("SELECT callback_phone FROM handoffs").fetchone()[0] is None


def test_hanging_up_without_booking_sends_one_text_back_per_12_hours(ph):
    app, client, llm, eng, texts = ph
    for sid in ("CA6", "CA7"):
        twilio(client, "/api/phone/twilio/voice", {"CallSid": sid, "From": "+966500000009"})
        twilio(client, "/api/phone/twilio/status", {"CallSid": sid, "CallStatus": "completed"})
    assert texts == [("966500000009", "ar")]
    with app.state.store.db() as c:
        outcomes = sorted(r[0] for r in c.execute("SELECT outcome FROM calls"))
    assert outcomes == ["ended", "textback"]


def test_the_clinics_own_phone_system_can_report_a_missed_call(ph, monkeypatch):
    app, client, llm, eng, texts = ph
    assert client.post("/api/phone/missed", json={"from": "0500000008"}).status_code == 401
    monkeypatch.setenv("PHONE_MISSED_TOKEN", "pbx-secret")
    assert client.post("/api/phone/missed", json={"from": "0500000008"}, headers={"x-phone-token": "nope"}).status_code == 401
    assert client.post("/api/phone/missed", json={"from": "0500000008"}, headers={"x-phone-token": "pbx-secret"}).status_code == 200
    assert texts == [("966500000008", "ar")]


def test_textback_never_messages_made_up_numbers_in_demo_mode(env):
    from assistant.channels.phone import whatsapp_textback
    app, client, llm = env
    cfg, wa = app.state.deps.cfg, app.state.whatsapp
    cfg.raw.setdefault("channels", {}).setdefault("phone", {})["textback_template"] = "missed_call"
    sent = []
    wa.enabled, wa.send = True, sent.append
    send = whatsapp_textback(cfg, wa, {"966500000777"})
    assert send("966500000001", "ar") is False and sent == []                 # not a test number: nothing sent
    assert send("966500000777", "ar") is True and sent[0]["template"]["name"] == "missed_call"


def test_browser_phone_page_is_demo_only_and_may_use_the_microphone(ph):
    app, client, llm, eng, texts = ph
    r = client.get("/phone")
    assert r.status_code == 200 and "microphone=(self)" in r.headers["permissions-policy"]
    assert "microphone=()" in client.get("/").headers["permissions-policy"]   # every other page still blocks it
    assert client.post("/api/phone/sim/sim-unknown/turn", json={"text": "هلا"}).status_code == 404


def test_an_id_typed_on_the_keypad_reaches_the_assistant(ph):
    """Seen live: the 10-digit ID typed on the keypad was refused by the API (limit 8)."""
    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    llm.call("start_verification", national_id=ABDULLAH).say("أرسلت لك رمز.")
    step = sim(client, call, digits=ABDULLAH)
    assert step["listen"] == "code"


def test_around_a_card_the_call_reads_fixed_lines_not_the_models_words(ph):
    """Seen live: «حجز حاوية حاوية...» from the model next to a correct booking card. On a call it is not read."""
    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="orthopedics").say("حجز حاوية حاوية...")
    step = sim(client, call, text="أبي موعد عظام")
    assert step["say"][0] == "هذي أقرب المواعيد المتاحة." and not any("حاوية" in s for s in step["say"])


def test_what_the_voice_reads_is_said_the_way_a_person_says_it():
    """Heard while making the phone video: «د.» read as a letter, the stretch mark in «لـعيادات», «997» as a big number,
    and «ست أرقام» (wrong: ستة أرقام)."""
    from assistant.channels.phone import SAY, spoken_number
    assert speakable("مع د. يوسف البقمي") == "مع دكتور يوسف البقمي"
    assert speakable("المساعد الذكي لـعيادات الواحة") == "المساعد الذكي لعيادات الواحة"
    assert speakable("with Dr. Yousef", "en") == "with Dr. Yousef"
    assert spoken_number("997") == "⁦9 9 7⁩" and spoken_number("911-1") == "911-1"   # isolated: shown in order
    assert not any("ست أرقام" in v for v in SAY["ar"].values())
    assert "جوالك" not in SAY["ar"]["code_sent"] and "اضغطْ واحِد،" in SAY["ar"]["confirm_keys"]   # heard wrongly otherwise


def test_the_greeting_reads_the_emergency_number_digit_by_digit(ph):
    app, client, llm, eng, texts = ph
    _, step = sim_start(client)
    assert "9 9 7" in step["say"][0] and "لـ" not in step["say"][0] and "للطوارئ" in step["say"][0]


def test_after_the_code_the_call_says_verified_then_pauses(ph):
    """Seen in the video capture: «تم التحقق جهزت لك الطلب» ran together; the voice needs the full stop."""
    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    llm.call("start_verification", national_id=ABDULLAH).say("أرسلت لك رمز.")
    step = sim(client, call, digits=ABDULLAH)
    code = next(s for s in step["say"] if "الرمز هو" in s).split("الرمز هو ")[1]
    slot = ortho_slot(app)
    llm.call("book_appointment", patient_id=1, slot_id=slot, reason="ركبة").say("جهزت الطلب.")
    step = sim(client, call, digits="".join(ch for ch in code if ch.isdigit()))
    assert step["say"][0] == "تم التحقق. جهزت لك الطلب."


def test_the_voice_never_gets_the_screen_only_direction_marks():
    """With them the voice skipped the first digit («6 7» heard as «7»)."""
    from assistant.channels.phone import for_voice
    x = twiml(Step(["آخره ⁦6 7⁩."], listen="code", keys=6), "/t", {})
    assert "⁦" not in x and "⁩" not in x and "آخره 6 7." in x
    assert for_voice("اتصل ⁦9 9 7⁩") == "اتصل 9 9 7"


def test_one_doctor_specialty_is_read_as_numbered_options(ph):
    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="pediatrics").say("هذي أقرب المواعيد")
    step = sim(client, call, text="أبي موعد أطفال")
    assert sum(s.startswith("الخيار") for s in step["say"]) == 3 and "اضغط رقم الخيار" in step["say"][-1]
    assert not any(s.startswith("عندنا") for s in step["say"])


def test_several_doctors_are_grouped_by_time_and_each_key_books_its_own_doctor(ph):
    """His example: «الساعة ١: دكتور أحمد. الساعة ٣: دكتور أحمد وخالد. الساعة ٥: خالد بس» -> one key per doctor+time."""
    from assistant.channels.phone import join_names, pick_per_doctor
    slots = [{"day": "السبت 2026-12-05 الساعة 13:00", "doctor": "د. أحمد"}, {"day": "السبت 2026-12-05 الساعة 15:00", "doctor": "د. أحمد"},
             {"day": "السبت 2026-12-05 الساعة 15:00", "doctor": "د. خالد"}, {"day": "السبت 2026-12-05 الساعة 17:00", "doctor": "د. خالد"},
             {"day": "الأحد 2026-12-06 الساعة 09:00", "doctor": "د. سعد"}]
    picked = pick_per_doctor(slots, 4)
    assert [s["doctor"] for s in picked] == ["د. أحمد", "د. أحمد", "د. خالد", "د. سعد"]   # every doctor gets a time, kept in time order
    assert join_names("ar", ["دكتور أحمد", "دكتور خالد"]) == "دكتور أحمد ودكتور خالد"

    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد")
    step = sim(client, call, text="أبي موعد عظام")
    lines = [plain(s) for s in step["say"]]
    times = [l for l in lines if "اضغط" in l and "مع دكتور" in l]
    assert 1 <= len(times) <= 4 and sum(l.count("اضغط") for l in times) == 4     # 4 choices, read per time
    # key 3 asks for exactly the third choice (its day and doctor), the way a tap on the web would
    llm.say("تمام")
    third_slot = eng.calls[call]["menu"]["slots"][2]
    sim(client, call, digits="3")
    sent = llm.calls[-1][-1]["content"]
    third = [l for l in lines if "اضغط ثلاثه" in l.replace("ة", "ه") or "اضغط ثلاثة" in l]
    assert third and sent.startswith("أبي موعد ")
    doctor = re.search(r"مع (دكتور [^ ]+ [^ ]+)( في [^،.]+)? اضغط ثلاث", third[0]).group(1).replace("دكتور", "د.")
    assert doctor in sent and third_slot["doctor"] == doctor
    assert f"slot_id {third_slot['slot_id']} " in llm.calls[-1][-2]["content"]   # key 3 = exactly that doctor's slot


def test_search_offers_every_doctor_of_the_specialty(ph):
    """By time alone one doctor could fill all six results and the patient would never hear the other exists."""
    app, client, llm, eng, texts = ph
    with app.state.store.tx() as c:   # Dr. Ahmed booked up for the next 4 days: by time alone he would not appear
        c.execute("UPDATE slots SET booked=1 WHERE doctor_id=9 AND start < datetime('now','+4 day')")
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد")
    step = sim(client, call, text="أبي موعد عظام")
    said = " ".join(step["say"])
    assert "أحمد الزهراني" in said and "يوسف البقمي" in said


def test_a_call_noor_places_treats_the_called_person_as_the_caller(ph):
    """Outbound (test call, call-back): Twilio sends From = our number, To = the person. The person is the caller."""
    app, client, llm, eng, texts = ph
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CAout", "From": "+15005550006", "To": ABDULLAH_TEL, "Direction": "outbound-api"})
    assert eng.calls["CAout"]["caller"] == ABDULLAH_TEL.lstrip("+")
