"""REVIEW-1 package D: channels, reports and the one error-text map (P2-1, P2-3, P2-4, P2-12, P2-13, P2-15)."""

import time
from pathlib import Path

from conftest import send, start, verify_as
from test_doctor_choice import NAMES, add_doctor, day
from test_meta_dm import PAGE, dm  # noqa: F401  (Messenger fixture)
from test_meta_dm import deliver as dm_deliver
from test_staff_and_library import login, make_user
from test_whatsapp import STRANGER_WA, text, wa  # noqa: F401  (WhatsApp fixture)
from test_whatsapp import deliver as wa_deliver

from assistant.ai import i18n
from assistant.channels import meta_dm, whatsapp

CLINIC = {"name": "x", "emergency": "997"}


# ------------------------------------------------------------------------------------- P2-1, P2-15: quick buttons
def test_quick_button_without_the_fact_offers_staff_in_the_patients_language(env):
    app, client, _ = env
    app.state.deps.cfg.clinic["prices"] = []                 # a new clinic that has not filled in its prices
    cid = start(client)
    r = client.post(f"/api/chat/{cid}/quick/prices").json()
    assert r["reply"] == "ما عندي هالمعلومة الحين، تبي أحولك لموظف؟"
    assert client.post(f"/api/chat/{cid}/quick/prices?lang=en").json()["reply"].startswith("I don't have that information")


def test_quick_talk_to_staff_follows_the_page_or_the_conversation_language(env):
    app, client, _ = env
    phone = app.state.deps.cfg.clinic["phone"]
    cid = start(client)
    assert client.post(f"/api/chat/{cid}/quick/human").json()["reply"].startswith("أبشر، حولتك لموظف")
    en = client.post(f"/api/chat/{cid}/quick/human?lang=en").json()
    assert en["reply"].startswith("Sure, I've transferred you") and phone in en["reply"] and en["ui"]["handoff"]
    cid = start(client)
    with app.state.store.db() as c:
        c.execute("UPDATE conversations SET lang='en' WHERE id=?", (cid,))
    assert client.post(f"/api/chat/{cid}/quick/human").json()["reply"].startswith("Sure")


# ------------------------------------------------------------------------------------- P2-3: one tick
def test_done_message_gets_one_tick_on_whatsapp_and_messenger():
    for done in ("تم حجز موعدك ✅ السبت مع د. سارة في فرع الراكة. رقم الموعد 4.", "✅ تم فتح ملفك"):
        res = {"reply": done, "ui": {"done": "book_appointment"}}
        assert whatsapp.render("966", res, CLINIC)[0]["text"]["body"].count("✅") == 1
        assert meta_dm.render(res, CLINIC)[0]["text"].count("✅") == 1
    res = {"reply": "تم.", "ui": {"done": "x"}}
    assert whatsapp.render("966", res, CLINIC)[0]["text"]["body"] == "✅ تم."


# ------------------------------------------------------------------------------------- P2-4: the 7th doctor
def _seven(app) -> int:
    ids = [add_doctor(app, name, "cardiology", starts=[f"{day(1)} {9 + i:02d}:00", f"{day(2)} {9 + i:02d}:00"])
           for i, name in enumerate(NAMES)]
    return ids[6]


def test_seventh_doctor_is_a_tappable_row_on_whatsapp(wa):
    app, client, llm, _, sent = wa
    seventh = _seven(app)
    llm.call("search_slots", specialty="cardiology").say("هذي المواعيد 👇")
    wa_deliver(client, STRANGER_WA, text("أبي موعد قلب"))
    sections = sent[-1]["interactive"]["action"]["sections"]
    assert sections[-1]["title"] == "دكاترة ثانيين" and sections[-1]["rows"][0]["id"] == f"doc|{seventh}"
    assert sum(len(s["rows"]) for s in sections) <= whatsapp.MAX_ROWS
    calls = len(llm.calls)
    wa_deliver(client, STRANGER_WA, {"type": "interactive", "interactive": {"type": "list_reply", "list_reply": {"id": f"doc|{seventh}"}}})
    assert len(llm.calls) == calls                                              # found by code, no model call
    rows = [r for s in sent[-1]["interactive"]["action"]["sections"] for r in s["rows"]]
    assert len(rows) == 2 and all(NAMES[6] in r["description"] for r in rows)


def test_seventh_doctor_is_a_button_on_messenger(dm):
    app, client, llm, _, out = dm
    seventh = _seven(app)
    llm.call("search_slots", specialty="cardiology").say("هذي المواعيد 👇")
    dm_deliver(client, "page", PAGE, "u7", {"text": "أبي موعد قلب"})
    msg = out[-1][3]
    assert {"content_type": "text", "title": NAMES[6], "payload": f"doc|{seventh}"} in msg["quick_replies"]
    assert "دكاترة ثانيين: " + NAMES[6] in msg["text"]
    dm_deliver(client, "page", PAGE, "u7", {"text": NAMES[6], "quick_reply": {"payload": f"doc|{seventh}"}})
    slots = [q for q in out[-1][3]["quick_replies"] if q["payload"].startswith("slot|")]
    assert len(slots) == 2 and NAMES[6] in out[-1][3]["text"]


