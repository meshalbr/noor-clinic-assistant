"""Reminder times, quiet hours, language, SMS backup and the waiting list's wishes (assistant/reminders.py, reminder_plan.py,
clinic_tools/waitlist.py), with WhatsApp and the SMS provider simulated and the reminders' clock moved by hand."""

import json
import time
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant.api.app import create_app
from assistant.core.store import now_riyadh
from conftest import FakeLLM, send, start, verify_as

ME, ME_WA = "0500000009", "966500000009"          # the owner's test phone (CODE_TEST_NUMBERS); demo file 1999999999
BASE = datetime.combine(now_riyadh().date() + timedelta(days=2), datetime.min.time()).replace(hour=4, minute=7)   # 04:07 Riyadh (off the demo's whole hours)


@pytest.fixture()
def rs(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_TEST_NUMBERS", ME)
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "rs.db", llm=llm)
    wa = app.state.whatsapp
    wa.enabled, wa.phone_number_id = True, "123"
    out = []
    wa.send = out.append
    r = app.state.reminders
    r.reminder_template, r.note_template, r.waitlist_template = "appointment_reminder", "appointment_note", "slot_available"
    clock = [BASE]
    r.now = lambda: clock[0]
    store = app.state.store
    with store.db() as c:
        me = c.execute("SELECT id FROM patients WHERE national_id='1999999999'").fetchone()[0]
    return app, TestClient(app), llm, out, r, clock, store, me


def book(store, patient_id, start, doctor_id=3):
    with store.db() as c:
        sid = c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (?,?,1)", (doctor_id, start.strftime("%Y-%m-%d %H:%M"))).lastrowid
        aid = c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason) VALUES (?,?, 'booked', 'فحص')", (patient_id, sid)).lastrowid
    return aid, sid


def free_slot(store, start, doctor_id=3):
    """A slot someone just cancelled: free, and queued for the waiting list."""
    with store.db() as c:
        sid = c.execute("INSERT INTO slots(doctor_id, start, booked) VALUES (?,?,0)", (doctor_id, start.strftime("%Y-%m-%d %H:%M"))).lastrowid
        c.execute("INSERT INTO freed_slots(slot_id, at) VALUES (?,?)", (sid, time.time()))
    return sid


def wait(store, patient_id, specialty="dentistry", doctor_id=None, created=None):
    with store.db() as c:
        return c.execute("INSERT INTO waitlist(patient_id, specialty, doctor_id, created_at) VALUES (?,?,?,?)",
                         (patient_id, specialty, doctor_id, created or time.time())).lastrowid


def templates(out):
    return [m for m in out if m.get("type") == "template"]


def payloads(msg):
    return [c["parameters"][0]["payload"] for c in msg["template"]["components"] if c["type"] == "button"]


def test_no_message_in_quiet_hours_and_it_is_sent_when_they_end(rs):
    app, client, llm, out, r, clock, store, me = rs
    r.quiet = ("22:00", "08:00")
    book(store, me, BASE + timedelta(hours=30))          # 36 h before it was 22:00 yesterday: due now, at 04:00
    free_slot(store, BASE + timedelta(hours=50))
    wait(store, me)
    for hour in (0, 1, 3.5):                              # 04:00, 05:00, 07:30: nothing leaves
        clock[0] = BASE + timedelta(hours=hour)
        assert r.run_once() == {"reminders": 0, "offers": 0}
    assert out == []
    with store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM freed_slots").fetchone()[0] == 1   # the freed slot waits too
    clock[0] = BASE + timedelta(hours=4)                  # 08:00: the window opens
    assert r.run_once() == {"reminders": 1, "offers": 1}
    sent = templates(out)
    assert {m["template"]["name"] for m in sent} == {"appointment_reminder", "slot_available"}
    assert payloads(next(m for m in sent if m["template"]["name"] == "appointment_reminder"))[1].endswith("|no")


