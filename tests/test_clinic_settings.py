"""Dashboard > clinic settings: facts and doctors' schedules, changed by the owner and used by the assistant at once."""


from fastapi.testclient import TestClient

from assistant.ai.safety import HELD_UNGROUNDED
from assistant.api.app import create_app
from conftest import FakeLLM, send, start
from test_staff_and_library import login, make_user


def owner(app, client, name="own1"):
    make_user(app, name, "owner")
    return login(client, name)


def profile(client, h):
    return client.get("/api/staff/clinic", headers=h).json()["profile"]


def test_only_owner_or_manager_can_change_the_clinic(env):
    app, client, llm = env
    make_user(app, "rec1", "reception")
    h = login(client, "rec1")
    assert client.get("/api/staff/clinic", headers=h).status_code == 403
    assert client.put("/api/staff/clinic", json={"profile": {}}, headers=h).status_code == 403


def test_a_new_price_is_used_at_once_and_the_old_one_is_no_longer_allowed(env):
    app, client, llm = env
    h = owner(app, client)
    p = profile(client, h)
    p["prices"] = [{"item": "الكشف عند الأخصائي", "price": 275}]
    r = client.put("/api/staff/clinic", json={"profile": p}, headers=h)
    assert r.status_code == 200, r.text
    llm.say("الكشف عند الأخصائي 275 ريال.")
    assert send(client, start(client), "بكم الكشف؟")["reply"] == "الكشف عند الأخصائي 275 ريال."
    llm.say("الكشف 250 ريال.").say("الكشف 250 ريال.")                     # the old price is now an invented one
    assert send(client, start(client), "كم سعر الكشف عند الاخصائي")["reply"] == HELD_UNGROUNDED


def test_bad_input_is_refused_with_a_clear_message(env):
    app, client, llm = env
    h = owner(app, client)
    p = profile(client, h)
    for broken, word in ((dict(p, branches=[]), "فرع"), (dict(p, prices=[{"item": "كشف", "price": "مجاني؟"}]), "رقم"),
                         (dict(p, website="javascript:alert(1)"), "https"), (dict(p, name=""), "مطلوب")):
        r = client.put("/api/staff/clinic", json={"profile": broken}, headers=h)
        assert r.status_code == 400 and word in r.json()["detail"], (word, r.text)


def test_doctor_schedule_makes_free_slots_only_in_working_hours(env):
    app, client, llm = env
    h = owner(app, client)
    doc = {"name": "د. ريم", "specialty": "ent", "branch": "rakah", "slot_minutes": 20,
           "schedule": {"sun": [["09:00", "10:00"]], "wed": [["16:00", "17:00"]]}}
    r = client.post("/api/staff/doctors", json={"doctor": doc}, headers=h)
    assert r.status_code == 200, r.text
    did = r.json()["id"]
    with app.state.store.db() as c:
        starts = [row[0] for row in c.execute("SELECT start FROM slots WHERE doctor_id=? ORDER BY start", (did,))]
    assert starts and all(s[11:] in ("09:00", "09:20", "09:40", "16:00", "16:20", "16:40") for s in starts)
    import datetime as dt
    assert {dt.date.fromisoformat(s[:10]).weekday() for s in starts} <= {6, 2}     # Sunday, Wednesday only
    llm.call("search_slots", specialty="ent").say("هذي المواعيد.")
    out = send(client, start(client), "أبي موعد أنف وأذن")
    assert out["ui"]["slots"] and all(s["doctor"] == "د. ريم" for s in out["ui"]["slots"])


