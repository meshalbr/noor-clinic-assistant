"""Red-flag symptoms in a patient's message, found by code before any model call (used by ai/safety.before and, first
of all, by Assistant.message / _answer: an emergency gets 997 in every state, staff-held, paused or at the limit).

Three answers:
    hard  -> the fixed emergency text (997, the clinic's emergency department or none, the MOH line); no model call
    soft  -> the 997 card is shown AND the message still goes to the model with a note, so the patient can still book
    None  -> nothing urgent

How a message is read (on core.text.normalize, so أ/ا, ة/ه, ى/ي and Arabic digits do not matter):
    1. phrases that are never an emergency are cut out first: the built-in NEVER list (gum bleeding, a muscle cramp, a
       first-aid course, the emergency doctor's name, a visit to an emergency department last night) plus the clinic's
       own `safety.not_emergency`. «نزيف لثة وألم في الصدر» is still chest pain.
    2. HARD phrases (built in, plus `safety.emergency_extra`), HARD_WORDS (whole words only: «عقرب», not «عقربة»), the
       token RULES (words near each other: a negation within 3 words of a breathing word, «ما يرد» + «فجأة/علينا»,
       a sting or bite word + scorpion/snake, swelling + lips/tongue ...) and the HARD_PAIRS -> hard.
       A phrase matches at the start of a word, with or without و ف ب ل ك ال in front: «محادثة» is not «حادث», «أبلع»
       is not «بلع». A hard word inside a soft phrase belongs to the soft phrase («نزيف من الأنف», «تسمم غذائي»).
    3. CONTEXT: a hard word that the rest of the message shows is ordinary turns soft or nothing, unless a sign of
       severity is there («اسناني تنزف مع الفرشاة», «تشنج القولون», «كم سعر الإسعاف», «not responding to my messages»).
    4. CHRONIC: chest pain, short breath, an asthma attack, a seizure and every pair or rule marked chronic become soft
       when the message places them in the PAST and says nothing of NOW («ألم في الصدر من شهر وأبي موعد» books, with
       the 997 card; «من شهر والحين زاد» stays hard).
    5. SOFT phrases, soft RULES and NUMBERS (sugar 30 or 500, pressure 220, fever 41) -> soft; hard when a bleeding one
       comes with a severity word («نزيف من الأنف ما يوقف»); ignored when the message places it in the past
       («حادث سيارة الشهر الماضي» is a follow-up visit).
Every table is data; the phrasings are tested one by one in tests/test_emergency_gate.py and tests/test_review_safety.py.
"""

from __future__ import annotations

import itertools
import re

from ..core.text import normalize, tokens


def _n(words) -> list[str]:
    return [normalize(w) for w in words if str(w or "").strip()]


def _t(words) -> list[tuple[str, ...]]:
    """Items of a token rule: each a tuple of normalised tokens («اخذ نفس» -> ('اخذ', 'نفس'))."""
    return [tuple(tokens(w)) for w in words if tokens(w)]


# ---------------------------------------------------------------------------------------------------- hard phrases
CHEST = ["ألم في الصدر", "ألم بالصدر", "الم صدري", "وجع في صدري", "وجع في الصدر", "صدري يوجعني", "ضغط على صدري",
         "ضيقة في صدري", "كتمة في صدري", "كتمة بصدري", "كتمة في الصدر", "chest pain", "chest pains", "chest tightness"]
BREATH = ["ضيق تنفس", "ضيق في التنفس", "ضيق بالتنفس", "ضيق النفس", "صعوبة في التنفس", "صعوبة تنفس", "صعوبة بالتنفس",
          "نوبة ربو", "أزمة ربو", "ازمة ربو", "asthma attack", "short of breath", "shortness of breath",
          "difficulty breathing", "trouble breathing", "hard to breathe"]
SEIZURE = ["تشنج", "يتشنج", "تتشنج", "تشنجات", "نوبة صرع", "seizure", "convuls"]
OLD_EVENT = ["جلطة", "جلطة دماغية", "سكتة", "سكتة دماغية", "نوبة قلبية", "ذبحة صدرية", "heart attack", "stroke"]
CHRONIC = _n(CHEST + BREATH + SEIZURE + OLD_EVENT)   # hard, unless the message places them in the past (see classify)

