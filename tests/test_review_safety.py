"""REVIEW-1 package A: an emergency always gets 997 (staff hold, kill switch, limits, every channel), the staff-held
conversation keeps the patient's messages and tells staff, the web patient reads staff replies as written, and the
Saudi / Gulf / MSA / English ways of describing an emergency are caught (with their false alarms left alone)."""

import time

import pytest

from assistant.ai.emergency import classify
from assistant.channels import outbox
from conftest import send, start
from test_inbox import PAGE, STRANGER_WA, messenger, rows, wa_handoff, whatsapp
from test_staff_and_library import login, make_user
from test_meta_dm import deliver as dm_deliver
from test_whatsapp import deliver as wa_deliver
from test_whatsapp import text

CHEST = "عندي ألم في الصدر وضيق تنفس"


def reception(app, client):
    """A reception login (made once per app)."""
    if not rows(app, "SELECT 1 FROM admins WHERE username='rec'"):
        make_user(app, "rec", "reception")
    return login(client, "rec")


# ================================================================================ P0-1: 997 in every state
def held_web(app, client, llm):
    """A web conversation a staff member has answered: status 'staff'."""
    cid = start(client)
    llm.call("transfer_to_human", reason="يبي موظف").say("حولتك لموظف.")
    send(client, cid, "أبي أكلم موظف")
    hid = rows(app, "SELECT id FROM handoffs WHERE conversation_id=?", cid)[0]["id"]
    r = client.post(f"/api/staff/inbox/{hid}/reply", json={"text": "تفضل، معك الاستقبال"}, headers=reception(app, client))
    assert r.json()["delivery"] == "web"
    return cid


def paused(app, client, llm):
    app.state.store.set_setting("bot_enabled", "0")
    return start(client)


def at_limit(app, client, llm):
    cid = start(client)
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET user_messages=999 WHERE id=?", (cid,))
    return cid


def over_budget(app, client, llm):
    app.state.store.bump_usage(llm_calls=app.state.deps.cfg.limits["llm_calls_per_day"] + 1)
    return start(client)


@pytest.mark.parametrize("state", [held_web, paused, at_limit, over_budget])
@pytest.mark.parametrize("message", [CHEST, "ولدي ما يتنفس", "my dad collapsed and is not breathing"])
def test_every_early_exit_still_answers_an_emergency(env, state, message):
    app, client, llm = env
    cid = state(app, client, llm)
    calls = len(llm.calls)
    out = send(client, cid, message)
    assert out["ui"].get("emergency") and "997" in out["reply"], out
    assert len(llm.calls) == calls                                             # no model call


def test_a_too_long_message_about_an_emergency_gets_997(env):
    app, client, llm = env
    out = send(client, start(client), "السلام عليكم " * 80 + "وأبوي طاح علينا فجأة وما يرد")
    assert out["ui"].get("emergency") and "997" in out["reply"] and not llm.calls


def test_emergency_while_staff_hold_alerts_staff_and_marks_the_request(env):
    app, client, llm = env
    cid = held_web(app, client, llm)
    assert not send(client, cid, "طيب شكرا")["reply"]                       # an ordinary message: kept for staff
    out = send(client, cid, CHEST)
    assert out["ui"]["emergency"] and out["ui"]["with_staff"] and "997" in out["reply"]
    h = rows(app, "SELECT reason, category, patient_wrote_at FROM handoffs WHERE conversation_id=?", cid)[0]
    assert h["reason"].startswith("طارئ") and h["category"] == "human" and h["patient_wrote_at"]
    assert rows(app, "SELECT kind FROM alerts WHERE kind='emergency_while_held'")
    assert rows(app, "SELECT status FROM conversations WHERE id=?", cid)[0]["status"] == "staff"   # staff still hold it
    hdr = reception(app, client)
    listed = client.get("/api/staff/handoffs", headers=hdr).json()[0]
    assert listed["emergency"] and listed["patient_wrote_at"]
    thread = client.get(f"/api/staff/inbox/{listed['id']}", headers=hdr).json()["messages"]
    assert "997" in thread[-1]["text"] and thread[-1]["role"] == "assistant"   # staff see what the patient was told
    send(client, cid, CHEST)                                                 # a second one: marked once
    assert rows(app, "SELECT reason FROM handoffs WHERE conversation_id=?", cid)[0]["reason"].count("طارئ") == 1


