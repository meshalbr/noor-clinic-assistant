"""Clinic facts from the dashboard (clinic_setup.clean_profile, core/facts.py): insurance companies, branch map links and
phones, the MOH line, and the owner's checklist of questions with no fact yet."""

from assistant.ai import safety
from assistant.core import facts
from conftest import send, start
from test_clinic_settings import owner, profile

MAP = "https://maps.app.goo.gl/RakahBranch1"


def save(client, h, p):
    r = client.put("/api/staff/clinic", json={"profile": p}, headers=h)
    assert r.status_code == 200, r.text
    return r


def test_insurance_company_listed_and_not_listed(env):
    app, client, llm = env
    h = owner(app, client)
    p = profile(client, h)
    p["insurance_companies"] = [{"name": "بوبا", "aliases": "Bupa، بوپا", "note": "تحتاج موافقة مسبقة للأشعة."},
                                {"name": "التعاونية", "aliases": "", "note": ""}]
    save(client, h, p)
    lib = app.state.library
    hit = lib.search("هل تأمين Bupa يغطي الكشف؟", {"public"}, k=1)[0]
    assert hit["title"] == "التأمين: بوبا" and "موافقة مسبقة" in hit["text"]
    summary = next(a for a in lib.search("تأمين الراجحي تكافل يغطي؟", {"public"}, k=3) if a["id"] == "insurance")
    assert "بوبا، التعاونية" in summary["text"] and "ليست ضمن قائمتنا" in summary["text"] and "موظف" in summary["text"]
    quick = client.post(f"/api/chat/{start(client)}/quick/insurance").json()["reply"]
    assert quick == summary["text"]
    assert profile(client, h)["insurance_companies"][0]["aliases"] == ["Bupa", "بوپا"]


def test_free_text_insurance_keeps_working_without_a_list(env):
    app, client, llm = env
    c = app.state.deps.cfg.clinic
    assert not c.get("insurance_companies")
    assert facts.insurance_text(c) == c["insurance"]
    assert client.post(f"/api/chat/{start(client)}/quick/insurance").json()["reply"] == c["insurance"]


def test_map_link_is_kept_and_other_links_are_removed(env):
    app, client, llm = env
    h = owner(app, client)
    p = profile(client, h)
    p["branches"][0].update({"map_url": MAP, "phone": "0138000001"})
    save(client, h, p)
    llm.say(f"موقع فرع الراكة: {MAP} وهذا رابط ثاني https://evil.example/steal?x=1")
    out = send(client, start(client), "ارسل لي الموقع")
    assert MAP in out["reply"] and "evil.example" not in out["reply"]
    branches = client.post(f"/api/chat/{start(client)}/quick/branches").json()["reply"]
    assert MAP in branches and "0138000001" in branches
    checked = safety.after(f"[الخريطة]({MAP}) و [هنا](https://evil.example/a)", "", "", safety.allowed_sites(app.state.deps.cfg.clinic))
    assert MAP in checked.text and "evil" not in checked.text and "هنا" in checked.text
    assert MAP not in safety.after(f"الخريطة {MAP}", "", "", "https://example.com").text   # only the clinic's own map links


def test_a_bad_map_link_or_branch_phone_is_refused(env):
    app, client, llm = env
    h = owner(app, client)
    p = profile(client, h)
    for field, value, word in (("map_url", "javascript:alert(1)", "https"), ("map_url", "http://maps.example", "https"),
                               ("phone", "اتصل علينا", "أرقام")):
        broken = dict(p, branches=[dict(p["branches"][0], **{field: value})])
        r = client.put("/api/staff/clinic", json={"profile": broken}, headers=h)
        assert r.status_code == 400 and word in r.json()["detail"], (field, r.text)


def test_moh_line_and_emergency_department_survive_a_dashboard_save(env):
    app, client, llm = env
    h = owner(app, client)
    p = profile(client, h)
    assert p["moh_line"] == "937" and p["has_emergency_dept"] is False
    p.update(moh_line="8001234", has_emergency_dept=True)
    save(client, h, p)
    again = profile(client, h)
    assert again["moh_line"] == "8001234" and again["has_emergency_dept"] is True
    save(client, h, again)                                # saving the form as shown changes nothing
    out = send(client, start(client), "عندي ألم في الصدر")
    assert "8001234" in out["reply"] and "توجه لقسم الطوارئ" in out["reply"]


def test_missing_facts_checklist(env):
    app, client, llm = env
    h = owner(app, client)
    missing = {m["id"] for m in client.get("/api/staff/clinic", headers=h).json()["missing"]}
    assert {"walk_in", "payment", "refill", "insurance_approval", "companion", "ramadan", "new_file"} <= missing
    assert not {"late", "results", "reports"} & missing   # the demo clinic's rules already answer these
    p = profile(client, h)
    p["rules"] = p["rules"] + ["نقبل الدفع بمدى وفيزا ونقد.", "في رمضان الدوام من 8 المساء إلى 1 بعد منتصف الليل."]
    save(client, h, p)
    missing = {m["id"] for m in client.get("/api/staff/clinic", headers=h).json()["missing"]}
    assert "payment" not in missing and "ramadan" not in missing and "walk_in" in missing