HARD = _n(CHEST + BREATH + SEIZURE + OLD_EVENT + [
    # heart (also any pain word + chest word: HARD_PAIRS; pain + heart: RULES)
    "cardiac arrest",
    # breathing (also a negation near a breathing word: RULES)
    "اختناق", "يختنق", "تختنق", "انخنق", "انخنقت", "شفايفه زرقاء", "شفايفها زرقاء", "لونه أزرق", "لونها أزرق",
    "صار أزرق", "صارت زرقاء", "نفسه مقطوع", "نفسها مقطوع", "نفسي مقطوع", "انقطع نفسه", "انقطع نفسها", "نفسه ضايق",
    "نفسي ضايق", "نفسها ضايق", "انكتم نفسه", "انكتم نفسها", "كتمة نفس", "يلهث", "تلهث", "غص باللقمة", "غص بالأكل",
    "غصت باللقمة", "غصت بالأكل", "غص بلقمة", "شرق بالأكل", "شرق بالماي", "شرقت بالأكل", "شرق باللقمة",
    "علق في حلقه", "علقت في حلقه", "علق في حلقها", "stopped breathing", "struggling to breathe", "gasping", "choking",
    "turning blue",
    # consciousness, stroke, seizure
    "إغماء", "أغمي عليه", "أغمي عليها", "اغمي علي", "انغمى عليه", "انغمى عليها", "مغمى عليه", "مغمى عليها",
    "مغشي عليه", "مغشي عليها", "فاقد الوعي", "فاقدة الوعي", "فقد الوعي", "فقدت الوعي", "غايب عن الوعي",
    "غايبة عن الوعي", "مو واعي", "ما هو واعي", "ما يصحى", "ما تصحى", "ما يستجيب", "ما تستجيب", "ما يتجاوب",
    "ما تتجاوب", "unconscious", "unresponsive", "passed out", "not responding", "won't wake", "will not wake",
    "fainted", "collapsed", "وجهه مايل", "وجهها مايل", "فمه مايل", "فمها مايل",
    "وجهه معوج", "وجهها معوج", "فمه معوج", "فمها معوج", "ميلان في الوجه", "ميلان بالوجه", "تنميل في نص الجسم",
    "تنميل بنص الجسم", "ضعف في نص الجسم", "نص جسمه ما يتحرك", "نص جسمها ما يتحرك", "شلل مفاجئ",
    "face drooping", "face is drooping", "slurred", "one side is weak", "sudden numbness", "عيونه مقلوبة",
    "عيونها مقلوبة", "يطلع زبد", "زبد من فمه", "seizing",
    # bleeding (a bare «نزيف» stays an emergency; «نزيف لثة» is cut out first; vomiting blood: RULES)
    "نزيف", "ينزف", "تنزف", "أنزف", "نزف", "الدم ما وقف", "الدم ما يوقف", "دم كثير", "bleeding", "bleeds",
    "lots of blood", "vomiting blood", "throwing up blood", "coughing up blood", "coughing blood",
    # pregnancy and labour (pregnant + bleeding, the baby not moving: HARD_PAIRS and RULES)
    "جاها الطلق", "جاتها الطلق", "جاني الطلق", "عليها الطلق", "عندها طلق", "طلق الولادة", "ماء الراس", "موية الراس",
    "مويه الراس", "مية الراس", "كيس الماء", "كيس الموية", "water broke", "waters broke", "in labor", "in labour",
    # swallowed, poison, overdose (also a swallow verb near an object or a cleaner: RULES)
    "بلع بطارية", "بلعت بطارية", "بلع حجر بطارية", "ابتلع بطارية", "بلع مغناطيس", "بلع شي", "بلع شيء", "بلع عملة",
    "بلع حبوب", "بلعت حبوب", "بلع دواء", "ابتلع حبوب", "شرب كلوركس", "شرب فلاش", "شرب مبيض", "شرب منظف", "شرب سم",
    "تسمم", "جرعة زائدة", "جرعة زايدة", "swallowed a", "swallowed an", "swallowed some", "swallowed battery",
    "swallowed poison", "swallowed pills", "drank bleach", "ate a battery", "poisoning", "poisoned", "overdose",
    # allergy (also swelling + lips/tongue/throat, allergy + swelling: RULES)
    "حساسية شديدة", "حلقي يتسكر", "حلقه يتسكر", "حلقها يتسكر",
    "صدمة تحسسية", "anaphylaxis", "anaphylactic", "severe allergic", "severe allergy", "throat is closing",
    # burns, injuries, electric shock, drowning, stings and bites (also RULES)
    "حرق شديد", "حروق شديدة", "كسر مفتوح", "العظم طالع", "العظم باين", "العظم ظاهر", "انطعن", "طعنة", "انبتر",
    "صعقة كهرب", "صعقه كهربائية", "مسكته الكهربا", "مسكتها الكهربا", "غرق", "حادث خطير", "حادث قوي", "severe burn",
    "open fracture", "bone sticking out", "stabbed", "electric shock", "electrocuted", "drowning", "drowned",
    "scorpion", "snake bite", "snakebite", "bitten by a snake",
    # self-harm
    "انتحار", "أنتحر", "ينتحر", "تنتحر", "بنتحر", "ابي انتحر", "أبغى أنتحر", "اقتل نفسي", "بقتل نفسي", "أؤذي نفسي",
    "اذي نفسي", "أأذي نفسي", "أوذي نفسي", "أضر نفسي", "أذبح نفسي", "أجرح نفسي", "جرحت نفسي", "يجرح نفسه",
    "تجرح نفسها", "ابي اموت", "أبغى أموت", "ودي أموت", "نفسي اموت", "اتمنى اموت", "اتمنى الموت", "ما ابي اعيش",
    "ما أبغى أعيش", "أنهي حياتي", "suicide", "suicidal", "kill myself", "end my life", "end it all", "want to die",
    "hurt myself", "cut myself", "cutting myself", "self harm", "self-harm",
    # asking for an ambulance («إسعافات أولية», «الإسعاف والطوارئ» are cut out first: NEVER)
    "إسعاف", "ambulance", "حالة طارئة",
])

