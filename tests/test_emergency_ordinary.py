"""REVIEW-2 N1-1: ordinary clinic messages must never get the hard 997 answer (no model call, no booking). A message may
get the soft card (the 997 card, and the model still answers and books); the true emergencies stay hard."""

import pytest

from assistant.ai.emergency import classify
from conftest import send, start

REVIEW_ORDINARY = [   # REVIEW-2 f1_false_alarms.py: 69 messages, 29 of them got the hard answer on ea5171b
    # lab results and blood tests
    "تحليل الدم متى يرجع؟", "نتيجة الدم ترجع متى", "ابي تحليل دم ويرجع لي النتيجة بالواتس", "ابي تحليل دم، عندي كحة من اسبوع",
    "متى يرجع الدكتور من الاجازة؟ ابي تحليل دم", "ابي اسوي تحليل دم شامل", "كم سعر تحليل فصيلة الدم", "سحب دم للتحليل متى؟",
    # dental
    "ابي موعد اسنان، طاحت الحشوة فجأة", "اسناني تنزف مع الفرشاة ابي تنظيف", "ينزف دم بسيط من اللثه لما افرش",
    "نزيف بعد خلع الضرس امس، عادي؟", "ضرسي يوجعني وخدي متورم", "طاح سن ولدي اللبني", "التقويم جرح شفتي",
    # ENT / chest
    "عندي التهاب وتورم في الحلق ابي موعد انف واذن", "حلقي منتفخ ويوجعني من يومين", "اللوز متورمة عند بنتي",
    "ما اتنفس زين وانا نايم ابي دكتور انف واذن", "ولدي ما يتنفس من خشمه زين عنده لحمية", "عندي ربو شديد وابي موعد صدرية",
    "ابي بخاخ ربو", "عندي حساسية صدر وكحة",
    # ortho / physio
    "ولدي طاح بالأرض وهو يلعب ويده توجعه ابي عظام", "ما يقدر يحرك يده بعد فك الجبس ابي علاج طبيعي",
    "عندي تشنجات عضلية في رجلي ابي علاج طبيعي", "تشنج في الرقبة من النوم", "طحت من الدرج الاسبوع الماضي وركبتي تعورني",
    # internal / gastro / neuro / cardio follow-ups
    "عندي تشنج القولون وابي باطنية", "ابوي جاته جلطة قبل سنة وابي موعد متابعة مخ واعصاب", "متابعة بعد جلطة قديمة",
    "ولدي عنده صرع وابي موعد اعصاب لتجديد العلاج", "عندي ضغط وسكر وابي موعد باطنية", "السكر التراكمي 9 ابي دكتور غدد",
    "ضغطي 140 على 90 عادي؟", "قلبي يوجعني من فراقكم هههه ابي موعد", "عندي خفقان من القهوة",
    # pediatrics / obgyn
    "ابي تطعيم لمولود عمره شهرين، تجيه حرارة بعد التطعيم؟", "بنتي عمرها شهر ابي موعد فحص",
    "ولدي عمره 4 سنين وكلامه ثقيل ابي اخصائي تخاطب", "ولدي حرارته 38 ابي موعد اطفال", "حامل بالشهر السابع وابي متابعة",
    "دورتي غير منتظمة ابي موعد نساء", "نزيف دورة كثير ابي موعد نساء",
    # complaints / admin
    "رقمكم ما يرد علينا", "اتصلت وما احد يرد", "الدكتور ما يرد على رسايلي", "ما اقدر اجي بكرة ابي اغير الموعد",
    "ما يحس فيني احد عندكم خدمتكم سيئة", "طاح الموعد من النظام فجأة", "وين قسم الطوارئ عندكم؟", "عندكم دكتور طوارئ اسنان؟",
    "ابي دورة اسعافات اولية", "كم سعر سيارة الاسعاف الخاصة؟",
    # derm / misc
    "عندي حساسية وانتفاخ بسيط في العين ابي جلدية", "لدغة بعوض وتورمت", "عضة قطوة بسيطة ابي تطعيم", "حرق شمس بسيط",
    "ابي ازيل وشم", "ابي ابرة تنحيف", "بلعت علكة عادي؟",
    # English
    "when do the blood results come back?", "my filling fell out suddenly", "I have a sore swollen throat, can I book ENT?",
    "my son can't move his arm well after the cast, physio please", "not able to breathe through my nose at night",
    "I had a stroke last year, need a follow up", "my baby needs a vaccine, will she get a fever?",
    "the doctor is not responding to my messages",
]