def test_a_reminder_never_goes_out_after_the_visit(rs):
    app, client, llm, out, r, clock, store, me = rs
    r.quiet, r.steps = ("22:00", "08:00"), [36.0, 3.0]
    book(store, me, BASE + timedelta(hours=2, minutes=30))   # 06:30: its day reminder falls in the quiet hours
    clock[0] = BASE + timedelta(hours=4)                      # 08:00, the visit is over
    assert r.run_once()["reminders"] == 0 and out == []


def test_second_reminder_on_the_day_has_no_buttons(rs):
    app, client, llm, out, r, clock, store, me = rs
    r.steps = [36.0, 3.0]
    aid, _ = book(store, me, BASE + timedelta(hours=30))
    assert r.run_once()["reminders"] == 1
    first = templates(out)[-1]
    assert first["template"]["name"] == "appointment_reminder" and payloads(first) == [f"rem|{aid}|yes", f"rem|{aid}|no"]
    clock[0] = BASE + timedelta(hours=10)                 # 20 h before: nothing new
    assert r.run_once()["reminders"] == 0
    clock[0] = BASE + timedelta(hours=27, minutes=30)     # 2.5 h before
    assert r.run_once()["reminders"] == 1
    second = templates(out)[-1]
    assert second["template"]["name"] == "appointment_note" and payloads(second) == []
    assert r.run_once()["reminders"] == 0                 # each reminder once
    with store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM reminder_log WHERE appointment_id=?", (aid,)).fetchone()[0] == 2


def test_booking_for_tomorrow_still_gets_a_reminder(rs):
    app, client, llm, out, r, clock, store, me = rs
    r.steps = [36.0, 3.0]
    book(store, me, BASE + timedelta(hours=20))           # booked under 24 h ahead: too late for the cancel button
    assert r.run_once()["reminders"] == 0
    clock[0] = BASE + timedelta(hours=17, minutes=30)
    assert r.run_once()["reminders"] == 1
    note = templates(out)[-1]
    assert note["to"] == ME_WA and note["template"]["name"] == "appointment_note" and payloads(note) == []