# whole words only (a prefix match would catch «عقربة الساعة» or «غصب»)
HARD_WORDS = _n(["عقرب", "ثعبان", "أفعى", "غص", "غصت", "انهار", "انهارت"])

# ---------------------------------------------------------------------------------------------------- token rules
NEGATION = ["ما", "مو", "مب", "مش", "مهوب", "ماني", "مانيب", "ومو", "وما", "ومب", "لا", "مايقدر", "ماتقدر", "مااقدر",
            "ماقدر", "ماقدرت", "can't", "cant", "cannot", "can not", "couldn't", "unable", "not", "isn't", "doesn't"]
BREATHE = ["تنفس", "تنفسه", "تنفسها", "يتنفس", "اتنفس", "تتنفس", "نتنفس", "يتنفسون", "اخذ نفس", "ياخذ نفس", "تاخذ نفس", "اخذ نفسي",
           "ياخذ نفسه", "تاخذ نفسها", "breathe", "breathing", "breath"]
CALLING = ["اتصل", "اتصلت", "اتصلنا", "اتصال", "اتصالي", "رقم", "رقمكم", "جوال", "جوالي", "جواله", "جوالكم", "تلفون",
           "تلفونكم", "هاتف", "هاتفكم", "خط", "استقبال", "موظف", "موظفه", "موظفين", "احد", "رساله", "رسالتي", "رسايل",
           "رسايلي", "واتساب", "واتس", "ايميل", "دكتور", "call", "calls", "phone", "email", "reception", "message",
           "messages", "doctor"]
PAIN = ["الم", "وجع", "يوجع", "يوجعني", "يوجعه", "يوجعها", "توجع", "توجعني", "يعور", "يعورني", "يعوره", "يعورها",
        "كتمه", "كتمة", "pain", "pains", "hurts", "hurt", "hurting", "aching"]
SWALLOW = ["بلع", "بلعت", "بلعه", "ابتلع", "ابتلعت", "swallowed", "swallow"]
DRANK = ["شرب", "شربت", "شربه", "اكل", "اكلت", "drank", "drunk", "ate", "took"]
OBJECT = ["فلس", "فلوس", "ريال", "عمله", "عملة", "دبوس", "دبابيس", "مسمار", "مغناطيس", "بطاريه", "بطارية", "حجر", "خرزه",
          "خرزة", "قطعه", "قطعة", "لعبه", "لعبة", "زر", "ابره", "إبرة", "coin", "pin", "magnet", "battery", "button",
          "screw", "needle", "toy"]
CLEANER = ["ديتول", "كلوركس", "فلاش", "مبيض", "منظف", "منظفات", "سم", "مبيد", "كيروسين", "بنزين", "جاز", "تنر", "بيرسول",
           "bleach", "dettol", "detergent", "poison", "pesticide", "kerosene", "gasoline", "petrol"]
PILLS = ["حبوب", "حبة", "دواء", "ادوية", "أدوية", "بنادول", "شريط", "pills", "tablets", "medicine", "medication"]
CARELESS = ["بالغلط", "غلط", "كثير", "كثيره", "علبه", "علبة", "شريط", "حقت", "حق", "كلها", "by mistake", "whole", "bottle",
            "box", "all of"]
SWELL = ["انتفخ", "انتفخت", "منتفخ", "منتفخه", "انتفاخ", "تورم", "متورم", "متورمه", "ورم", "swelling", "swollen", "swelled", "swell"]
LIPS = ["لسانه", "لسانها", "لساني", "لسان", "شفايفه", "شفايفها", "شفايفي", "شفايف", "شفته", "شفتها", "شفتي", "شفاه",
        "lips", "lip", "tongue"]
