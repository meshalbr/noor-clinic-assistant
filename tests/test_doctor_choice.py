"""Doctor choice on every channel (docs/UPGRADE-PLAN.md WP1): every doctor of a specialty can be reached, by name or
by gender, and a tap or a key books exactly the chosen doctor and time."""

import json
import re
from datetime import timedelta

from conftest import send, start, verify_as
from test_meta_dm import PAGE, dm  # noqa: F401  (Messenger fixture)
from test_meta_dm import deliver as dm_deliver
from test_phone import ph, plain, sim, sim_start  # noqa: F401  (phone fixture)
from test_whatsapp import STRANGER_WA, text, wa  # noqa: F401  (WhatsApp fixture)
from test_whatsapp import deliver as wa_deliver

from assistant.ai.llm import ToolCall, Turn
from assistant.clinic_tools.tools import WEEKDAYS_AR
from assistant.core.store import now_riyadh

ABDULLAH = "1012345678"
NAMES = ["د. سامي العمري", "د. ناصر الدوسري", "د. بدر السهلي", "د. فيصل الحربي", "د. عمر الشمري", "د. هشام القرني", "د. وليد الجهني"]


def day(n: int) -> str:
    return (now_riyadh().date() + timedelta(days=n)).isoformat()


def add_doctor(app, name, specialty, branch="rakah", starts=(), **extra) -> int:
    """A doctor with free slots at the given 'YYYY-MM-DD HH:MM' times."""
    with app.state.store.tx() as c:
        cols = ["name", "specialty", "branch", *extra]
        did = c.execute(f"INSERT INTO doctors({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                        (name, specialty, branch, *extra.values())).lastrowid
        c.executemany("INSERT INTO slots(doctor_id, start) VALUES (?,?)", [(did, s) for s in starts])
    return did


def set_doctor(app, did, **fields):
    with app.state.store.tx() as c:
        for k, v in fields.items():
            c.execute(f"UPDATE doctors SET {k}=? WHERE id=?", (v, did))


def tool_result(llm, name="search_slots") -> dict:
    """What the model got back from its last call of `name` in this turn."""
    msg = [m for m in llm.calls[-1] if m["role"] == "tool" and m["name"] == name][-1]
    return json.loads(msg["content"])


def search(client, llm, say="هذي المواعيد 👇", **args) -> tuple[dict, dict]:
    llm.call("search_slots", **args).say(say)
    out = send(client, start(client), "أبي موعد")
    return out, tool_result(llm)


def note_slot(llm) -> int:
    """The slot id in the note the model got with the patient's tap."""
    note = next(m["content"] for m in reversed(llm.calls[-1]) if m["role"] == "system" and "tapped" in m["content"])
    return int(re.search(r"slot_id (\d+)", note).group(1))


def quarter_hours(d: str, n: int, start_h: int = 6) -> list[str]:
    return [f"{d} {start_h + i * 15 // 60:02d}:{i * 15 % 60:02d}" for i in range(n)]


# --------------------------------------------------------------------------------------------- the search
def test_a_doctor_behind_sixty_rows_is_still_offered(env):
    """Seen in review: 70 quarter-hour slots of one doctor hid the other (LIMIT 60 before the per-doctor pick)."""
    app, client, llm = env
    add_doctor(app, NAMES[0], "cardiology", starts=quarter_hours(day(1), 70))
    add_doctor(app, NAMES[1], "cardiology", starts=[f"{day(2)} 09:00"])
    out, res = search(client, llm, specialty="cardiology")
    assert {s["doctor"] for s in out["ui"]["slots"]} == {NAMES[0], NAMES[1]}
    assert len(res["slots"]) == 6


def test_seven_doctors_can_all_be_reached(env):
    app, client, llm = env
    for i, name in enumerate(NAMES):
        add_doctor(app, name, "cardiology", starts=[f"{day(1)} {9 + i:02d}:00", f"{day(2)} {9 + i:02d}:00"])
    out, res = search(client, llm, specialty="cardiology")
    assert len(res["slots"]) == 6 and res["more_doctors"] == [NAMES[6]] and "_doctors" not in res
    assert [d["name"] for d in out["ui"]["doctors"]] == NAMES          # the screen and the call know every doctor
    out, res = search(client, llm, specialty="cardiology", doctor="وليد")
    assert {s["doctor"] for s in res["slots"]} == {NAMES[6]} and len(res["slots"]) == 2


def test_search_by_doctor_name_and_by_gender(env):
    app, client, llm = env
    set_doctor(app, 1, gender="female")   # د. سارة الغامدي
    set_doctor(app, 2, gender="male")     # د. خالد الشهري
    _, res = search(client, llm, specialty="dermatology", doctor="د. خالد")
    assert res["slots"] and {s["doctor"] for s in res["slots"]} == {"د. خالد الشهري"}
    _, res = search(client, llm, specialty="dermatology", doctor="الدكتورة سارة الغامدي")
    assert {s["doctor"] for s in res["slots"]} == {"د. سارة الغامدي"}
    _, res = search(client, llm, specialty="dermatology", gender="female")
    assert {s["doctor"] for s in res["slots"]} == {"د. سارة الغامدي"} and all(s["gender"] == "female" for s in res["slots"])
    _, res = search(client, llm, specialty="dentistry", gender="female")   # no genders recorded for the dentists
    assert res["error"] == "gender_unknown" and "منى الحربي" in res["message"]
    _, res = search(client, llm, specialty="dermatology", gender="male", doctor="سارة")
    assert res["error"] == "unknown_doctor"


def test_unknown_doctor_lists_the_real_ones(env):
    app, client, llm = env
    out, res = search(client, llm, say="ما لقيت هالاسم.", specialty="dermatology", doctor="د. فلان الفلاني")
    assert res["error"] == "unknown_doctor"
    assert "د. سارة الغامدي" in res["message"] and "د. خالد الشهري" in res["message"]
    assert not out["ui"].get("slots")


def test_doctor_fee_passes_the_number_check_and_an_invented_fee_is_held(env):
    app, client, llm = env
    set_doctor(app, 1, fee=420, title="استشاري")
    llm.call("list_doctors", specialty="dermatology").say("الكشف عند د. سارة الاستشارية 420 ريال.")
    out = send(client, start(client), "كم الكشف عند د. سارة؟")
    sara = next(d for d in tool_result(llm, "list_doctors")["doctors"] if d["name"] == "د. سارة الغامدي")
    assert sara["fee"] == 420 and sara["title"] == "استشاري" and sara["branch"] == "فرع الراكة"
    assert sara["days"] and sara["next_free"].count("الساعة") == 1
    assert "420" in out["reply"]
    _, res = search(client, llm, specialty="dermatology", doctor="سارة")
    assert all(s["fee"] == 420 and s["title"] == "استشاري" for s in res["slots"])
    llm.say("الكشف عند د. سارة 480 ريال.").say("الكشف عند د. سارة 480 ريال.")
    out = send(client, start(client), "كم الكشف عند د. سارة؟")
    assert "480" not in out["reply"]
    article = app.state.bot.config.doctors_article(app.state.store)["text"]   # the doctors' fact article carries it too
    assert "د. سارة الغامدي (استشاري، فرع الراكة" in article and "الكشف 420 ريال" in article


def test_branch_matching_after_normalising(env):
    from assistant.clinic_tools.search import match_branch
    from assistant.clinic_tools.tools import ToolError
    names = {"rakah": "فرع الراكة", "aqrabiya": "فرع العقربية"}
    assert match_branch(names, "العقربيه") == "aqrabiya" and match_branch(names, "فرع الراكه") == "rakah"
    assert match_branch(names, "aqrabiya") == "aqrabiya" and match_branch(names, "عقرب") == "aqrabiya"
    for loose in ("فرع", "الفرع الثاني", "الدمام"):
        try:
            match_branch(names, loose)
            raise AssertionError(loose)
        except ToolError as e:
            assert e.code == "unknown_branch"
    app, client, llm = env
    out, _ = search(client, llm, specialty="dermatology", branch="العقربيه")
    assert out["ui"]["slots"] and {s["branch"] for s in out["ui"]["slots"]} == {"فرع العقربية"}
    _, res = search(client, llm, specialty="dermatology", branch="فرع")
    assert res["error"] == "unknown_branch" and "فرع الراكة" in res["message"]


def test_evening_and_date_range_search(env):
    app, client, llm = env
    _, res = search(client, llm, specialty="dermatology", time_from="19:00")
    assert res["slots"] and all(s["start"][11:] >= "19:00" for s in res["slots"])
    _, res = search(client, llm, specialty="dermatology", time_from="10:00", time_to="11:00")
    assert res["slots"] and all("10:00" <= s["start"][11:] <= "11:00" for s in res["slots"])
    _, res = search(client, llm, specialty="dermatology", date=day(7), date_to=day(10))
    assert res["slots"] and all(day(7) <= s["start"][:10] <= day(10) for s in res["slots"])
    _, res = search(client, llm, specialty="dermatology", time_from="8pm")
    assert res["error"] == "invalid_arguments"


# --------------------------------------------------------------------------------------------- the tap
def test_tap_books_the_right_one_of_two_doctors_with_the_same_name(env, wa, dm, ph):
    """Two «د. أحمد الزهراني» in orthopedics (different branches): web, WhatsApp, Messenger and phone each hand the
    model the exact slot that was tapped or pressed; on the web the booking is made for that slot."""
    app, client, llm = env
    twin = add_doctor(app, "د. أحمد الزهراني", "orthopedics", "aqrabiya", [f"{day(1)} 08:00", f"{day(1)} 08:30"])
    with app.state.store.db() as c:
        twin_slots = {r[0] for r in c.execute("SELECT id FROM slots WHERE doctor_id=?", (twin,))}

    # web: verified patient, tap, the model books from the note, Confirm
    cid = start(client)
    verify_as(client, llm, cid, ABDULLAH)
    llm.call("search_slots", specialty="orthopedics").say("هذي المواعيد 👇")
    out = send(client, cid, "أبي موعد عظام")
    mine = next(s for s in out["ui"]["slots"] if s["doctor"] == "د. أحمد الزهراني" and s["branch"] == "فرع العقربية")
    llm.script.append(lambda msgs: Turn(None, [ToolCall("b", "book_appointment", {"patient_id": 1, "slot_id": note_slot_of(msgs),
                                                                                  "reason": "ألم في الركبة"})], usage={}))
    llm.say("اضغط تأكيد على البطاقة.")
    r = client.post(f"/api/chat/{cid}/slot/{mine['slot_id']}").json()
    assert "فرع العقربية" in llm.calls[-2][-1]["content"]
    client.post(f"/api/chat/{cid}/actions/{r['ui']['action']['id']}", json={"accept": True})
    with app.state.store.db() as c:
        booked = c.execute("SELECT s.id, s.doctor_id FROM appointments a JOIN slots s ON s.id=a.slot_id WHERE a.patient_id=1 "
                           "AND a.status='booked' AND s.doctor_id IN (9, ?)", (twin,)).fetchone()
    assert tuple(booked) == (mine["slot_id"], twin)
    gone = client.post(f"/api/chat/{cid}/slot/{mine['slot_id']}").json()       # now taken: said plainly, no model call
    assert "انحجز" in gone["reply"]

    # WhatsApp: the row of the twin's slot
    _, _, _, w, sent = wa
    llm.call("search_slots", specialty="orthopedics").say("هذي المواعيد.")
    wa_deliver(client, STRANGER_WA, text("أبي موعد عظام"))
    rows = [r for sec in sent[-1]["interactive"]["action"]["sections"] for r in sec["rows"]]
    row = next(r for r in rows if int(r["id"].split("|")[1]) in twin_slots)
    llm.say("تمام")
    wa_deliver(client, STRANGER_WA, {"type": "interactive", "interactive": {"type": "list_reply", "list_reply": {"id": row["id"]}}})
    assert note_slot(llm) == int(row["id"].split("|")[1])

    # Messenger: the button of the twin's slot
    *_, m, msgs = dm
    llm.call("search_slots", specialty="orthopedics").say("هذي المواعيد.")
    dm_deliver(client, "page", PAGE, "u5", {"text": "أبي موعد عظام"})
    qr = next(q for q in msgs[-1][3]["quick_replies"] if int(q["payload"].split("|")[1]) in twin_slots)
    llm.say("تمام")
    dm_deliver(client, "page", PAGE, "u5", {"text": qr["title"], "quick_reply": {"payload": qr["payload"]}})
    assert note_slot(llm) == int(qr["payload"].split("|")[1])

    # phone: the key of the twin's slot
    *_, eng, _ = ph
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد")
    step = sim(client, call, text="أبي موعد عظام")
    assert "فرع العقربية" in " ".join(step["say"])
    menu = eng.calls[call]["menu"]["slots"]
    k = next(i for i, s in enumerate(menu) if s["slot_id"] in twin_slots)
    llm.say("تمام")
    sim(client, call, digits=str(k + 1))
    assert note_slot(llm) == menu[k]["slot_id"]


def note_slot_of(messages) -> int:
    note = next(m["content"] for m in reversed(messages) if m["role"] == "system" and "tapped" in m["content"])
    return int(re.search(r"slot_id (\d+)", note).group(1))


def test_messenger_button_titles_are_unique():
    from assistant.channels.meta_dm import QR_TITLE, render
    at = f"السبت {day(1)} الساعة 09:00"
    slots = [{"slot_id": 1, "day": at, "doctor": "د. أحمد الزهراني", "branch": "فرع الراكة"},
             {"slot_id": 2, "day": at, "doctor": "د. أحمد الزهراني", "branch": "فرع العقربية"},
             {"slot_id": 3, "day": at, "doctor": "د. أحمد القحطاني", "branch": "فرع الراكة"},
             {"slot_id": 4, "day": at, "doctor": "د. سارة الغامدي", "branch": "فرع الراكة"},
             {"slot_id": 5, "day": f"السبت {day(8)} الساعة 09:00", "doctor": "د. سارة الغامدي", "branch": "فرع الراكة"}]
    qr = render({"reply": "هذي المواعيد", "ui": {"slots": slots}}, {"name": "x", "emergency": "997"})[-1]["quick_replies"]
    titles = [q["title"] for q in qr]
    assert len(set(titles)) == 5 and all(len(t) <= QR_TITLE for t in titles)
    assert "سارة" in titles[3] and titles[3] != titles[4]                    # same weekday two weeks apart: the date differs
    assert [q["payload"] for q in qr] == [f"slot|{n}" for n in range(1, 6)]


# --------------------------------------------------------------------------------------------- the phone
def test_phone_reads_the_branch_when_branches_differ(ph):
    app, client, llm, eng, texts = ph
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد")
    said = " ".join(plain(s) for s in sim(client, call, text="أبي موعد عظام")["say"])
    assert "دكتور يوسف البقمي في فرع العقربية" in said and "دكتور أحمد الزهراني في فرع الراكة" in said
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="pediatrics").say("هذي أقرب المواعيد")
    said = " ".join(sim(client, call, text="أبي موعد أطفال")["say"])
    assert "فرع" not in said                                                   # one doctor, one branch: not read