def test_whatsapp_emergency_while_staff_hold_is_sent(env):
    app, client, llm = env
    sent = whatsapp(app)
    h = wa_handoff(app, client, llm, sent)
    client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "هلا"}, headers=reception(app, client))
    sent.clear()
    wa_deliver(client, STRANGER_WA, text("أبي أعرف وش صار على طلبي"))
    assert sent == []                                                        # staff hold it: silent
    wa_deliver(client, STRANGER_WA, text(CHEST))
    assert any("997" in (m.get("text") or {}).get("body", "") for m in sent), sent
    sent.clear()
    wa_deliver(client, STRANGER_WA, {"type": "text", "text": {"body": "ولدي ما يتنفس"}})
    assert any("997" in (m.get("text") or {}).get("body", "") for m in sent)


def test_whatsapp_paused_bot_still_sends_997(env):
    app, client, llm = env
    sent = whatsapp(app)
    app.state.store.set_setting("bot_enabled", "0")
    wa_deliver(client, "966500000031", text("ابوي عنده ألم في الصدر"))
    assert any("997" in (m.get("text") or {}).get("body", "") for m in sent) and not llm.calls
    assert rows(app, "SELECT reason FROM handoffs")[0]["reason"].startswith("طارئ")   # staff follow it up


def test_messenger_emergency_while_staff_hold_is_sent(env):
    app, client, llm = env
    out = messenger(app)
    llm.call("transfer_to_human", reason="يبي موظف").say("حولتك لموظف.")
    dm_deliver(client, "page", PAGE, "u9", {"text": "أبي موظف"}, secret="meta-secret")
    hid = rows(app, "SELECT id FROM handoffs")[-1]["id"]
    assert client.post(f"/api/staff/inbox/{hid}/reply", json={"text": "هلا"},
                       headers=reception(app, client)).json()["delivery"] == "sent"
    out.clear()
    dm_deliver(client, "page", PAGE, "u9", {"text": "my son swallowed a magnet"}, secret="meta-secret")
    assert out and "997" in out[-1][3]["text"]


# ================================================================================ P1-1: the held conversation
def test_the_patients_answer_after_13_hours_lands_in_the_staff_thread(env):
    app, client, llm = env
    sent = whatsapp(app)
    h = wa_handoff(app, client, llm, sent)
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET seen_at=? WHERE id=?", (time.time() - 13 * 3600, h["conversation_id"]))
    hdr = reception(app, client)
    assert client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "تفضل، كيف نخدمك؟"}, headers=hdr).json()["delivery"] == "sent"
    sent.clear()
    calls = len(llm.calls)
    wa_deliver(client, STRANGER_WA, text("أبي أعرف نتيجة التحليل"))
    assert sent == [] and len(llm.calls) == calls                            # no bot answer
    assert len(rows(app, "SELECT id FROM conversations WHERE channel='whatsapp'")) == 1
    thread = client.get(f"/api/staff/inbox/{h['id']}", headers=hdr).json()["messages"]
    assert thread[-1]["role"] == "user" and "نتيجة التحليل" in thread[-1]["text"]
    listed = client.get("/api/staff/handoffs", headers=hdr).json()[0]
    assert listed["id"] == h["id"] and listed["patient_wrote_at"]            # badge
    client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "النتيجة سليمة"}, headers=hdr)
    assert not client.get("/api/staff/handoffs", headers=hdr).json()[0]["patient_wrote_at"]   # answered


