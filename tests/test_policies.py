"""The clinic's booking rules come from `policies:` (clinic_tools/policy.py); the defaults are the old fixed rules."""

from datetime import timedelta
from pathlib import Path

import pytest

from assistant.ai import i18n
from assistant.ai.actions import done_message
from assistant.clinic_setup import HORIZON_DAYS
from assistant.clinic_tools.tools import (AppointmentId, Book, Ctx, Reschedule, ToolError, check_book, check_cancel,
                                          check_reschedule, execute_book, execute_cancel)
from assistant.core.store import now_riyadh
from conftest import send, start, verify_as

ROOT = Path(__file__).resolve().parents[1]


def ctx(app, patient_ids=(1, 6), staff=False):
    d = app.state.deps
    return Ctx(d.store, d.cfg, d.library, "test", now_riyadh(), patient_ids[0], list(patient_ids), app.state.bot.branch_names,
               staff=staff)


def set_policy(app, **values):
    app.state.deps.cfg.raw["policies"].update(values)


def slot(app, doctor_id, start, booked=0) -> int:
    s = start if isinstance(start, str) else start.strftime("%Y-%m-%d %H:%M")
    with app.state.store.db() as c:
        c.execute("INSERT OR IGNORE INTO slots(doctor_id, start, booked) VALUES (?,?,?)", (doctor_id, s, booked))
        c.execute("UPDATE slots SET booked=? WHERE doctor_id=? AND start=?", (booked, doctor_id, s))
        return c.execute("SELECT id FROM slots WHERE doctor_id=? AND start=?", (doctor_id, s)).fetchone()[0]


def appointment(app, patient_id, doctor_id, start, status="booked") -> int:
    sid = slot(app, doctor_id, start, booked=1 if status == "booked" else 0)
    with app.state.store.db() as c:
        return c.execute("INSERT INTO appointments(patient_id, slot_id, status) VALUES (?,?,?)", (patient_id, sid, status)).lastrowid


def patient(app, birth, pid=50, guardian=None):
    with app.state.store.db() as c:
        c.execute("INSERT INTO patients(id, national_id, name, phone, birth_date, guardian_id) VALUES (?,?,?,?,?,?)",
                  (pid, f"10000000{pid:02d}", f"مراجع {pid}", "0550000000", birth, guardian))
    return pid


def refused(fn, *args) -> ToolError:
    with pytest.raises(ToolError) as e:
        fn(*args)
    return e.value


def soon(hours=0, minutes=0):
    return now_riyadh() + timedelta(hours=hours, minutes=minutes)


# ------------------------------------------------------------------------------------------------ cancel window
def test_cancel_window_follows_the_setting(env):
    app, client, llm = env
    aid = appointment(app, 1, 6, soon(hours=3))
    assert refused(check_cancel, ctx(app), AppointmentId(appointment_id=aid)).code == "policy_late_cancel"   # 24 h default
    set_policy(app, change_min_hours=2)
    assert "إلغاء موعد" in check_cancel(ctx(app), AppointmentId(appointment_id=aid))
    set_policy(app, change_min_hours=4, late_cancel="refuse")
    e = refused(check_cancel, ctx(app), AppointmentId(appointment_id=aid))
    assert e.code == "policy_24h" and "Less than 4 hours" in e.message
    assert check_cancel(ctx(app, staff=True), AppointmentId(appointment_id=aid))   # reception may still do it


def test_late_cancel_modes(env):
    app, client, llm = env
    aid = appointment(app, 1, 6, soon(hours=3))
    set_policy(app, late_cancel="refuse")
    assert refused(check_cancel, ctx(app), AppointmentId(appointment_id=aid)).code == "policy_24h"
    set_policy(app, late_cancel="handoff")
    e = refused(check_cancel, ctx(app), AppointmentId(appointment_id=aid))
    assert e.code == "policy_late_cancel" and "transfer_to_human" in e.message and str(aid) in e.message
    new = slot(app, 6, soon(hours=5))
    assert refused(check_reschedule, ctx(app), Reschedule(appointment_id=aid, new_slot_id=new)).code == "policy_late_cancel"
    set_policy(app, late_cancel="allow")                       # a late cancel is recorded and the slot goes back on offer
    with app.state.store.tx() as c:
        out = execute_cancel(c, ctx(app), AppointmentId(appointment_id=aid))
    assert out["status"] == "late_cancel"
    with app.state.store.db() as c:
        assert c.execute("SELECT status FROM appointments WHERE id=?", (aid,)).fetchone()[0] == "late_cancel"
        sid = c.execute("SELECT slot_id FROM appointments WHERE id=?", (aid,)).fetchone()[0]
        assert c.execute("SELECT booked FROM slots WHERE id=?", (sid,)).fetchone()[0] == 0
        assert c.execute("SELECT 1 FROM freed_slots WHERE slot_id=?", (sid,)).fetchone()
    # moving inside the window is never "allowed" by the late-cancel rule: staff decide
    aid2 = appointment(app, 1, 7, soon(hours=4))
    assert refused(check_reschedule, ctx(app), Reschedule(appointment_id=aid2, new_slot_id=slot(app, 7, soon(hours=6)))).code == "policy_late_cancel"