def test_phone_with_five_doctors_asks_which_doctor(ph):
    from assistant.channels import phone
    from assistant.clinic_tools import search as search_module
    assert phone.pick_per_doctor is search_module.pick_per_doctor              # one copy
    app, client, llm, eng, texts = ph
    extra = [add_doctor(app, n, "orthopedics", "rakah", [f"{day(1)} 07:{i}0", f"{day(2)} 07:{i}0", f"{day(3)} 07:{i}0"])
             for i, n in enumerate(NAMES[:3])]
    call, _ = sim_start(client)
    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد")
    step = sim(client, call, text="أبي موعد عظام")
    said = " ".join(plain(s) for s in step["say"])
    assert "عندنا 5 دكاترة" in said and "اضغط خمسة" in said and "لأقرب موعد مع أي دكتور اضغط ستة" in said
    menu = eng.calls[call]["menu"]
    assert menu["kind"] == "doctors" and len(menu["doctors"]) == 5
    k = next(i for i, d in enumerate(menu["doctors"]) if d["id"] == extra[2])
    step = sim(client, call, digits=str(k + 1))                                # that doctor's 3 times, no model call
    assert sum(plain(s).startswith("الخيار") for s in step["say"]) == 3
    times = eng.calls[call]["menu"]["slots"]
    with app.state.store.db() as c:
        assert {c.execute("SELECT doctor_id FROM slots WHERE id=?", (s["slot_id"],)).fetchone()[0] for s in times} == {extra[2]}
    llm.say("تمام")
    sim(client, call, digits="2")
    assert note_slot(llm) == times[1]["slot_id"]

    call, _ = sim_start(client)                                                # the «nearest time» key
    llm.call("search_slots", specialty="orthopedics").say("هذي أقرب المواعيد")
    sim(client, call, text="أبي موعد عظام")
    step = sim(client, call, digits="6")
    assert eng.calls[call]["menu"]["kind"] == "slots" and any("اضغط" in plain(s) for s in step["say"])