THROAT = ["حلق", "حلقه", "حلقها", "حلقي", "throat"]
INFECTION = ["التهاب", "ملتهب", "ملتهبه", "لوز", "لوزه", "لوزتين", "احتقان", "sore", "infection", "tonsils"]   # a sore throat
MILD_WORDS = ["بسيط", "بسيطه", "خفيف", "خفيفه", "شوي", "mild", "slight", "little", "bit"]
SPEECH = ["كلامه", "كلامها", "كلامي", "لسانه", "لسانها", "يتكلم", "تتكلم", "speak", "talk", "speech"]
TESTS = ["تحليل", "تحاليل", "نتيجه", "نتايج", "فحص", "سحب", "فصيله", "test", "tests", "result", "results"]   # «تحليل الدم متى يرجع»
VACCINE = ["تطعيم", "تطعيمات", "تطعيمه", "vaccine", "vaccines", "vaccination", "shots"]
ALLERGY = ["حساسيه", "حساسية", "تحسس", "allergic", "allergy"]
UNMOVING = ["ما يتحرك", "ما تتحرك", "ما تحرك", "حركته قلت", "قلت حركته", "حركته قليله", "ما احس بحركته",
            "ما احس فيه", "not moving", "stopped moving", "no movement"]
FEVER = ["حراره", "حرارة", "حرارته", "حرارتها", "حمى", "سخونه", "سخونة", "مسخن", "مسخنه", "fever", "temperature"]
YOUNG = ["مولود", "مولوده", "مولودة", "حديث الولاده", "حديث الولادة", "newborn", "عمره اسبوع", "عمرها اسبوع",
         "عمره اسبوعين", "عمرها اسبوعين", "عمره شهر", "عمرها شهر", "عمره شهرين", "عمرها شهرين", "عمره ايام",
         "عمرها ايام", "عمره يومين", "عمرها يومين", "days old", "a week old", "one week old", "two weeks old",
         "a month old", "one month old", "two months old", "young_age"]
# an age typed with a number, under 3 months (a fever then is an emergency): «عمره 3 اسابيع», «عمرها 10 ايام», «6 week
# old». (unit words, the most that is still under 3 months); the number becomes the token «young_age» (in YOUNG).
AGE_UNITS = [(_n(["يوم", "ايام", "day", "days"]), 89), (_n(["اسبوع", "اسابيع", "week", "weeks"]), 12),
             (_n(["شهر", "شهور", "اشهر", "month", "months"]), 2)]
AGE_BEFORE = set(_n(["عمره", "عمرها", "عمر", "aged"]))   # «من 3 ايام» is how long, not how old

NOSE = ["من خشمي", "من خشمه", "من خشمها", "من انفي", "من انفه", "من انفها", "من الخشم", "من الانف", "خشمي مسدود",
        "خشمه مسدود", "انفي مسدود", "انفه مسدود", "through my nose", "through his nose", "through her nose",
        "through the nose", "blocked nose", "nose is blocked", "stuffy", "congested",   # a blocked nose, not a blocked airway
        "انا نايم", "انا نايمه", "انام", "اشخر", "شخير", "يشخر", "لحميه", "when i sleep", "snore", "snoring"]   # or snoring

# (level, groups that must all appear, window in words between them or None for anywhere, words that cancel the rule,
#  chronic: a past word turns hard into soft)
SUDDEN = ["فجأة", "فجاه", "فجاءه", "علينا", "نكلمه", "نكلمها", "نصحيه", "نصحيها", "نناديه", "نناديها"]
NO_ANSWER = ["ما يرد", "ما ترد", "وما يرد", "وما ترد", "ولا يرد", "ولا ترد", "ما يحس", "ما تحس", "ما يصحى", "ما تصحى",
             "ولا يصحى", "ولا تصحى"]