def test_late_cancel_in_the_chat_tells_the_model_to_hand_off(env):
    app, client, llm = env
    aid = appointment(app, 1, 6, soon(hours=3))
    cid = start(client)
    verify_as(client, llm, cid, "1012345678")
    llm.call("cancel_appointment", appointment_id=aid).say("حولتك لموظف.")
    out = send(client, cid, "أبي ألغي موعدي اليوم")
    tool = [m for m in llm.calls[-1] if m.get("role") == "tool"][-1]["content"]
    assert "policy_late_cancel" in tool and "transfer_to_human" in tool and not out["ui"].get("action")


# ------------------------------------------------------------------------------------------------ who may book what
def test_age_limit_from_settings(env):
    app, client, llm = env
    peds = slot(app, 5, soon(hours=50))
    assert refused(check_book, ctx(app, (5, 7)), Book(patient_id=5, slot_id=peds, reason="x")).code == "policy_age"
    assert check_book(ctx(app, (5, 7)), Book(patient_id=7, slot_id=peds, reason="x"))     # 12 years old
    set_policy(app, age_limits={"pediatrics": {"max": 10}, "dermatology": {"min": 16}})
    e = refused(check_book, ctx(app, (5, 7)), Book(patient_id=7, slot_id=peds, reason="x"))
    assert e.code == "policy_age" and "under 11" in e.message
    derm = slot(app, 2, soon(hours=52))
    assert "aged 16 or more" in refused(check_book, ctx(app, (5, 7)), Book(patient_id=7, slot_id=derm, reason="x")).message
    assert check_book(ctx(app, (5, 7)), Book(patient_id=5, slot_id=derm, reason="x"))
    set_policy(app, age_limits={})
    assert check_book(ctx(app, (5, 7)), Book(patient_id=5, slot_id=peds, reason="x"))     # no limit: anyone


def test_series_specialty_allows_a_second_booking(env):
    app, client, llm = env
    second = slot(app, 2, soon(hours=80).replace(minute=37))   # patient 1 already has a dermatology visit (demo); :37 never meets it
    e = refused(check_book, ctx(app), Book(patient_id=1, slot_id=second, reason="x"))
    assert e.code == "policy_one_per_specialty" and "reschedule_appointment" in e.message
    set_policy(app, multi_visit_specialties=["dermatology"])
    assert check_book(ctx(app), Book(patient_id=1, slot_id=second, reason="جلسة ثانية"))
    set_policy(app, multi_visit_specialties=[], one_active_per_specialty=False)
    assert check_book(ctx(app), Book(patient_id=1, slot_id=second, reason="x"))


def test_same_patient_cannot_hold_two_visits_at_one_time(env):
    app, client, llm = env
    at = (soon(hours=60)).replace(minute=0)
    appointment(app, 2, 6, at)                                  # family medicine, 30 minutes
    same = slot(app, 7, at)
    e = refused(check_book, ctx(app, (2,)), Book(patient_id=2, slot_id=same, reason="x"))
    assert e.code == "policy_overlap" and "same time" in e.message
    assert refused(check_book, ctx(app, (2,)), Book(patient_id=2, slot_id=slot(app, 8, at + timedelta(minutes=15)), reason="x")).code == "policy_overlap"
    assert check_book(ctx(app, (2,)), Book(patient_id=2, slot_id=slot(app, 9, at + timedelta(minutes=30)), reason="x"))
    assert check_book(ctx(app, (3,)), Book(patient_id=3, slot_id=same, reason="x"))      # another patient: fine


def test_slots_inside_the_lead_time_are_not_bookable(env):
    app, client, llm = env
    near, later = slot(app, 7, soon(minutes=30)), slot(app, 7, soon(minutes=90))
    two_minutes = slot(app, 8, soon(minutes=2))
    assert check_book(ctx(app, (3,)), Book(patient_id=3, slot_id=two_minutes, reason="x"))   # default 0: as before
    set_policy(app, min_lead_minutes=60)
    e = refused(check_book, ctx(app, (3,)), Book(patient_id=3, slot_id=near, reason="x"))
    assert e.code == "slot_too_soon" and "60 minutes" in e.message
    assert check_book(ctx(app, (3,)), Book(patient_id=3, slot_id=later, reason="x"))
    assert check_book(ctx(app, (3,), staff=True), Book(patient_id=3, slot_id=near, reason="x"))   # reception: walk-in