# --------------------------------------------------------------------------------------------- the clinic's lists
def test_a_clinics_extra_specialty_is_searchable(env):
    from assistant.clinic_setup import SetupError, clean_doctor
    from assistant.clinic_tools.search import specialties
    app, client, llm = env
    bot = app.state.bot
    bot.config.raw["clinic"]["specialties_extra"] = [{"id": "orthodontics", "ar": "تقويم أسنان", "en": "orthodontics"}]
    bot.refresh()
    assert "orthodontics" in bot.tool_schemas["search_slots"]["function"]["parameters"]["properties"]["specialty"]["enum"]
    doc = clean_doctor({"name": "د. ريم", "specialty": "orthodontics", "branch": "rakah"}, {"rakah"}, specialties(bot.config))
    assert doc["specialty"] == "orthodontics" and doc["gender"] is None and doc["fee"] is None
    try:
        clean_doctor({"name": "د. ريم", "specialty": "orthodontics", "branch": "rakah"}, {"rakah"})
        raise AssertionError("the common list alone does not know it")
    except SetupError:
        pass
    add_doctor(app, "د. ريم العتيبي", "orthodontics", starts=[f"{day(1)} 10:00"])
    out, res = search(client, llm, specialty="orthodontics")
    assert [s["doctor"] for s in out["ui"]["slots"]] == ["د. ريم العتيبي"]
    _, res = search(client, llm, specialty="تقويم أسنان")                      # its Arabic name works too
    assert res["slots"]
    _, res = search(client, llm, specialty="laser")
    assert res["error"] == "unknown_specialty" and "تقويم أسنان=orthodontics" in res["message"]


def test_state_line_lists_the_next_days(env):
    app, client, llm = env
    llm.say("هلا")
    send(client, start(client), "أبي موعد الخميس الجاي")
    state = llm.calls[-1][1]["content"]
    today = now_riyadh().date()
    for n in (1, 7, 14):
        d = today + timedelta(days=n)
        assert f"{WEEKDAYS_AR[d.weekday()]}={d.isoformat()}" in state
    assert len(re.findall(r"=\d{4}-\d{2}-\d{2}", state)) == 14
