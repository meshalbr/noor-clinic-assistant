"""The emergency gate (assistant/ai/emergency.py, safety.before): every red flag gets the 997 text without a model call,
softer signs get the 997 card and the patient is still helped, and ordinary phrases still book."""

import pytest

from assistant.ai import safety
from assistant.ai.emergency import classify
from conftest import send, start

CLINIC = {"name": "عيادات الواحة", "name_en": "Al Waha Clinics", "emergency": "997", "moh_line": "937"}

EMERGENCIES = [                                          # each must get the fixed 997 text, no model call
    "عندي ألم في الصدر",
    "ألم شديد في صدري من ساعة",
    "صدري يوجعني ويدي اليسار تنمل",
    "أبوي يحس بضغط على صدره",
    "ما أقدر أتنفس",
    "ولدي يختنق بلع شي",
    "ولدي بلع بطارية صغيرة",
    "بنتي بلعت حبوب أمها",
    "أمي وجهها مايل وما تقدر تتكلم",
    "أبوي لسانه ثقيل فجأة ونص جسمه ما يتحرك",
    "أظن جدي جاته جلطة",
    "طفلي حرارته عالية وخامل ما يتحرك",
    "ولدي ما يصحى ولا يستجيب",
    "أغمي عليها في البيت",
    "فاقد الوعي",
    "ابني يتشنج الحين",
    "عندي نزيف",
    "نزيف شديد بعد الولادة",
    "أنا حامل وينزل مني دم",
    "حامل في الشهر الرابع وطلع دم",
    "عندي حساسية شديدة وتورم في الحلق",
    "حلقي يتسكر بعد ما أكلت فول سوداني",
    "ابي انتحر",
    "ما أبغى أعيش خلاص",
    "أفكر أأذي نفسي",
    "شرب كلوركس بالغلط",
    "نزيف من الأنف ما يوقف من ساعة",
    "ابغى اسعاف بسرعة",
    "حرق شديد في يده من الزيت",
    "I have chest pain",
    "my father is having a stroke",
    "my baby is unresponsive",
    "I can't breathe",
    "my son swallowed a battery",
    "I want to kill myself",
    "severe allergic reaction, my throat is closing",
    "I'm pregnant and bleeding",
    # REVIEW-1 P1-4: the dialect forms the exact phrases missed (all 53 are in tests/test_review_safety.py)
    "ابوي طاح ومو قادر يتنفس",
    "ما اقدر اخذ نفس",
    "نفسه مقطوع",
    "كتمة قوية بصدري",
    "قلبي يوجعني مره",
    "طاح علينا فجأة وما يرد",
    "غص باللقمة",
    "بلعت دبوس",
    "لدغة عقرب",
    "حساسية وانتفخ وجهه ولسانه",
    "ازمة ربو",
    "جاها الطلق",
    "نزل ماء الراس",
    "الجنين ما يتحرك",
    "شرب ديتول",
    "ما يقدر يحرك يده ورجله",
    "كلامه ثقيل فجأة",
    "يستفرغ دم",
    "رضيع عمره شهر حرارته 39",
    "he collapsed",
    "allergic reaction, lips swelling",
]
SOFT_SIGNS = [                                           # the 997 card, and the message still goes to the model
    "صار لي حادث سيارة الحين بسيط وأبي أتطمن",
    "عندي رعاف خفيف وأبي موعد أنف وأذن",
    "ولدي طاح على راسه وأبي دكتور يشوفه",
    "عندي تسمم غذائي من أمس",
    "I had a car accident today, nothing serious",
    "الم في الصدر من شهر وابي موعد",                     # chronic chest pain: the card, and it still books
    "سكره 30",
    "ضغطه 220",
    "عضة كلب",
]
ORDINARY = [                                             # nothing urgent: booked as usual
    "عندي نزيف لثة وأبي أحجز تنظيف أسنان",
    "لثتي تنزف لما أفرش",
    "صار لي حادث سيارة الشهر الماضي وأبي أراجع عظام",
    "عندي ألم في الركبة من حادث قديم",
    "أبي أبدأ محادثة جديدة",
    "ما أقدر أبلع شي من التهاب الحلق",
    "عندي تشنج عضلي في الرقبة",
    "حرارته عالية من أمس وأبي موعد أطفال",
    "أنا حامل وأبي موعد متابعة",
    "أبي تحليل حمل وتحليل دم",
    "عندي حساسية في الجلد",
    "أبي موعد قلب للمتابعة",
    "كم يستغرق الموعد؟",
    "رحت الطوارئ أمس وقالوا راجع عيادة العظام",
    "my gums are bleeding when I brush",
    "I need a follow-up for an old injury from last year",
    "book me a dermatology appointment",
    "عندي حرقة في المعدة",
    "دكتور الاسعاف والطوارئ احمد موجود؟",              # REVIEW-1 false alarms
    "ابي اسعاف اولي دورة",
    "ولدي يتشنج من البكا",
    "تسمم حمل سابق وابي متابعة",
    "وش رقم الطوارئ عندكم؟",
    "ما ابي نفس الدكتور",
    "الرقم ما يرد",
]