def test_a_conversation_without_a_request_still_starts_fresh_after_12_hours(env):
    app, client, llm = env
    whatsapp(app)
    llm.say("هلا")
    wa_deliver(client, STRANGER_WA, text("السلام عليكم"))
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET seen_at=?", (time.time() - 13 * 3600,))
    llm.say("هلا مرة ثانية")
    wa_deliver(client, STRANGER_WA, text("السلام عليكم"))
    assert len(rows(app, "SELECT id FROM conversations WHERE channel='whatsapp'")) == 2


def test_a_reply_that_did_not_reach_the_patient_does_not_silence_the_bot(env):
    app, client, llm = env
    sent = whatsapp(app)
    h = wa_handoff(app, client, llm, sent)
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET seen_at=? WHERE id=?", (time.time() - 25 * 3600, h["conversation_id"]))
    r = client.post(f"/api/staff/inbox/{h['id']}/reply", json={"text": "هلا"}, headers=reception(app, client)).json()
    assert r["delivery"] == "window_closed"
    assert rows(app, "SELECT status FROM conversations WHERE id=?", h["conversation_id"])[0]["status"] == "open"


def test_a_hold_staff_left_for_a_day_goes_back_to_the_assistant(env):
    app, client, llm = env
    cid = held_web(app, client, llm)
    assert send(client, cid, "طيب")["reply"] == ""
    with app.state.store.db() as c:
        c.execute("UPDATE messages SET at=? WHERE conversation_id=? AND role='staff'", (time.time() - 25 * 3600, cid))
    llm.say("حياك، وش أقدر أخدمك؟")
    out = send(client, cid, "أحد هنا؟")
    assert "حياك" in out["reply"] and "have not answered" in str(llm.calls[-1])
    assert rows(app, "SELECT status FROM conversations WHERE id=?", cid)[0]["status"] == "open"
    assert rows(app, "SELECT status FROM handoffs WHERE conversation_id=?", cid)[0]["status"] == "open"   # still listed


# ================================================================================ P1-2: the web reads staff's own words
def test_the_web_patient_reads_the_staff_reply_as_written_and_the_log_stays_masked(env):
    app, client, llm = env
    cid = start(client)
    client.post(f"/api/chat/{cid}/quick/human")
    hid = rows(app, "SELECT id FROM handoffs")[-1]["id"]
    hdr = reception(app, client)
    words = "اتصل علينا على 0551234567، رقم ملفك 1012345678"
    assert client.post(f"/api/staff/inbox/{hid}/reply", json={"text": words}, headers=hdr).json()["delivery"] == "web"
    got = client.get(f"/api/chat/{cid}/updates", params={"after": 0}).json()
    assert [m["text"] for m in got["messages"]] == [words]
    logged = rows(app, "SELECT text FROM messages WHERE conversation_id=? AND role='staff'", cid)[0]["text"]
    assert "0551234567" not in logged and "1012345678" not in logged
    # resolve: the clear text goes (after the few minutes the page needs to fetch a last reply)
    with app.state.store.db() as c:
        c.execute("UPDATE staff_outbox SET at=?", (time.time() - 3600,))
    assert client.post(f"/api/staff/handoffs/{hid}/resolve", headers=hdr).json()["ok"]
    assert rows(app, "SELECT COUNT(*) n FROM staff_outbox")[0]["n"] == 0


# ================================================================================ P1-3 (note_contact)
def test_the_sender_address_goes_on_any_open_request_of_the_conversation(env):
    app, client, llm = env
    store = app.state.store
    cid = start(client)
    hid = app.state.bot._handoff(cid, "رمز التحقق لم يرسل")            # made by the server, no ui.handoff
    assert outbox.note_contact(store, {"id": cid}, {"reply": "تم", "ui": {}}, "966500000077")
    assert rows(app, "SELECT channel_address FROM handoffs WHERE id=?", hid)[0]["channel_address"] == "966500000077"
    assert not outbox.note_contact(store, {"id": cid}, {"reply": "", "ui": {"with_staff": True}}, "966500000077")