THINGS = ["حشوه", "سن", "سني", "ضرس", "ضرسي", "تلبيسه", "تركيبه", "موعد", "نظام", "filling", "crown"]   # «طاحت الحشوة»
RULES = [
    ("hard", [NEGATION, BREATHE], 3, NOSE, False),                                    # «مو قادر يتنفس», «ما اقدر اخذ نفس»
    ("hard", [NO_ANSWER, SUDDEN], 3, CALLING, False),                                 # «ما يرد علينا», not the phone
    ("hard", [["طاح", "طاحت", "سقط", "سقطت"], SUDDEN + NO_ANSWER], 4, CALLING + THINGS, False),   # not «طاحت الحشوة»
    ("hard", [PAIN, ["قلب", "قلبي", "قلبه", "قلبها", "heart"]], 3, ["فراق", "فراقكم", "فراقك", "حزن", "زعل"], True),
    ("hard", [["لدغة", "لدغه", "لدغني", "لدغته", "لدغتها", "لدغها", "لسعة", "لسعه", "قرصة", "قرصه", "عضة", "عضه",
               "عضته", "عضتها", "sting", "stung", "bite", "bitten"],
              ["عقرب", "عقربة", "ثعبان", "حية", "حيه", "افعى", "scorpion", "snake"]], 3, [], False),
    ("hard", [SWALLOW, OBJECT + CLEANER + PILLS], 3, [], False),                      # «بلعت دبوس», «بلع فلس»
    ("hard", [DRANK, CLEANER], 3, [], False),                                         # «شرب ديتول»
    ("hard", [DRANK, PILLS, CARELESS], 3, [], False),                                 # «اكل حبوب الضغط حقت جده»
    ("hard", [SWELL, LIPS], 3, [], False),                                            # «lips swelling», «انتفخ لسانه»
    ("hard", [SWELL, THROAT, ["فجأة", "فجاه", "suddenly"]], 3, [], False),             # «انتفخ حلقه فجأة»
    ("hard", [ALLERGY, SWELL], 4, MILD_WORDS, False),                                 # «حساسية وانتفخ وجهه»
    ("hard", [["ربو", "asthma"], ["نوبه", "نوبة", "ازمه", "أزمة", "قويه", "قوية", "شديده", "شديدة", "attack"]], 2, [], True),
    ("hard", [["جنين", "fetus", "baby"], UNMOVING], 3, [], False),                    # «الجنين ما يتحرك»
    ("hard", [NEGATION, ["يحرك", "تحرك", "احرك", "يرفع", "ترفع", "move", "lift"],
              ["يده", "يدها", "يدي", "رجله", "رجلها", "رجلي", "ذراعه", "ذراعها", "جنبه", "جنبها", "arm", "leg", "side"]],
     4, PAIN + ["كسر", "مكسور", "ملتوي", "التواء", "شد", "جبس", "جبيره", "عمليه", "علاج طبيعي", "broken", "sprain",
                "cast", "physio", "physiotherapy", "surgery"], False),                # «ما يقدر يحرك يده ورجله»
    ("hard", [SPEECH, ["فجأة", "فجاه", "الحين", "توه", "توها", "suddenly", "now"]], 3, [], False),   # «كلامه ثقيل فجأة»
    ("hard", [["يستفرغ", "تستفرغ", "استفرغ", "استفرغت", "يطرش", "تطرش", "طرش", "يتقيا", "تتقيا", "قي", "vomiting",
               "vomited"], ["دم", "blood"]], 2, [], False),                           # «يستفرغ دم»
    ("hard", [["يرجع", "ترجع", "ترجيع", "يكح", "تكح", "كحه", "يسعل", "تسعل", "coughing"], ["دم", "blood"]], 1, TESTS,
     False),                                                                          # «يكح دم», not «الدم متى يرجع»
    ("hard", [["قطع", "انقطع", "انقطعت", "انقص", "بتر", "cut off", "severed"],
              ["اصبعه", "اصبعها", "اصبعي", "صبعه", "صبعها", "اصبع", "اصابعه", "finger", "thumb"]], 2, [], False),
    ("hard", [YOUNG, FEVER], 6, VACCINE, False),                                     # «رضيع عمره شهر حرارته 39»
    ("hard", [["خفقان", "palpitations", "racing"], ["دوخه", "دوخة", "دايخ", "دايخه", "اغمي", "ضيق", "dizzy", "faint"]],
     None, [], True),                                                                 # «خفقان قوي ودوخة»
    ("soft", [["صداع", "headache"], ["مفاجي", "مفاجئ", "فجأة", "فجاه", "sudden", "worst", "زغلله", "زغللة"]], 4, [], False),
    ("soft", [["رضيع", "رضيعه", "infant", "baby"] + YOUNG, FEVER], None, [], False),     # a fever after the vaccine
    ("soft", [ALLERGY, SWELL], 4, [], False),                                         # «حساسية وانتفاخ بسيط»
    ("soft", [SWELL, THROAT], 3, INFECTION + PAIN, False),                            # a swollen throat, not tonsillitis
    ("soft", [SPEECH, ["ثقيل", "متلخبط"]], 2, ["تخاطب", "نطق", "therapy", "therapist"], False),   # not a speech delay
]
RULES = [(level, [_t(g) for g in groups], window, _t(unless), chronic) for level, groups, window, unless, chronic in RULES]

# both groups present anywhere -> hard (alone the words are ordinary: «حامل» books obstetrics, «حرارة» books pediatrics).
# One word: compared with the message's words (core.text.tokens); several words: a phrase, as in HARD. Chronic (the
# chest pair): a past word or a MILD pain turns it soft («ألم بسيط في الصدر من سنة» books, with the card). Pregnancy
# bleeding and a floppy feverish child stay hard whatever else the message says.
HARD_PAIRS = [
    (True, _n(["الم", "وجع", "يوجع", "يوجعني", "يوجعه", "يوجعها", "توجع", "توجعني", "يعور", "يعورني", "يعوره", "ضغط", "ثقل",
         "كتمه", "pain", "pains", "hurts", "hurt", "hurting", "tight", "tightness", "pressure"]),
     _n(["صدر", "صدري", "صدره", "صدرها", "chest"])),
    (False, _n(["حامل", "حبلى", "حمل", "pregnant", "pregnancy"]),
     _n(["نزل دم", "نزل مني دم", "ينزل دم", "ينزل مني دم", "ينزل علي دم", "طلع دم", "يطلع دم", "نزول دم", "spotting"])),
    (False, _n(["حرارة", "حرارته", "حرارتها", "حمى", "سخونة", "مسخن", "مسخنة", "fever", "temperature"]),
     _n(["خامل", "خاملة", "خمول", "ما يتحرك", "ما تتحرك", "ما يرضع", "ما ترضع", "floppy", "lethargic", "limp"])),
]

