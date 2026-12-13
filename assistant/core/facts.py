"""The clinic's facts as text: one wording for the fact articles (core/config.articles), the quick buttons
(api/customer.py) and the owner's checklist of facts not filled in yet (api/clinic_settings.py).

clinic.insurance_companies: [{name, aliases, note}]   one searchable article per company; a company not in the list is
    "not in our list" and the patient is offered a staff member. Without the list, the free-text `insurance` is used.
clinic.branches[].map_url / phone                     the branch's map link (the one kind of link, with the website,
    that a reply may contain: ai/safety.allowed_sites) and its own phone.
"""

from __future__ import annotations

from .text import normalize


def price_text(c: dict) -> str:
    return " ".join(f"{p['item']}: {'مجاني' if p['price'] == 0 else str(p['price']) + ' ريال'}." for p in c.get("prices") or [])


def branches_text(c: dict) -> str:
    out = []
    for b in c.get("branches") or []:
        line = f"{b['name']}: {b.get('address') or ''}".rstrip(": ") + "."
        if b.get("phone"):
            line += f" هاتف الفرع: {b['phone']}."
        if b.get("map_url"):
            line += f" الموقع على الخريطة: {b['map_url']}"
        out.append(line)
    return " ".join(out)


def insurance_text(c: dict) -> str:
    companies = c.get("insurance_companies") or []
    if not companies:
        return c.get("insurance") or ""
    names = "، ".join(x["name"] for x in companies)
    extra = f" {c['insurance']}" if c.get("insurance") else ""
    return (f"شركات التأمين المعتمدة عندنا: {names}.{extra} أي شركة غير هذه القائمة ليست ضمن قائمتنا، "
            "ونقدر نحولك لموظف يتأكد لك.")


def insurance_articles(c: dict) -> list[dict]:
    """The insurance summary plus one article per listed company (found by its name or any alias)."""
    arts = [{"id": "insurance", "title": "التأمين الطبي", "text": insurance_text(c),
             "keywords": "تأمين تامين شركات التأمين تقبلون يغطي تغطية بطاقة insurance accept covered cover"}]
    for i, x in enumerate(c.get("insurance_companies") or [], 1):
        text = f"{x['name']}: نقبل تأمين {x['name']}."
        if x.get("note"):
            text += f" {x['note']}"
        arts.append({"id": f"insurance{i}", "title": f"التأمين: {x['name']}", "text": text,
                     "keywords": " ".join([x["name"], *x.get("aliases", []), "تأمين تامين يغطي تغطية insurance cover"])})
    return arts


# Questions patients ask every clinic. The owner's checklist shows each one no fact answers yet.
MUST_ANSWER = [
    ("walk_in", "الحضور بدون موعد", "حضور بدون موعد مباشر walk-in", ["بدون موعد", "بدون حجز", "walk-in", "walk in", "حضور مباشر"]),
    ("new_file", "رسوم فتح ملف جديد", "رسوم فتح ملف جديد", ["فتح ملف", "ملف جديد", "new file", "registration fee"]),
    ("payment", "طرق الدفع", "طرق الدفع مدى فيزا كاش نقد تابي تمارا", ["طرق الدفع", "مدى", "فيزا", "نقد", "كاش", "تابي", "تمارا",
                                                                      "apple pay", "payment"]),
    ("late", "التأخر عن الموعد", "التأخر عن الموعد تأخرت", ["تاخر", "late"]),
    ("results", "نتائج التحاليل", "نتائج التحاليل والأشعة", ["نتايج", "نتيجه", "results"]),
    ("reports", "التقارير الطبية والإجازات المرضية", "تقرير طبي إجازة مرضية", ["تقرير", "تقارير", "اجازه مرضيه", "اجازات مرضيه",
                                                                              "sick leave", "medical report"]),
    ("refill", "صرف الأدوية وتكرار الوصفة", "صرف دواء تكرار الوصفة", ["وصفه", "صرف", "refill", "prescription"]),
    ("insurance_approval", "موافقة التأمين", "موافقة التأمين", ["موافقه", "approval"]),
    ("companion", "المرافق وقسم النساء", "المرافق قسم النساء", ["مرافق", "قسم النساء", "قسم نسايي", "companion", "women"]),
    ("ramadan", "دوام رمضان", "دوام رمضان", ["رمضان", "ramadan"]),
    # PDPL: what is collected, why, how long, and that an AI provider answers (privacy.notice, core/config.py). Empty, it
    # is listed here, and going live is refused (tenants.go_live)
    ("privacy", "إشعار الخصوصية (نظام حماية البيانات الشخصية)", "خصوصية البيانات حماية البيانات الشخصية privacy",
     ["خصوصيه", "حمايه البيانات", "privacy"]),
]


def missing(library) -> list[dict]:
    """Must-answer topics with no public fact yet: the library is searched and a hit counts only when its text really
    speaks of the topic (search ranks any shared word)."""
    out = []
    for key, label, query, marks in MUST_ANSWER:
        hits = library.search(query, {"public"}, k=5)
        if not any(normalize(m) in normalize(h["title"] + " " + h["text"]) for h in hits for m in marks):
            out.append({"id": key, "label": label})
    return out