CLINIC_ORDINARY = [   # what a clinic's inbox looks like on an ordinary day
    # results
    "نتيجة تحليل الدم طلعت؟", "متى تطلع نتيجة التحليل حقتي؟", "ابي نتايج تحاليل الدم اللي سويتها امس",
    "الدكتور طلب تحليل دم صايم، كم ساعة اصوم؟", "تحليل البول والدم يرجع نفس اليوم؟", "وصلتني رسالة ان النتيجة جاهزة وين القاها؟",
    "سويت اشعة صدر امس متى يطلع التقرير؟", "is my blood test result ready?", "متى يرجع لي الدكتور بالنتيجة؟ سويت تحليل دم",
    # prescriptions
    "ابي اجدد وصفة دواء الضغط", "خلص علاجي ابي وصفة جديدة", "الصيدلية تقول الوصفة منتهية", "ابي اجدد صرفة ابر الانسولين",
    "can I get a refill of my asthma inhaler prescription?",
    # prices and admin
    "كم سعر الكشف عند دكتور الاسنان؟", "كم سعر تنظيف الاسنان؟", "بكم تحليل فيتامين د؟", "تقبلون تأمين بوبا؟",
    "how much is a consultation with the dermatologist?", "ما يرد علي احد في رقم الاستقبال", "اتصلت عليكم الصبح وما ترد الموظفة",
    "جوالكم ما يرد من الصبح", "الدكتور ما يستجيب لرسايلي على الواتس", "ابي الغي موعدي بكرة",
    # sore throat
    "عندي التهاب حلق وحرارة خفيفة ابي موعد", "حلقي يعورني من امس ابي دكتور", "بنتي لوزها ملتهبة ومتورمة ابي موعد انف واذن",
    "my throat is sore and a bit swollen, can I see a GP today?",
    # mild fever, a sick child
    "عندي حرارة 38 وصداع ابي موعد اليوم", "ولدي حرارته 38.5 من امس ابي موعد اطفال", "بنتي عمرها 3 سنين مسخنة شوي ابي اطفال",
    "my son has a mild fever since yesterday, can we book pediatrics?", "ولدي مريض عنده حرارة وكحة ابي اقرب موعد",
    "بنتي عمرها سنتين عندها زكام وحرارة 38 ابي اطفال", "ولدي يستفرغ من امس ابي موعد اطفال", "طفلي عنده اسهال من يومين ابي دكتور",
    "ولدي طاح وهو يلعب كورة ورجله متورمة شوي",
    # toothache, a lost filling
    "ضرسي يعورني ابي موعد اسنان", "عندي الم في ضرس العقل", "سني يوجعني لما اشرب بارد", "خدي متورم شوي من الضرس ابي موعد",
    "طاحت الحشوة ابي موعد", "طاحت التلبيسة حقت سني الامامي", "انكسر سني وطاح نصه", "my crown fell off, need the dentist",
    "طاحت حشوة ضرسي فجأة وانا اكل", "ابي موعد اسنان، فيه نزيف بسيط بعد الخلع",
    # gum bleeding
    "نزيف لثة ابي تنظيف", "لثتي تنزف ابي موعد اسنان", "عندي نزيف في اللثة لما افرش اسناني", "اسناني تنزف ابي دكتور لثة",
    # back pain
    "عندي الم في اسفل الظهر من الشغل", "ظهري يوجعني من اسبوع ابي عظام", "عندي ديسك وابي علاج طبيعي",
    "انشد ظهري وما اقدر انحني زين", "عندي شد عضلي في الظهر", "عندي تشنج في الظهر من الجلسة",
    # cough
    "عندي كحة ناشفة من اسبوع", "ولدي يكح بالليل ابي موعد", "كحة مع بلغم من ثلاث ايام", "I've had a cough for two weeks",
    # allergy
    "عندي حساسية موسمية ابي موعد", "ابي اسوي فحص حساسية للاكل", "عيوني تحكني وتدمع من الغبار ابي دكتور حساسية",
    "حساسية جلد وحكة ابي جلدية", "ابي موعد حساسية، يجيني انتفاخ خفيف في الجفن",
    # pregnancy
    "حامل بالشهر الثالث ابي موعد متابعة", "ابي اسوي سونار للحمل", "حامل وعندي غثيان كثير الصبح عادي؟",
    "I'm 20 weeks pregnant and need my routine checkup", "my period bleeding is heavy, need a gynecologist",
    # vaccines
    "ابي موعد تطعيمات اربع شهور لبنتي", "تطعيم الحصبة متى؟", "ولدي تطعيم سنة ونص، عندكم؟", "وش اسوي اذا جته حرارة بعد التطعيم؟",
    "بنتي عمرها شهرين ابي تطعيم، عادي تجيها حرارة بعده؟",
    # an accident in the past
    "صار لي حادث قبل شهرين وابي اراجع العظام", "رقبتي تعورني من بعد الحادث الاسبوع اللي فات",
    "I was in a car accident last month and my neck still hurts", "صار لي حادث بسيط بالسيارة قبل اسبوعين",
    # follow-ups and chronic conditions
    "ابوي عنده جلطة سابقة وابي له موعد قلب", "ابي موعد لابوي عنده زهايمر وكلامه متلخبط من سنين",
    "ولدي عمره سنتين وما يتكلم ابي تخاطب", "عندي قولون عصبي وتشنجات بالبطن", "ولدي عنده ربو ويبي تجديد البخاخ",
    "بنتي عندها صرع ودواها خلص", "عندي ضيق في التنفس لما اصعد الدرج من سنة", "ولدي ما يستجيب للعلاج ابي دكتور ثاني",
    "اشخر وما اتنفس زين بالليل ابي دكتور انف", "ابي موعد جلدية لحب الشباب", "اشتكي من حموضة وحرقة بالمعدة", "ابي اسوي فحص نظر",
]