def test_no_show_limit_sends_the_booking_to_staff(env):
    app, client, llm = env
    for days in (10, 40):
        appointment(app, 3, 6, soon(hours=-24 * days), status="no_show")
    appointment(app, 3, 6, soon(hours=-24 * 100), status="no_show")   # older than 90 days: not counted
    free = slot(app, 7, soon(hours=50))
    assert check_book(ctx(app, (3,)), Book(patient_id=3, slot_id=free, reason="x"))           # 0 = off (default)
    set_policy(app, no_show_limit=3)
    assert check_book(ctx(app, (3,)), Book(patient_id=3, slot_id=free, reason="x"))           # only 2 in 90 days
    set_policy(app, no_show_limit=2)
    e = refused(check_book, ctx(app, (3,)), Book(patient_id=3, slot_id=free, reason="x"))
    assert e.code == "policy_no_show" and "transfer_to_human" in e.message
    assert check_book(ctx(app, (3,), staff=True), Book(patient_id=3, slot_id=free, reason="x"))


# ------------------------------------------------------------------------------------------------ texts
def test_confirmation_text_uses_the_arrive_early_setting(env):
    app, client, llm = env
    out = {"day": "السبت 2026-12-05 الساعة 09:00", "doctor": "د. س", "branch": "فرع الراكة", "appointment_id": 7}
    base = "تم حجز موعدك ✅ السبت 2026-12-05 الساعة 09:00 مع د. س في فرع الراكة. رقم الموعد 7."
    for minutes, ar, en in ((15, " احضر قبل الموعد بربع ساعة.", " Please arrive 15 minutes early."),
                            (30, " احضر قبل الموعد بنص ساعة.", " Please arrive 30 minutes early."),
                            (45, " احضر قبل الموعد بـ45 دقيقة.", " Please arrive 45 minutes early."), (0, "", "")):
        text = done_message("book_appointment", {**out, "arrive_early": minutes})
        assert text == base + ar
        assert i18n.to_en(text) == "Your appointment is booked ✅ Saturday 2026-12-05 at 09:00 with د. س at فرع الراكة. Appointment number 7." + en
    set_policy(app, arrive_early_minutes=30)
    sid = slot(app, 7, soon(hours=50))
    with app.state.store.tx() as c:
        res = execute_book(c, ctx(app, (3,)), Book(patient_id=3, slot_id=sid, reason="x"))
    assert "بنص ساعة" in done_message("book_appointment", res)
    assert i18n.to_en("ما يمكن التغيير قبل الموعد بأقل من 6 ساعة.") == "Changes are not possible less than 6 hours before the appointment."


def test_defaults_equal_the_old_rules(env):
    app, client, llm = env
    p = app.state.deps.cfg.raw["policies"]
    assert (p["change_min_hours"], p["min_lead_minutes"], p["booking_horizon_days"], p["arrive_early_minutes"]) == (24, 0, 21, 15)
    assert HORIZON_DAYS == 21
    late, ok = appointment(app, 1, 6, soon(hours=23)), appointment(app, 1, 7, soon(hours=25))
    refused(check_cancel, ctx(app), AppointmentId(appointment_id=late))                     # under 24 h: not by the patient
    assert check_cancel(ctx(app), AppointmentId(appointment_id=ok))
    visit = soon(hours=72)
    fourteen = patient(app, (visit - timedelta(days=365 * 14 + 10)).date().isoformat(), 50, guardian=1)
    thirteen = patient(app, (visit - timedelta(days=365 * 14 - 10)).date().isoformat(), 51, guardian=1)
    peds = slot(app, 5, visit)
    assert refused(check_book, ctx(app, (1, 50, 51)), Book(patient_id=fourteen, slot_id=peds, reason="x")).message == \
        "Pediatrics is only for patients under 14 on the day of the visit."
    assert check_book(ctx(app, (1, 50, 51)), Book(patient_id=thirteen, slot_id=peds, reason="x"))
    assert refused(check_book, ctx(app), Book(patient_id=1, slot_id=slot(app, 2, soon(hours=90)), reason="x")).code == "policy_one_per_specialty"
    assert check_book(ctx(app, (3,)), Book(patient_id=3, slot_id=slot(app, 8, soon(minutes=2)), reason="x"))
    assert done_message("book_appointment", {"day": "d", "doctor": "x", "branch": "b", "appointment_id": 1, "arrive_early": 15}) \
        == "تم حجز موعدك ✅ d مع x في b. رقم الموعد 1. احضر قبل الموعد بربع ساعة."
    # the fixed rules are gone from the code: they live in the settings
    for f in ("assistant/clinic_tools/tools.py", "assistant/ai/actions.py", "assistant/ai/agent.py"):
        src = (ROOT / f).read_text(encoding="utf-8")
        for literal in ("< 24", ">= 14", "ربع ساعة", "24 ساعة", "جمعه"):
            assert literal not in src, (f, literal)