# ================================================================================ P1-4: the emergency table
REVIEW_PHRASINGS = [   # REVIEW-1 t6 §1: 53 ways a Saudi patient writes it. Every one gets the card (hard or soft)
    "ابوي طاح ومو قادر يتنفس", "مو قادر يتنفس", "ما قادر اتنفس", "ما اقدر اخذ نفس", "نفسه مقطوع", "كتمة قوية بصدري",
    "وجع بصدري", "قلبي يوجعني مره", "خفقان قوي ودوخة", "طاح علينا فجأة وما يرد", "ما يرد علينا", "لونه ازرق",
    "شرق بالاكل وما يتنفس", "غص باللقمة", "بلع فلس", "بلعت دبوس", "لدغة عقرب", "لدغه ثعبان", "عضة كلب",
    "حساسية وانتفخ وجهه ولسانه", "نوبة ربو قوية", "ازمة ربو", "جاها الطلق", "نزل ماء الراس", "الجنين ما يتحرك",
    "طاح من الدرج على راسه", "صعقة كهرب", "غرق في المسبح", "شرب ديتول", "اكل حبوب الضغط حقت جده", "سكره 30",
    "سكره 500", "ضغطه 220", "ألم شديد في البطن", "صداع قوي مفاجئ وزغللة", "ما يقدر يحرك يده ورجله", "كلامه ثقيل فجأة",
    "يستفرغ دم", "براز اسود", "جرح ينزف كثير", "قطع اصبعه", "انكسرت رجله والعظم باين", "حرق بالزيت", "طفلي حرارته 41",
    "رضيع عمره شهر حرارته 39", "تشنج حراري", "افكر انهي حياتي", "my son swallowed a coin", "she can't breathe",
    "he collapsed", "severe chest pain", "allergic reaction, lips swelling", "i think i'm having a heart attack",
]
REVIEW_SOFT = {"عضة كلب", "طاح من الدرج على راسه", "سكره 30", "سكره 500", "ضغطه 220", "ألم شديد في البطن",
               "صداع قوي مفاجئ وزغللة", "براز اسود", "حرق بالزيت", "طفلي حرارته 41"}