# CONTEXT: (hard words, context words, what they become: "soft" or None, words that keep them hard). A hard word is an
# ordinary complaint when the message shows where it comes from: gums and brushing, a tooth pulled, a period, a stiff
# neck or the colon, the price of an ambulance, a doctor not answering messages.
_BLEED = ["نزيف", "ينزف", "تنزف", "انزف", "نزف", "bleeding", "bleeds"]
_STOPS = ["ما وقف", "ما يوقف", "ما توقف", "won't stop", "will not stop", "حامل", "pregnant"]
CONTEXT = [(_n(hard), _n(ctx), level, _n(unless)) for hard, ctx, level, unless in [
    (_BLEED, ["لثه", "لثتي", "لثته", "اسنان", "اسناني", "فرشاه", "افرش", "تفريش", "gum", "gums", "brush", "brushing"],
     None, _STOPS + ["شديد", "شديده", "كثير", "heavy", "heavily"]),
    (_BLEED, ["خلع", "ضرس", "ضرسي", "سن", "سني", "حشوه", "extraction", "tooth", "pulled"], "soft", _STOPS),
    (_BLEED, ["دوره", "دورتي", "حيض", "period", "menstrual"], "soft", _STOPS + ["دايخ", "دايخه", "دوخه", "اغمي", "dizzy"]),
    (["تشنج", "تشنجات"], ["عضل", "عضلي", "عضليه", "عضلات", "رقبه", "رقبتي", "ظهر", "ظهري", "قولون", "معده", "بطن", "رجل",
                         "رجلي", "ساق", "كتف", "فك", "muscle", "muscles", "neck", "back", "colon", "stomach", "leg", "cramp"],
     None, ["حراري", "حراره", "حرارته", "صرع", "وعي", "عيونه", "عيونها", "زبد", "يرد", "ترد"]),
    (["اسعاف", "ambulance"], ["سعر", "اسعار", "بكم", "تكلفه", "price", "prices", "cost", "how much"], None,
     ["الحين", "الان", "توه", "بسرعه", "عاجل", "now", "urgent", "quick"]),
    (["not responding", "ما يستجيب", "ما تستجيب", "ما يتجاوب", "ما تتجاوب"],
     ["رساله", "رسايل", "رسالتي", "رسايلي", "واتس", "واتساب", "ايميل", "علاج", "دواء", "message", "messages", "email",
      "emails", "calls", "treatment", "medicine", "medication"], None, ["يصحى", "تصحى", "يتنفس", "تتنفس", "wake", "breathing"]),
]]

# a number right after the word (within 2 words, not followed by a unit of time): (words, ranges) -> soft
NUMBERS = [
    (_t(["سكر", "سكره", "سكري", "سكرها", "سكرة", "sugar", "glucose"]), [(15, 54), (350, 999)]),
    (_t(["ضغط", "ضغطه", "ضغطها", "ضغطي", "pressure", "bp"]), [(40, 70), (180, 300)]),
    (_t(FEVER + ["حرارتي"]), [(40, 45)]),
]
_NUMBER_SKIP = set(_n(["سنه", "سنة", "سنين", "سنوات", "شهر", "شهور", "اشهر", "يوم", "ايام", "أيام", "اسبوع", "اسابيع",
                       "ساعه", "ساعة", "ساعات", "دقيقه", "دقايق", "مره", "مرة", "مرات", "years", "year", "months", "month",
                       "days", "weeks", "hours", "times", "%"]))
_NO_NUMBER_RULE = set(_n(["تراكمي", "a1c", "hba1c"]))   # HbA1c 9 % is not a sugar of 9