def test_english_patient_gets_the_english_template(rs):
    app, client, llm, out, r, clock, store, me = rs
    cid = start(client)
    with store.db() as c:
        c.execute("UPDATE conversations SET verified_patient_id=?, lang='en' WHERE id=?", (me, cid))
    book(store, me, BASE + timedelta(hours=30))
    assert r.run_once()["reminders"] == 1
    t = templates(out)[-1]["template"]
    assert t["language"]["code"] == "en"
    day = t["components"][0]["parameters"][1]["text"]
    assert " at " in day and any(w in day for w in ("Saturday", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"))


def test_an_arabic_patient_keeps_the_arabic_template(rs):
    app, client, llm, out, r, clock, store, me = rs
    book(store, me, BASE + timedelta(hours=30))
    r.run_once()
    assert templates(out)[-1]["template"]["language"]["code"] == "ar"


@pytest.fixture()
def with_sms(rs, monkeypatch):
    app, client, llm, out, r, clock, store, me = rs
    for k, v in {"SMS_PROVIDER": "taqnyat", "SMS_SENDER": "AlWaha", "TAQNYAT_TOKEN": "tok", "SMS_TEST_NUMBERS": ME}.items():
        monkeypatch.setenv(k, v)
    from assistant.channels.sms import Sms
    sms_sent = []

    def provider(req):
        sms_sent.append(json.loads(req.content))
        return httpx.Response(201, json={"statusCode": 201})
    r.sms = Sms(app.state.deps.cfg, transport=httpx.MockTransport(provider))
    return rs, sms_sent


def test_sms_when_whatsapp_cannot_send(with_sms):
    (app, client, llm, out, r, clock, store, me), sms_sent = with_sms
    app.state.whatsapp.send = lambda payload: False       # WhatsApp refuses (number not on WhatsApp, template paused ...)
    book(store, me, BASE + timedelta(hours=30))
    book(store, 1, BASE + timedelta(hours=31))            # a seed patient with a made-up number: no SMS either
    assert r.run_once()["reminders"] == 1
    assert len(sms_sent) == 1 and sms_sent[0]["recipients"] == ["966500000009"]
    body = sms_sent[0]["body"]
    assert "تذكير" in body and "د. منى الحربي" in body and "24" in body
    with store.db() as c:
        assert c.execute("SELECT channel FROM reminder_log").fetchone()[0] == "sms"
    assert r.run_once()["reminders"] == 0                 # not again


def test_whatsapp_first_and_no_sms_when_it_worked(with_sms):
    (app, client, llm, out, r, clock, store, me), sms_sent = with_sms
    book(store, me, BASE + timedelta(hours=30))
    assert r.run_once()["reminders"] == 1 and templates(out) and sms_sent == []


def test_waiting_for_one_doctor_ignores_other_doctors_slots(rs):
    app, client, llm, out, r, clock, store, me = rs
    cid = start(client)
    verify_as(client, llm, cid, "1999999999")
    llm.call("join_waitlist", patient_id=me, specialty="dentistry", doctor="د. ماجد").say("سجلتك في قائمة الانتظار.")
    send(client, cid, "حطني في قائمة الانتظار عند د. ماجد")
    with store.db() as c:
        assert c.execute("SELECT doctor_id FROM waitlist WHERE patient_id=?", (me,)).fetchone()[0] == 4
    other = free_slot(store, BASE + timedelta(hours=50), doctor_id=3)      # د. منى: not the one they wait for
    assert r.run_once()["offers"] == 0 and not templates(out)
    with store.db() as c:                                                  # kept for someone else who may want it
        assert c.execute("SELECT COUNT(*) FROM freed_slots WHERE slot_id=?", (other,)).fetchone()[0] == 1
    mine = free_slot(store, BASE + timedelta(hours=60), doctor_id=4)
    assert r.run_once()["offers"] == 1
    assert payloads(templates(out)[-1])[0].endswith(f"|{mine}")


def test_unknown_doctor_on_the_waiting_list_lists_the_real_ones(rs):
    app, client, llm, out, r, clock, store, me = rs
    cid = start(client)
    verify_as(client, llm, cid, "1999999999")
    llm.call("join_waitlist", patient_id=me, specialty="dentistry", doctor="د. وهمي").say("ما لقيت الطبيب.")
    send(client, cid, "قائمة انتظار عند د. وهمي")
    tool = [m for m in llm.calls[-1] if m.get("role") == "tool"][-1]["content"]
    assert "unknown_doctor" in tool and "د. منى الحربي" in tool and "د. ماجد العنزي" in tool


def test_an_unreachable_entry_does_not_block_the_next(rs):
    app, client, llm, out, r, clock, store, me = rs
    wait(store, 2, created=time.time() - 3600)            # first in line, but a made-up demo number: cannot be messaged
    entry = wait(store, me)
    sid = free_slot(store, BASE + timedelta(hours=50))
    assert r.run_once()["offers"] == 1
    offer = templates(out)[-1]
    assert offer["to"] == ME_WA and payloads(offer) == [f"wl|{entry}|{sid}"]


def test_freed_slots_wait_until_the_offer_template_is_set(rs):
    app, client, llm, out, r, clock, store, me = rs
    r.waitlist_template = ""
    wait(store, me)
    free_slot(store, BASE + timedelta(hours=50))
    assert r.run_once()["offers"] == 0
    r.waitlist_template = "slot_available"
    assert r.run_once()["offers"] == 1


def test_a_clinic_file_without_the_new_settings_reminds_once_36_hours_before(tmp_path):
    from assistant import reminder_plan as plan
    from assistant.core.config import ROOT, load_config
    import yaml
    raw = yaml.safe_load((ROOT / "config" / "clinic.yaml").read_text(encoding="utf-8"))
    raw["reminders"] = {"hours_before": 36, "offer_hours": 2}
    f = tmp_path / "old.yaml"
    f.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    cfg = load_config(f)
    steps = plan.schedule(cfg)
    assert steps == [36.0] and plan.quiet_hours(cfg) is None
    assert plan.due_step(30, steps, 24) == 36 and plan.due_step(24.4, steps, 24) is None and plan.due_step(37, steps, 24) is None