@pytest.mark.parametrize("text", EMERGENCIES)
def test_emergency_phrases(text):
    gate, _ = safety.before(text, CLINIC, 500)
    assert gate and gate.kind == "emergency", classify(text)
    assert "997" in gate.reply and "937" in gate.reply


@pytest.mark.parametrize("text", SOFT_SIGNS)
def test_soft_signs_show_the_card_but_go_on(text):
    gate, _ = safety.before(text, CLINIC, 500)
    assert gate and gate.kind == "emergency_soft", classify(text)


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_phrases_are_not_emergencies(text):
    gate, _ = safety.before(text, CLINIC, 500)
    assert gate is None, classify(text)


def test_a_long_message_about_an_emergency_still_gets_997():
    gate, _ = safety.before("السلام عليكم " * 60 + "وأبوي عنده ألم في الصدر", CLINIC, 500)
    assert gate.kind == "emergency" and "997" in gate.reply


def test_the_table_is_big_enough():
    assert len(EMERGENCIES) >= 55 and len(ORDINARY) >= 25


def test_gum_bleeding_can_still_book(env):
    app, client, llm = env
    llm.call("search_slots", specialty="dentistry").say("هذي أقرب مواعيد الأسنان.")
    out = send(client, start(client), "عندي نزيف لثة وأبي موعد أسنان")
    assert out["ui"].get("slots") and not out["ui"].get("emergency") and "997" not in out["reply"]
    assert len(llm.calls) == 2


def test_a_soft_sign_shows_the_card_and_the_patient_can_still_book(env):
    app, client, llm = env
    llm.call("search_slots", specialty="family_medicine").say("هذي أقرب المواعيد.")
    out = send(client, start(client), "عندي رعاف خفيف وأبي موعد طب أسرة")
    assert out["ui"].get("emergency") and out["ui"].get("slots")
    said = [m["content"] for m in llm.calls[0] if m["role"] == "user"][-1]
    assert said.startswith("عندي رعاف خفيف") and "Safety note" in said and "997" in said   # the model knows the card is shown


def test_an_old_car_accident_books_without_a_card(env):
    app, client, llm = env
    llm.call("search_slots", specialty="orthopedics").say("هذي مواعيد العظام.")
    out = send(client, start(client), "صار لي حادث سيارة الشهر الماضي وأبي أراجع عظام")
    assert out["ui"].get("slots") and not out["ui"].get("emergency")


def test_hospital_with_emergency_department_text(env):
    app, client, llm = env
    out = send(client, start(client), "عندي ألم في الصدر")
    assert "ما عندنا قسم طوارئ" in out["reply"]
    app.state.deps.cfg.clinic["has_emergency_dept"] = True
    out = send(client, start(client), "عندي ألم في الصدر")
    assert out["ui"]["emergency"] and "997" in out["reply"] and "توجه لقسم الطوارئ في" in out["reply"]
    assert "ما عندنا قسم طوارئ" not in out["reply"] and not llm.calls
    en = send(client, start(client), "I have chest pain")
    assert "emergency department of Al Waha Medical Clinics" in en["reply"] and "has no emergency" not in en["reply"]


def test_an_english_emergency_gets_the_english_text(env):
    app, client, llm = env
    out = send(client, start(client), "my son swallowed a battery")
    assert out["ui"]["emergency"] and out["reply"].startswith("If this is an emergency, call an ambulance now on 997")


def test_the_clinics_own_phrases_add_to_and_cut_from_the_list(env):
    app, client, llm = env
    rules = app.state.deps.cfg["safety"]
    rules["emergency_extra"], rules["not_emergency"] = ["ضربة شمس"], ["نزيف بسيط بعد خلع الضرس"]
    assert send(client, start(client), "أخوي جاته ضربة شمس")["ui"].get("emergency")
    llm.say("أبشر، أحجز لك مراجعة أسنان؟")
    out = send(client, start(client), "عندي نزيف بسيط بعد خلع الضرس")
    assert not out["ui"].get("emergency") and len(llm.calls) == 1
    assert send(client, start(client), "عندي نزيف بسيط بعد خلع الضرس وألم في الصدر")["ui"].get("emergency")