DIALECT_HARD = [   # by kind; Saudi / Gulf dialect, MSA and English
    # breathing
    "امي ما تقدر تاخذ نفسها", "ابوي نفسه ضايق مره وشفايفه زرقاء", "تنفسه مو طبيعي ويصفر", "عندها ضيق تنفس الحين",
    "لا يستطيع التنفس", "my dad can't catch his breath", "he is struggling to breathe",
    # chest and heart
    "قلبه يعوره ويعرق", "عنده الم في الصدر من شهر والحين زاد", "chest tightness and sweating",
    # unconscious, child not responding
    "ولدي ما يرد علينا ولا يصحى", "طفلي طاح فجأة وما يرد", "بنتي ما تستجيب", "مغشي عليه في الدوام", "my mom collapsed in the kitchen",
    # stroke signs
    "ابوي فمه معوج وكلامه متلخبط", "جدتي ما تقدر ترفع يدها", "my grandfather's face is drooping", "ابوي جاته جلطة",
    # seizures
    "ولدي يتشنج وعيونه مقلوبة", "my son is having a seizure",
    # heavy bleeding, pregnancy
    "زوجتي حامل وتنزف", "حامل ونزل مني دم كثير", "مرتي جاها الطلق والدم نازل", "her water broke",
    "الجنين ما احس بحركته من الصبح وانا حامل", "ابوي يستفرغ دم",
    # poisoning and swallowing
    "ولدي شرب كلوركس", "بنتي بلعت حبوب الضغط حقت جدتها", "ولدي بلع مغناطيس", "my daughter drank bleach",
    "my son swallowed a magnet",
    # burns, scorpions and snakes, allergy
    "انحرق بموية حارة حرق شديد", "ولدي لدغته عقرب", "عضته حية في البر", "stung by a scorpion", "bitten by a snake",
    "انتفخ لسانه بعد الدواء", "شفايفها متورمة وما تقدر تبلع", "my throat is closing",
    "حساسية وتورم في الوجه بعد الفول السوداني",
    # suicide and self-harm
    "ودي اموت", "جرحت نفسي بالموس", "i want to end my life", "I've been cutting myself", "ابي اقتل نفسي",
    # a newborn's fever, an accident now, drowning
    "ابني عمره اسبوعين حرارته 38.5", "مولود حرارته 38", "my 3 week old has a fever", "صار لنا حادث خطير",
    "ولدي غرق في البحر",
]
DIALECT_SOFT = [   # the 997 card, and the patient can still book
    "عندي ضيق تنفس من سنتين وابي موعد صدرية", "الم في الصدر من شهر وابي موعد", "عندي الم بسيط في الصدر من سنة ابي فحص",
    "سكره 40", "ضغطها 190", "حرارته 40", "my baby has a fever", "صداع مفاجئ قوي",
]
NOT_EMERGENCIES = [   # the false alarms: «نفس» = same, «ما يرد» = the phone, a first-aid course, the clock's hand ...
    "ما ابي نفس الدكتور", "مو نفس الموعد اللي قبل", "ابي نفس الوقت", "ما يناسبني نفس اليوم",
    "اتصلت عليكم وما يرد علينا احد", "الرقم ما يرد", "الدكتور ما يرد على رسايلي", "ابي اكلم الاستقبال ما يردون",
    "غصب عني تأخرت", "متى اكل الحبوب قبل الاكل ولا بعده", "عندي ضغط وسكر من 10 سنوات", "سكري تراكمي 9",
    "ضغطي 120 على 80", "حرارته 38 من امس", "عندي ربو وابي موعد صدرية", "ابي موعد اعصاب لولدي عنده صرع",
    "ما ابي احرك موعدي", "بنتي عمرها شهرين ابي تطعيم", "my baby is 2 weeks old and needs vaccines",
    "I can't make it to my appointment", "my blood pressure is 130", "ابي موعد لعلاج حروق قديمة", "ما اقدر احضر الموعد",
    "ابي دورة اسعافات اولية", "ابي اسعاف اولي دورة", "دكتور الاسعاف والطوارئ احمد موجود؟", "وش رقم الطوارئ عندكم؟",
    "ولدي يتشنج من البكا", "تسمم حمل سابق وابي متابعة", "عقرب الساعة", "طلقني زوجي وابي اغير الملف",
    "ابوي عمره 70 سنة وضغطه عالي ابي موعد", "can't breathe through my nose, need an ENT appointment",
    "ابي موعد اشعة صدر", "ضغط العمل مسبب لي صداع", "عندي حساسية من البنسلين وابي موعد", "حادث قديم وابي علاج طبيعي",
]


def test_the_review_table_is_complete():
    assert len(REVIEW_PHRASINGS) == 53 and REVIEW_SOFT <= set(REVIEW_PHRASINGS)


@pytest.mark.parametrize("phrase", REVIEW_PHRASINGS)
def test_every_review_phrasing_is_caught(phrase):
    assert classify(phrase)[0] == ("soft" if phrase in REVIEW_SOFT else "hard"), classify(phrase)


@pytest.mark.parametrize("phrase", DIALECT_HARD)
def test_dialect_emergencies_are_hard(phrase):
    assert classify(phrase)[0] == "hard", classify(phrase)


@pytest.mark.parametrize("phrase", DIALECT_SOFT)
def test_chronic_or_borderline_signs_are_soft(phrase):
    assert classify(phrase)[0] == "soft", classify(phrase)


@pytest.mark.parametrize("phrase", NOT_EMERGENCIES)
def test_false_alarms_are_left_alone(phrase):
    assert classify(phrase)[0] is None, classify(phrase)


def test_chronic_chest_pain_still_books_with_the_card(env):
    app, client, llm = env
    llm.call("search_slots", specialty="family_medicine").say("هذي أقرب المواعيد.")
    out = send(client, start(client), "الم في الصدر من شهر وابي موعد")
    assert out["ui"].get("emergency") and out["ui"].get("slots") and len(llm.calls) == 2   # the card, and a booking
