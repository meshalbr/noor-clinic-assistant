"""The joins between the upgrade packages: a slot is offered only when it can be booked, a clinic's own specialty reads
by its name everywhere, the phone and the hours button follow the calendar, the WhatsApp buttons follow the clinic's
booking rules, and the dashboard counts what the desk records."""

import time
from datetime import timedelta

from conftest import start, verify_as
from test_doctor_choice import add_doctor, day
from test_inbox import phone as phone_engine
from test_inbox import rows
from test_phone import twilio
from test_reminders import ME_WA, rem, tap  # noqa: F401  (WhatsApp reminders fixture)
from test_reminders import book as book_ahead
from test_staff_and_library import login, make_user

from assistant.ai import i18n
from assistant.clinic_tools import calendar, search, tools
from assistant.clinic_tools.tools import Book, JoinWaitlist, SearchSlots
from assistant.core.store import now_riyadh

ABDULLAH = "1012345678"


def ctx_of(app, cid):
    bot = app.state.bot
    return bot._ctx(bot._load(cid))


# ------------------------------------------------------------------------------------- search = what can be booked
def test_slots_inside_the_notice_time_or_past_the_horizon_are_not_offered(env):
    app, client, llm = env
    cfg = app.state.deps.cfg
    soon = (now_riyadh() + timedelta(minutes=40)).strftime("%Y-%m-%d %H:%M")
    far = f"{day(cfg.policy('booking_horizon_days') + 2)} 10:00"
    later = f"{day(3)} 10:00"
    add_doctor(app, "د. رهف الغامدي", "nutrition", starts=[soon, later, far])
    ctx = ctx_of(app, start(client))
    found = lambda: [s["start"] for s in tools.search_slots(ctx, SearchSlots(specialty="nutrition", doctor="رهف"))["slots"]]
    assert found() == [soon, later]                                        # the horizon: never offered
    cfg.raw["policies"]["min_lead_minutes"] = 60
    assert found() == [later]                                              # inside the notice time: not offered
    with app.state.store.db() as c:
        soon_id = c.execute("SELECT id FROM slots WHERE start=?", (soon,)).fetchone()[0]
    assert search.tapped_slot(ctx, soon_id) is None                       # and a tap on it is not taken
    listed = search.list_doctors(ctx, tools.ListDoctors(specialty="nutrition"))["doctors"]
    assert [d["next_free"] for d in listed if d["name"] == "د. رهف الغامدي"] == [tools.day_label(later)]


# ------------------------------------------------------------------------------------- a clinic's own specialty
def test_a_clinics_own_specialty_reads_by_name_on_the_card_and_joins_the_waiting_list(env):
    app, client, llm = env
    bot = app.state.bot
    bot.config.raw["clinic"]["specialties_extra"] = [{"id": "orthodontics", "ar": "تقويم أسنان", "en": "orthodontics"},
                                                     {"id": "laser_hair", "ar": "ليزر"}]
    bot.refresh()
    assert "orthodontics" in bot.tool_schemas["join_waitlist"]["function"]["parameters"]["properties"]["specialty"]["enum"]
    did = add_doctor(app, "د. ريم العتيبي", "orthodontics", branch="aqrabiya", starts=[f"{day(2)} 10:00"])
    cid = start(client)
    verify_as(client, llm, cid, ABDULLAH)
    ctx = ctx_of(app, cid)
    with app.state.store.db() as c:
        sid = c.execute("SELECT id FROM slots WHERE doctor_id=?", (did,)).fetchone()[0]
    summary = tools.check_book(ctx, Book(patient_id=ctx.verified_patient_id, slot_id=sid, reason="تقويم"))
    assert summary.startswith("حجز موعد تقويم أسنان مع د. ريم العتيبي") and "orthodontics" not in summary
    names_en = search.specialties_en(bot.config)
    assert i18n.summary_en(summary, names_en).startswith("Book an orthodontics appointment with")
    assert names_en["ليزر"] == "laser hair" and names_en["أسنان"] == "dental"   # no `en`: the code in words
    out = tools.join_waitlist(ctx, JoinWaitlist(patient_id=ctx.verified_patient_id, specialty="تقويم أسنان",
                                                doctor="الدكتورة ريم", branch="العقربيه"))
    assert out["status"] == "added"
    assert rows(app, "SELECT specialty, doctor_id, branch FROM waitlist") == [
        {"specialty": "orthodontics", "doctor_id": did, "branch": "aqrabiya"}]
    try:
        tools.join_waitlist(ctx, JoinWaitlist(patient_id=ctx.verified_patient_id, specialty="laser"))
        raise AssertionError("an unknown specialty is refused")
    except tools.ToolError as e:
        assert e.code == "unknown_specialty"


# ------------------------------------------------------------------------------------- the calendar everywhere
def _close_today(app, reason="إجازة العيد"):
    store, today = app.state.store, now_riyadh().date().isoformat()
    calendar.ensure(store)
    with store.db() as c:
        return c.execute("INSERT INTO closures(date_from, date_to, scope, ref, reason) VALUES (?,?, 'clinic', NULL, ?)",
                         (today, today, reason)).lastrowid