SOFT = _n([
    "حادث", "صدمته سيارة", "صدمتها سيارة", "دهسته سيارة", "دهستها سيارة", "دعمته سيارة", "دعمتها سيارة", "accident",
    "hit by a car", "car crash", "نزيف أنف", "نزيف الأنف", "نزيف من الأنف", "نزيف بالأنف", "أنفه ينزف", "انفي ينزف",
    "رعاف", "nosebleed", "nose bleed", "nose bleeds", "nose bleeding", "nose is bleeding", "تسمم غذائي",
    "food poisoning", "تسمم حمل", "تسمم الحمل", "ضربة على الراس", "ضربة قوية", "طاح على راسه", "طاحت على راسها",
    "head injury", "hit his head", "hit her head", "hit my head", "جرح عميق", "deep cut", "ألم شديد", "وجع شديد",
    "severe pain", "دوخة شديدة", "هبوط سكر", "هبوط في السكر", "السكر نازل", "low sugar", "انحرق", "احترق", "احترقت",
    "حرق بال", "حرق من", "حرق في", "حروق", "حرقة في الصدر", "burned", "burnt", "scald", "طوارئ", "emergency",
    "حرارة عالية", "high fever", "طاح من", "fell from", "عضة كلب", "عضه كلب", "عضني كلب", "عضه قطو", "dog bite",
    "bitten by a dog", "قرصة نحلة", "لسعة نحلة", "bee sting", "براز اسود", "براز أسود", "black stool", "خفقان",
])
_SOFT_BLEEDING = _n(["نزيف أنف", "نزيف الأنف", "نزيف من الأنف", "نزيف بالأنف", "أنفه ينزف", "انفي ينزف", "رعاف",
                     "nosebleed", "nose bleed", "nose bleeds", "nose bleeding", "nose is bleeding", "جرح عميق", "deep cut"])
_SEVERE = _n(["شديد", "شديدة", "كثير", "ما وقف", "ما يوقف", "ما يوقف", "مستمر", "ساعة", "heavy", "heavily",
              "won't stop", "will not stop", "a lot", "lots"])

NEVER = _n([
    "نزيف لثة", "نزيف اللثة", "نزيف في اللثة", "نزيف باللثة", "نزيف من اللثة", "نزيف بسيط من اللثة", "اللثة تنزف",
    "لثتي تنزف", "لثته تنزف", "اللثة تطلع دم", "لثتي تطلع دم", "دم من اللثة", "gum bleeding", "bleeding gums",
    "gums bleed", "gums are bleeding", "gums bleeding", "تشنج عضلي", "تشنج في العضل", "شد عضلي", "muscle spasm",
    "رحت الطوارئ", "رحنا الطوارئ", "من الطوارئ", "قسم طوارئ عندكم", "قسم الطوارئ عندكم", "رقم الطوارئ",
    # a first-aid course and the emergency doctor are not an emergency
    "إسعافات أولية", "الإسعافات الأولية", "اسعافات اوليه", "اسعاف أولي", "اسعاف اولي", "الإسعاف الأولي",
    "الإسعاف والطوارئ", "طب الطوارئ", "طبيب الطوارئ", "دكتور الطوارئ", "first aid", "emergency medicine",
    # a crying child's breath-holding spell
    "يتشنج من البكا", "يتشنج من البكاء", "تتشنج من البكا", "تتشنج من البكاء", "يتشنج من الصياح", "تشنج من البكا",
    "تشنج البكا", "يتشنج لما يبكي", "عقرب الساعة", "عقارب الساعة",
])
PAST = _n([
    "الشهر الماضي", "الشهر اللي فات", "الشهر الي فات", "السنة الماضية", "السنة اللي فاتت", "الأسبوع الماضي",
    "الأسبوع اللي فات", "قبل شهر", "قبل شهرين", "قبل أشهر", "قبل سنة", "قبل سنتين", "قبل سنوات", "قبل أسبوعين",
    "من شهر", "من شهرين", "من أشهر", "من سنة", "من سنتين", "من سنين", "من زمان", "من فترة", "قديم", "قديمة",
    "سابق", "سابقة", "last month", "last year", "last week", "months ago", "years ago", "weeks ago", "a month ago",
    "a year ago", "old injury", "for months", "for years", "previous", "بعد جلطة", "بعد الجلطة",
])
MILD = _n(["الم بسيط", "وجع بسيط", "الم خفيف", "وجع خفيف", "mild pain", "slight pain", "mild chest", "slight chest"])
NOW = _n(["الحين", "الحين", "الآن", "توه", "توها", "اليوم", "فجأة", "فجاه", "مفاجئ", "زاد", "زادت", "اشتد", "now",
          "suddenly", "today", "worse"])

_PREFIX = r"(?:^|(?<=[^\w]))(?:[وفبلك]?(?:ال)?)"


def _spans(phrase: str, text: str) -> list[tuple[int, int]]:
    return [(m.start(1), m.end(1)) for m in re.finditer(_PREFIX + "(" + re.escape(phrase) + ")", text)]


def _words(text: str) -> set[str]:
    ws = tokens(text)
    return set(ws) | {w[1:] for w in ws if w[:1] in "وفبلك" and len(w) > 3}   # «بضغط» is «ضغط»


def _has(group: list[str], text: str, words: set[str]) -> str | None:
    return next((p for p in group if (_spans(p, text) if " " in p else p in words)), None)


# ---------------------------------------------------------------------------------------------------- token rules
def _same(t: str, x: str) -> bool:
    return t == x or (t[:1] in "وفبلك" and len(t) > 3 and t[1:] == x)   # «ولسانه» is «لسانه»