def test_changing_a_schedule_never_touches_a_booked_slot(env):
    app, client, llm = env
    h = owner(app, client)
    doc = {"name": "د. ريم", "specialty": "ent", "branch": "rakah", "slot_minutes": 30, "schedule": {d: [["09:00", "11:00"]] for d in ("sun", "mon", "tue", "wed", "thu", "sat")}}
    did = client.post("/api/staff/doctors", json={"doctor": doc}, headers=h).json()["id"]
    with app.state.store.db() as c:
        sid, start_s = c.execute("SELECT id, start FROM slots WHERE doctor_id=? ORDER BY start LIMIT 1", (did,)).fetchone()
        c.execute("UPDATE slots SET booked=1 WHERE id=?", (sid,))
    doc["schedule"] = {"sun": [["18:00", "19:00"]]}                                  # completely different hours
    assert client.put(f"/api/staff/doctors/{did}", json={"doctor": doc}, headers=h).status_code == 200
    with app.state.store.db() as c:
        assert tuple(c.execute("SELECT booked, start FROM slots WHERE id=?", (sid,)).fetchone()) == (1, start_s)
        free = [r[0][11:] for r in c.execute("SELECT start FROM slots WHERE doctor_id=? AND booked=0", (did,))]
    assert free and set(free) <= {"18:00", "18:30"}


def test_bad_schedule_is_refused(env):
    app, client, llm = env
    h = owner(app, client)
    for sched in ({"sun": [["12:00", "09:00"]]}, {"sun": [["09:00", "12:00"], ["11:00", "13:00"]]}, {"funday": [["09:00", "10:00"]]}):
        doc = {"name": "د. س", "specialty": "ent", "branch": "rakah", "slot_minutes": 30, "schedule": sched}
        assert client.post("/api/staff/doctors", json={"doctor": doc}, headers=h).status_code == 400
    assert client.post("/api/staff/doctors", json={"doctor": {"name": "د. س", "specialty": "ent", "branch": "nowhere"}}, headers=h).status_code == 400


def test_settings_survive_a_restart(tmp_path):
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "r.db", llm=llm)
    client = TestClient(app)
    h = owner(app, client, "own2")
    p = profile(client, h)
    p["phone"] = "0112223333"
    assert client.put("/api/staff/clinic", json={"profile": p}, headers=h).status_code == 200
    app2 = create_app(db_path=tmp_path / "r.db", llm=llm)
    assert app2.state.deps.cfg.clinic["phone"] == "0112223333"


def test_unknown_branch_is_an_error_not_an_empty_search(env):
    app, client, llm = env
    llm.call("search_slots", specialty="dentistry", branch="فرع وهمي").say("ما لقيت الفرع.")
    send(client, start(client), "أبي موعد أسنان في فرع وهمي")
    tool = [m for m in llm.calls[-1] if m.get("role") == "tool"][-1]["content"]
    assert "unknown_branch" in tool and "الراكة" in tool


def test_saving_a_doctor_without_a_schedule_keeps_their_free_slots(env):
    """Found in review: the demo doctors have slots but no weekly schedule; pressing Save would have wiped them."""
    app, client, llm = env
    h = owner(app, client)
    with app.state.store.db() as c:
        did, name, spec, branch = c.execute("SELECT id, name, specialty, branch FROM doctors LIMIT 1").fetchone()
        before = c.execute("SELECT COUNT(*) FROM slots WHERE doctor_id=? AND booked=0", (did,)).fetchone()[0]
    r = client.put(f"/api/staff/doctors/{did}", json={"doctor": {"name": name, "specialty": spec, "branch": branch, "schedule": {}}}, headers=h)
    assert r.status_code == 200
    with app.state.store.db() as c:
        assert c.execute("SELECT COUNT(*) FROM slots WHERE doctor_id=? AND booked=0", (did,)).fetchone()[0] == before > 0
    r = client.put(f"/api/staff/doctors/{did}", json={"doctor": {"name": name, "specialty": spec, "branch": branch, "active": False}}, headers=h)
    with app.state.store.db() as c:   # stops taking bookings: future free slots go
        assert c.execute("SELECT COUNT(*) FROM slots WHERE doctor_id=? AND booked=0 AND start>datetime('now','+1 day')", (did,)).fetchone()[0] == 0