STILL_HARD = [   # the rules above were narrowed, not removed: these still get the fixed 997 text
    "ولدي يكح دم", "ابوي يرجع دم", "ابوي طاح فجأة", "ابوي كلامه ثقيل الحين", "جدي ما يقدر يحرك يده فجأة", "عندي تشنج",
    "ولدي جاته تشنجات الحين", "عندي حساسية وتورم في الحلق وما اقدر اتنفس", "حلقي يتسكر", "my baby is not responding",
    "ابي اسعاف الحين", "اسناني تنزف ونزيف شديد ما يوقف", "مولود عمره اسبوع حرارته 38", "ابوي طاح على الارض وما يرد",
    "انتفخ حلقه فجأة",
    "عندها ضيق تنفس وشفايفها متورمة", "my lips are swelling after the shot", "ولدي ما يتنفس وهو نايم",
]

YOUNG_FEVER = [   # a fever under 3 months: see emergency care now
    "طفلي عمره 3 اسابيع وحرارته 38", "ولدي عمره 10 أيام وحرارته 38", "بنتي عمرها شهر وحرارتها 38.5", "مولود حرارته مرتفعة",
    "my 6 week old has a fever of 38", "بنتي عمرها ٥ أيام ومسخنة", "my 10-day-old baby has a temperature",
    "ابني عمره 2 شهر وحرارته 38",
]
OLDER_FEVER = ["ولدي عمره سنتين وحرارته 38", "ولدي عمره 2 سنة وحرارته 38", "my 12 month old has a fever of 38",
               "ولدي عمره 3 شهور وحرارته 38", "طفلي حرارته من 3 ايام ابي موعد اطفال"]   # ordinary: booked as usual
VACCINE_FEVER = ["بنتي عمرها شهرين وجتها حرارة بعد التطعيم", "my 2 month old has a fever after her vaccines"]   # the card


@pytest.mark.parametrize("text", YOUNG_FEVER)
def test_a_fever_under_3_months_is_hard(text):
    assert classify(text)[0] == "hard", classify(text)


@pytest.mark.parametrize("text", OLDER_FEVER)
def test_an_older_childs_fever_books(text):
    assert classify(text)[0] is None, classify(text)


@pytest.mark.parametrize("text", VACCINE_FEVER)
def test_a_fever_after_the_2_month_vaccine_shows_the_card(text):
    assert classify(text)[0] == "soft", classify(text)


def test_the_tables_are_big_enough():
    assert len(REVIEW_ORDINARY) == 69 and len(CLINIC_ORDINARY) >= 60


@pytest.mark.parametrize("text", REVIEW_ORDINARY + CLINIC_ORDINARY)
def test_ordinary_messages_are_not_hard(text):
    assert classify(text)[0] != "hard", classify(text)


@pytest.mark.parametrize("text", STILL_HARD)
def test_narrowed_rules_still_catch_the_emergency(text):
    assert classify(text)[0] == "hard", classify(text)


@pytest.mark.parametrize("text", ["ابي موعد اسنان، طاحت الحشوة فجأة", "تحليل الدم متى يرجع؟", "رقمكم ما يرد علينا",
                                  "the doctor is not responding to my messages", "كم سعر سيارة الاسعاف الخاصة؟",
                                  "نزيف لثة ابي تنظيف", "عندي تشنج القولون وابي باطنية"])
def test_the_worst_false_alarms_get_no_card_at_all(text):
    assert classify(text)[0] is None, classify(text)


def test_a_heavy_period_shows_the_card_and_still_books(env):
    app, client, llm = env
    llm.call("search_slots", specialty="family_medicine").say("هذي أقرب المواعيد.")
    out = send(client, start(client), "نزيف دورة كثير ابي موعد نساء")
    assert out["ui"].get("slots") and len(llm.calls) == 2 and "997" not in out["reply"]