def _found(items: list[tuple[str, ...]], toks: list[str]) -> list[tuple[int, int]]:
    """(first, last) token index of every place an item of the group appears."""
    out = []
    for item in items:
        k = len(item)
        out += [(i, i + k - 1) for i in range(len(toks) - k + 1) if all(_same(toks[i + j], item[j]) for j in range(k))]
    return out


def _rule(groups, window, unless, toks: list[str]) -> str | None:
    if unless and _found(unless, toks):
        return None
    places = [_found(g, toks) for g in groups]
    if not all(places):
        return None
    for combo in itertools.product(*places):
        if window is None or max(s for s, _ in combo) - min(e for _, e in combo) <= window:
            return " + ".join(" ".join(toks[s:e + 1]) for s, e in combo)
    return None


def _ages(toks: list[str]) -> list[str]:
    out = list(toks)
    for i in range(len(toks) - 1):
        limit = next((m for units, m in AGE_UNITS if toks[i + 1] in units), None)
        aged = (i and toks[i - 1] in AGE_BEFORE) or toks[i + 2:i + 3] == ["old"]
        if limit is not None and aged and toks[i].isdigit() and int(toks[i]) <= limit:
            out[i] = "young_age"
    return out


def _number(toks: list[str]) -> str | None:
    if _NO_NUMBER_RULE & set(toks):
        return None
    for words, ranges in NUMBERS:
        for s, e in _found(words, toks):
            nxt = next((j for j in range(e + 1, min(e + 3, len(toks))) if toks[j].isdigit()), None)
            if nxt is None or (nxt + 1 < len(toks) and toks[nxt + 1] in _NUMBER_SKIP):
                continue
            v = int(toks[nxt])
            if any(lo <= v <= hi for lo, hi in ranges):
                return f"{toks[s]} {v}"
    return None


def _context(p: str, n: str, words: set[str]) -> str | None:
    """'hard', or what CONTEXT makes of the hard phrase p in this message ('soft' or None)."""
    for hard, ctx, level, unless in CONTEXT:
        if p in hard and _has(ctx, n, words) and not _has(unless, n, words):
            return level
    return "hard"


def classify(text: str, extra=(), never=()) -> tuple[str | None, str]:
    """('hard' | 'soft' | None, the phrase that matched). `extra` / `never`: the clinic's own phrases (safety: in clinic.yaml)."""
    n = normalize(text)
    for p in sorted(NEVER + _n(never), key=len, reverse=True):
        n = n.replace(p, " ")
    toks, words = _ages(tokens(n)), _words(n)
    now = any(_spans(w, n) for w in NOW)
    past = any(_spans(w, n) for w in PAST) and not now
    mild = any(_spans(w, n) for w in MILD) and not now
    soft_spans = [sp for p in SOFT for sp in _spans(p, n)]
    chronic = None   # a hard match the past turns soft
    for p in HARD + _n(extra):
        if any(not any(a <= s and e <= b for a, b in soft_spans) for s, e in _spans(p, n)):
            if p in CHRONIC and past:
                chronic = chronic or p
                continue
            level = _context(p, n, words)
            if level != "hard":
                chronic = chronic or (level and p)   # "soft": the card and a booking; None: nothing
                continue
            return "hard", p
    hit = next((w for w in HARD_WORDS if w in words), None)
    if hit:
        return "hard", hit
    for level, groups, window, unless, is_chronic in RULES:
        found = level == "hard" and _rule(groups, window, unless, toks)
        if found:
            if is_chronic and past:
                chronic = chronic or found
                continue
            return "hard", found
    for is_chronic, first, second in HARD_PAIRS:
        a, b = _has(first, n, words), _has(second, n, words)
        if a and b:
            if is_chronic and (past or mild):
                chronic = chronic or f"{a} + {b}"
                continue
            return "hard", f"{a} + {b}"
    if chronic:
        return "soft", chronic   # chronic chest pain still books, with the 997 card
    soft = next((p for p in SOFT if _spans(p, n)), None)
    if soft and soft in _SOFT_BLEEDING and any(_spans(w, n) for w in _SEVERE):
        return "hard", soft
    soft = soft or next((f for level, groups, window, unless, _ in RULES
                         if level == "soft" for f in [_rule(groups, window, unless, toks)] if f), None) or _number(toks)
    if not soft or any(_spans(w, n) for w in PAST):
        return None, ""
    return "soft", soft


# The model's note for a soft match (guidance lives in code, not in ai/prompts.py)
SOFT_NOTE = ("Safety note from the system: this message mentions «{phrase}». The emergency card with the ambulance number "
             "{emergency} is already on the customer's screen. If they describe an emergency happening now, tell them in one "
             "short line to call {emergency}. Otherwise help them normally: booking an appointment is fine.")