def test_no_phone_transfer_on_a_clinic_closure_day(env, monkeypatch):
    app, client, llm = env
    phone_engine(app, monkeypatch)
    app.state.deps.cfg.clinic["opening"] = {d: [["00:00", "24:00"]] for d in ("sat", "sun", "mon", "tue", "wed", "thu", "fri")}
    cid = _close_today(app)
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CE1", "From": "+966500000001"})
    llm.call("transfer_to_human", reason="يبي موظف").say("أحولك لموظف.")
    r = twilio(client, "/api/phone/twilio/turn", {"CallSid": "CE1", "SpeechResult": "أبي أكلم موظف"})
    assert "<Dial" not in r.text and "بيتصل عليك" in r.text             # Eid: nobody at reception, a call-back
    with app.state.store.db() as c:
        c.execute("DELETE FROM closures WHERE id=?", (cid,))
    twilio(client, "/api/phone/twilio/voice", {"CallSid": "CE2", "From": "+966500000003"})
    llm.call("transfer_to_human", reason="يبي موظف").say("أحولك لموظف.")
    assert "<Dial" in twilio(client, "/api/phone/twilio/turn", {"CallSid": "CE2", "SpeechResult": "أبي أكلم موظف"}).text


def test_the_hours_button_says_the_closures_like_the_hours_article(env):
    app, client, llm = env
    _close_today(app, "اليوم الوطني")
    cid = start(client)
    reply = client.post(f"/api/chat/{cid}/quick/hours").json()["reply"]
    assert reply.startswith(app.state.deps.cfg.clinic["hours"]) and "اليوم الوطني" in reply and "مغلقة" in reply


# ------------------------------------------------------------------------------------- WhatsApp buttons and the rules
def test_a_late_cancel_button_hands_the_patient_to_staff(rem):
    app, client, llm, out, store, me = rem
    aid, _ = book_ahead(store, me, 5)                    # 5 h ahead: inside the 24 h notice; late_cancel: handoff
    tap(client, ME_WA, f"rem|{aid}|no")
    texts = [m["text"]["body"] for m in out if m.get("type") == "text"]
    assert any("حولت طلبك لموظف" in t for t in texts) and not any(m.get("type") == "interactive" for m in out)
    h = rows(app, "SELECT category, channel_address, reason FROM handoffs")
    assert len(h) == 1 and h[0]["category"] == "late" and h[0]["channel_address"] == ME_WA and str(aid) in h[0]["reason"]
    assert rows(app, "SELECT status FROM appointments WHERE id=?", aid)[0]["status"] == "booked"


def test_a_series_specialty_offer_books_a_second_visit_instead_of_moving(rem):
    app, client, llm, out, store, me = rem
    app.state.deps.cfg.raw["policies"]["multi_visit_specialties"] = ["dentistry"]
    book_ahead(store, me, 70)                            # the patient's own dentistry visit
    _, freed = book_ahead(store, 2, 50)                  # someone else's, then cancelled
    with store.db() as c:
        eid = c.execute("INSERT INTO waitlist(patient_id, specialty, created_at) VALUES (?, 'dentistry', ?)", (me, time.time())).lastrowid
        c.execute("UPDATE slots SET booked=0 WHERE id=?", (freed,))
        c.execute("UPDATE appointments SET status='cancelled' WHERE slot_id=?", (freed,))
        c.execute("INSERT INTO freed_slots(slot_id, at) VALUES (?,?)", (freed, time.time()))
    assert app.state.reminders.run_once()["offers"] == 1
    tap(client, ME_WA, f"wl|{eid}|{freed}")
    card = next(m for m in reversed(out) if m.get("type") == "interactive")
    assert "حجز موعد" in card["interactive"]["body"]["text"]           # a second visit, not «تغيير موعد»


# ------------------------------------------------------------------------------------- wiring and the dashboard
def test_reminders_use_the_apps_one_sms_client(env):
    app, client, llm = env
    assert app.state.reminders.sms is app.state.sms


def test_todays_count_includes_visits_already_arrived_or_done(env):
    app, client, llm = env
    store = app.state.store
    today = now_riyadh().date().isoformat()
    make_user(app, "boss", "owner")
    hdr = login(client, "boss")
    before = client.get("/api/staff/overview", headers=hdr).json()["appointments_today"]
    did = add_doctor(app, "د. منى السالم", "nutrition", starts=[f"{today} 00:01", f"{today} 00:02", f"{today} 00:03"])
    with store.db() as c:
        for (sid,), status in zip(c.execute("SELECT id FROM slots WHERE doctor_id=? ORDER BY start", (did,)).fetchall(),
                                  ("arrived", "done", "cancelled")):
            c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason) VALUES (1, ?, ?, 'x')", (sid, status))
    assert client.get("/api/staff/overview", headers=hdr).json()["appointments_today"] == before + 2