def test_seventh_doctor_is_a_chip_on_the_web_and_the_tap_books_through_the_note(env):
    app, client, llm = env
    seventh = _seven(app)
    cid = start(client)
    llm.call("search_slots", specialty="cardiology").say("هذي المواعيد 👇")
    out = send(client, cid, "أبي موعد قلب")
    assert seventh in [d["id"] for d in out["ui"]["doctors"]] and NAMES[6] not in {s["doctor"] for s in out["ui"]["slots"]}
    r = client.post(f"/api/chat/{cid}/doctor/{seventh}").json()
    assert r["reply"] == f"مواعيد {NAMES[6]} المتاحة 👇" and {s["doctor"] for s in r["ui"]["slots"]} == {NAMES[6]}
    history = app.state.bot._load(cid)["history"]
    assert f"doctor_id {seventh}" in history and str(r["ui"]["slots"][0]["slot_id"]) in history
    assert client.post(f"/api/chat/{cid}/doctor/99999").json()["reply"] == i18n.refused("not_found")
    with app.state.store.db() as c:                          # staff hold the chat: the tap is their message, no times
        c.execute("UPDATE conversations SET status='staff' WHERE id=?", (cid,))
    assert client.post(f"/api/chat/{cid}/doctor/{seventh}").json()["ui"] == {"with_staff": True}


def test_web_page_handles_the_new_answers():
    js = (Path(__file__).resolve().parents[1] / "web" / "chat.js").read_text(encoding="utf-8")
    assert "ui.with_staff" in js and "وصلت رسالتك لفريق العيادة" in js                  # P2-13
    assert "/doctor/${d.id}" in js and "quick/${id}?lang=${L}" in js                     # P2-4, P2-15


# ------------------------------------------------------------------------------------- P2-12: reports
def test_reports_count_only_kept_bookings_and_taken_offers(env):
    app, client, _ = env
    store, now = app.state.store, time.time()
    with store.db() as c:
        free = [r[0] for r in c.execute("SELECT id FROM slots WHERE booked=0 LIMIT 5")]
        for sid, status in zip(free, ("booked", "cancelled", "no_show", "late_cancel")):
            c.execute("INSERT INTO appointments(patient_id, slot_id, status, source, created_at) VALUES (1,?,?,'assistant',?)",
                      (sid, status, now))
        # patient 2 waited and took the offer of free[4] by moving an older appointment; patient 3's entry is only 'done'
        c.execute("INSERT INTO appointments(patient_id, slot_id, status, source, created_at) VALUES (2,?,'booked','staff',?)",
                  (free[4], now - 86400))
        c.execute("INSERT INTO waitlist(id, patient_id, specialty, created_at, status, offered_at) VALUES "
                  "(1, 2, 'dermatology', ?, 'done', ?), (2, 3, 'dermatology', ?, 'done', ?)", (now, now, now, now))
        c.execute("INSERT INTO waitlist_offers(entry_id, slot_id, at) VALUES (1,?,?), (2,?,?)", (free[4], now, free[0], now))
    make_user(app, "boss", "owner")
    r = client.get("/api/staff/reports?days=30", headers=login(client, "boss")).json()
    assert r["booked_by_assistant"] == 1 and r["slots_refilled"] == 1
    assert r["estimated_value"] == 2 * r["avg_visit_price"]             # the kept booking + the slot refilled by a move


# ------------------------------------------------------------------------------------- one error-text map
def test_every_refusal_reads_right_in_the_chat_in_both_languages(env):
    """policy_overlap, policy_age and slot_too_soon fell to «ما قدرت أنفذ الطلب» before."""
    app, client, llm = env
    for code, row in i18n.REFUSED.items():
        assert i18n.to_en(i18n.refused(code, hours=24)) == row["en"].format(hours=24), code
        assert i18n.refused(code, "desk", hours=24) == row.get("desk", row["ar"]).format(hours=24)
    assert i18n.refused("whatever") == "ما قدرت أنفذ الطلب. أحولك لموظف؟"
    heart = add_doctor(app, "د. قلب", "cardiology", starts=[f"{day(3)} 11:07"])     # not 10:00: a demo visit of patient 1
    bones = add_doctor(app, "د. عظام", "orthopedics", starts=[f"{day(3)} 11:07"])
    with app.state.store.db() as c:
        s1, s2 = (c.execute("SELECT id FROM slots WHERE doctor_id=?", (d,)).fetchone()[0] for d in (heart, bones))
    cid = start(client)
    verify_as(client, llm, cid, "1012345678")
    llm.call("book_appointment", patient_id=1, slot_id=s1, reason="فحص").say("اضغط تأكيد.")
    aid = send(client, cid, "أبي أحجز")["ui"]["action"]["id"]
    with app.state.store.db() as c:                          # meanwhile the desk booked the same time with another doctor
        c.execute("UPDATE slots SET booked=1 WHERE id=?", (s2,))
        c.execute("INSERT INTO appointments(patient_id, slot_id, status, source) VALUES (1,?,'booked','staff')", (s2,))
    r = client.post(f"/api/chat/{cid}/actions/{aid}", json={"accept": True}).json()
    assert r["reply"] == i18n.refused("policy_overlap")
