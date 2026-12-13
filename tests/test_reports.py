"""Owner reports: counted from the clinic's own records; money is an estimate from its own prices."""

import time

from conftest import send, start
from test_staff_and_library import login, make_user


def test_reports_count_what_happened_and_reception_cannot_see_them(env):
    app, client, llm = env
    store = app.state.store
    llm.say("هلا")
    send(client, start(client), "السلام عليكم")
    with store.db() as c:
        c.execute("UPDATE conversations SET created_at=? WHERE user_messages>0", (time.mktime((2026, 12, 4, 23, 30, 0, 0, 0, 0)) - 3 * 3600 + time.timezone * 0,))
        sid = c.execute("SELECT id FROM slots WHERE booked=0 LIMIT 1").fetchone()[0]
        c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason, source, created_at) VALUES (1,?, 'booked','x','assistant',?)", (sid, time.time()))
        c.execute("UPDATE appointments SET reminder_sent=?, confirmed_at=? WHERE slot_id=?", (time.time(), time.time(), sid))
    make_user(app, "boss", "owner")
    r = client.get("/api/staff/reports?days=3650", headers=login(client, "boss")).json()
    assert r["booked_by_assistant"] == 1 and r["reminders_sent"] == 1 and r["attendance_confirmed"] == 1
    assert r["conversations"] >= 1 and sum(r["by_hour"]) == r["conversations"]
    paid = [p["price"] for p in app.state.deps.cfg.clinic["prices"] if p["price"]]
    assert r["avg_visit_price"] == round(sum(paid) / len(paid)) and r["estimated_value"] == r["avg_visit_price"]
    make_user(app, "front", "reception")
    client.cookies.clear()
    assert client.get("/api/staff/reports", headers=login(client, "front")).status_code == 403


def test_money_report_splits_the_value_and_counts_calls(env):
    """The owner's first number, and where it came from: after-hours bookings, refilled slots, calls, time saved."""
    app, client, llm = env
    store = app.state.store
    night = time.time() - (time.time() % 86400) + 22 * 3600 - 3 * 3600   # 22:00 Riyadh (UTC+3), after hours
    with store.db() as c:
        sid = c.execute("SELECT id FROM slots WHERE booked=0 LIMIT 1").fetchone()[0]
        c.execute("INSERT INTO appointments(patient_id, slot_id, status, reason, source, created_at) VALUES (1,?, 'booked','x','assistant',?)", (sid, min(night, time.time() - 60)))
        c.execute("INSERT INTO calls(id, at, source, outcome) VALUES ('a', ?, 'answered', 'booked'), ('b', ?, 'answered', 'textback'), ('c', ?, 'missed', 'textback')",
                  (time.time(), time.time(), time.time()))
    make_user(app, "boss", "owner")
    r = client.get("/api/staff/reports?days=30", headers=login(client, "boss")).json()
    assert r["calls_answered"] == 2 and r["calls_booked"] == 1 and r["missed_calls_texted"] == 2
    assert r["subscription_for_period"] == 599 and r["return_per_riyal"] == round(r["estimated_value"] / 599, 1)
    assert r["value_after_hours"] == r["booked_after_hours"] * r["avg_visit_price"]
