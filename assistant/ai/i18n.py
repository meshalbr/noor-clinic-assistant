"""English for patients who write in English (expats). The model answers in the patient's language by itself (its
instructions say so); this file translates the FIXED messages the code writes (confirmations, safety refusals,
hand-offs, code messages) and the words the channels add (buttons, code card, disclosure).

Language is per conversation: a message mostly in Latin letters switches it to English, one mostly in Arabic switches
it back (conversations.lang). Anything not listed here stays as it is, so a missing translation is visible, not wrong.
"""

from __future__ import annotations

import re

_LATIN = re.compile(r"[A-Za-z]")
_ARABIC = re.compile(r"[؀-ۿ]")


def language_of(text: str) -> str | None:
    """'en', 'ar', or None when the message says nothing (only digits, emoji, a code)."""
    latin, arabic = len(_LATIN.findall(text or "")), len(_ARABIC.findall(text or ""))
    if latin >= 3 and latin >= 2 * arabic:
        return "en"
    if arabic >= 2 and arabic > latin:
        return "ar"
    return None


# fixed replies written by the code (exact text)
EXACT = {
    "هذا الطلب منتهي أو تم تنفيذه.": "This request has expired or was already done.",
    "انتهت صلاحية الطلب. اطلبه مرة ثانية لو سمحت.": "This request has expired. Please ask again.",
    "تمام، ما غيرت شي. تبي شي ثاني؟": "OK, nothing was changed. Anything else?",
    "هذا الطلب تم تنفيذه.": "This request was already done.",
    "ما قدرت أنفذ الطلب. أحولك لموظف؟": "I couldn't complete the request. Shall I transfer you to a staff member?",
    "اكتب رسالتك لو سمحت.": "Please write your message.",
    "حياك الله، فريق خدمة العملاء بيرد عليك بأقرب وقت.": "Welcome! Our team will reply to you as soon as possible.",
    "خلني أتأكد لك من المواعيد المتاحة: وش التخصص واليوم اللي يناسبك؟": "Let me check the available times: which specialty and day suit you?",
    "ما أقدر أأكد لك هالمعلومة من بيانات العيادة. تبي أحولك لموظف يتأكد لك؟": "I can't confirm that from the clinic's information. Shall I transfer you to a staff member?",
    "ما أقدر أعطي نصائح علاجية أو جرعات أدوية، هذا يحدده الطبيب. تبي أحجز لك موعد؟": "I can't give treatment advice or medicine doses; the doctor decides that. Shall I book you an appointment?",
    "عذرًا، ما أقدر أجاوب على هذا. تبي أحولك لموظف؟": "Sorry, I can't answer that. Shall I transfer you to a staff member?",
    "انتهت صلاحية الرمز. اطلب رمز جديد.": "The code has expired. Please ask for a new one.",
    "محاولات كثيرة. اطلب رمز جديد أو كلم موظف.": "Too many attempts. Ask for a new code or talk to a staff member.",
    "هذي أقرب المواعيد المتاحة 👇 اختر اللي يناسبك.": "Here are the nearest available times 👇 pick the one that suits you.",
}

# A refused change (ToolError code) in words a person reads; the ToolError's own English is written for the model.
# The one map for the chat's Confirm button (ai/actions.py: "ar", and "en" through to_en), the reception desk
# (api/reception.py: "desk", else "ar") and the WhatsApp reminder and offer buttons (reminders.py). {hours}: notice time.
REFUSED = {
    "slot_taken": {"ar": "للأسف الموعد انحجز قبل لحظات. أدور لك وقت ثاني؟", "en": "Sorry, that slot was just taken. Shall I look for another time?",
                   "desk": "هذا الوقت انحجز للتو. اختر وقتاً آخر."},
    "slot_in_past": {"ar": "هذا الوقت مضى. أدور لك وقت ثاني؟", "en": "That time has passed. Shall I look for another time?",
                     "desk": "هذا الوقت مضى. اختر وقتاً قادماً."},
    "slot_too_soon": {"ar": "هذا الوقت قريب مرة، والعيادة تحتاج مهلة قبل الموعد. أدور لك وقت أبعد شوي؟",
                      "en": "That time is too soon; the clinic needs more notice. Shall I look for a later time?"},
    "slot_too_far": {"ar": "هذا الوقت أبعد من المدة اللي تحجز فيها العيادة. أدور لك وقت أقرب؟",
                     "en": "That time is further ahead than the clinic books. Shall I look for an earlier time?"},
    "not_found": {"ar": "ما لقيت هالموعد. أدور لك وقت ثاني؟", "en": "I couldn't find that appointment or time. Shall I look for another time?",
                  "desk": "الموعد أو الوقت غير موجود. حدّث الصفحة."},
    "not_active": {"ar": "هذا الموعد ملغي أو منتهي.", "en": "This appointment is cancelled or over.",
                   "desk": "هذا الموعد لم يعد قائماً (ملغي أو تم)."},
    "policy_24h": {"ar": "ما يمكن التغيير قبل الموعد بأقل من {hours} ساعة.",
                   "en": "Changes are not possible less than {hours} hours before the appointment."},
    "policy_late_cancel": {"ar": "الموعد قريب وما أقدر أغيره من هنا. أحولك لموظف يكمل معك؟",
                           "en": "The appointment is too close for me to change it here. Shall I transfer you to a staff member?"},
    "policy_no_show": {"ar": "الحجز هذي المرة يكون عن طريق موظف العيادة. أحولك لموظف؟",
                       "en": "This time the booking is made by the clinic's staff. Shall I transfer you to a staff member?"},
    "policy_overlap": {"ar": "عندك موعد ثاني في نفس الوقت. أدور لك وقت ثاني؟",
                       "en": "You already have another appointment at that time. Shall I look for another time?",
                       "desk": "للمراجع موعد آخر في نفس الوقت."},
    "policy_age": {"ar": "هذا التخصص ما يناسب عمر المراجع حسب نظام العيادة. أحولك لموظف؟",
                   "en": "This specialty does not fit the patient's age under the clinic's rules. Shall I transfer you to a staff member?",
                   "desk": "عمر المراجع لا يناسب هذا التخصص."},
    "policy_one_per_specialty": {"ar": "عندك موعد قائم في هذا التخصص. تبي أنقله بدل ما أحجز موعد ثاني؟",
                                 "en": "You already have an appointment in this specialty. Shall I move it instead of booking a second one?",
                                 "desk": "للمراجع موعد قائم في هذا التخصص. انقل موعده بدل حجز موعد ثانٍ."},
    "policy_same_specialty": {"ar": "النقل يكون لوقت في نفس التخصص. أدور لك وقت ثاني؟",
                              "en": "An appointment can only move to a time in the same specialty. Shall I look for another time?",
                              "desk": "النقل فقط إلى وقت في نفس التخصص."},
}
EXACT.update({r["ar"]: r["en"] for r in REFUSED.values() if "{" not in r["ar"]})


def refused(code: str, lang: str = "ar", **kw) -> str:
    """The text for a refused change: lang "ar", "en" or "desk" (staff wording; the patient's Arabic when it has none).
    An unknown code: «ما قدرت أنفذ الطلب»."""
    row = REFUSED.get(code) or {"ar": "ما قدرت أنفذ الطلب. أحولك لموظف؟", "en": EXACT["ما قدرت أنفذ الطلب. أحولك لموظف؟"]}
    return (row.get(lang) or row["ar"]).format(**kw)

# fixed replies with a value inside (phone number, attempts, day, doctor ...)
PATTERNS = [
    (re.compile(r"^وصلنا الحد الأعلى لهالمحادثة\. تقدر تتصل على (\S+) أو تبدأ محادثة جديدة\.$"),
     r"This conversation has reached its limit. You can call \1 or start a new conversation."),
    (re.compile(r"^المساعد مشغول اليوم\. حولت طلبك لموظف، أو اتصل على (\S+)\.$"),
     r"The assistant is busy today. I've passed your request to a staff member, or call \1."),
    (re.compile(r"^النظام مشغول لحظات\. حولت طلبك لموظف بيتواصل معك، أو اتصل على (\S+)\.$"),
     r"The system is busy for a moment. A staff member will contact you, or call \1."),
    (re.compile(r"^الرمز غير صحيح\. باقي (\d+) محاولات\.$"), r"Wrong code. \1 attempts left."),
    (re.compile(r"^تم حجز موعدك ✅ (.+) مع (.+) في (.+)\. رقم الموعد (\d+)\.(?: احضر قبل الموعد ب(ربع ساعة|نص ساعة|ـ\d+ دقيقة)\.)?$"),
     lambda m: f"Your appointment is booked ✅ {m[1]} with {m[2]} at {m[3]}. Appointment number {m[4]}." + (
         f" Please arrive {({'ربع ساعة': '15', 'نص ساعة': '30'}).get(m[5]) or m[5][1:-6]} minutes early." if m[5] else "")),
    (re.compile(r"^ما يمكن التغيير قبل الموعد بأقل من (\d+) ساعة\.$"), r"Changes are not possible less than \1 hours before the appointment."),
    (re.compile(r"^تم إلغاء الموعد ✅ \((.+)\)\.$"), r"The appointment is cancelled ✅ (\1)."),
    (re.compile(r"^تم تغيير الموعد ✅ الموعد الجديد (.+) مع (.+) في (.+)\.$"), r"Your appointment was moved ✅ new time \1 with \2 at \3."),
]

# the review card's summary, written by the code (clinic_tools/tools.py)
SPECIALTY_EN = {"جلدية": "dermatology", "أسنان": "dental", "أطفال": "pediatrics", "طب الأسرة": "family medicine", "عيون": "eye",
                "عظام": "orthopedics", "أنف وأذن وحنجرة": "ENT", "نساء وولادة": "women's health", "باطنية": "internal medicine",
                "قلب": "cardiology", "نفسية": "mental health", "علاج طبيعي": "physiotherapy", "تغذية": "nutrition",
                "جراحة عامة": "general surgery", "مسالك بولية": "urology", "مخ وأعصاب": "neurology", "غدد وسكري": "endocrinology",
                "تجميل": "cosmetic"}
SUMMARIES = [
    (re.compile(r"^حجز موعد (.+?) مع (.+) في (.+)، (.+)، للمراجع (.+)\.$"), "Book a {0} appointment with {1} at {2}, {3}, for {4}."),
    (re.compile(r"^إلغاء موعد (.+?) مع (.+)، (.+)، للمراجع (.+)\.$"), "Cancel the {0} appointment with {1}, {2}, for {3}."),
    (re.compile(r"^تغيير موعد (.+?) من (.+) إلى (.+) مع (.+) في (.+)\.$"), "Move the {0} appointment from {1} to {2} with {3} at {4}."),
]


def summary_en(text: str, names_en: dict | None = None) -> str:
    """The review card in English. `names_en`: the clinic's specialties, Arabic -> English (search.specialties_en), so
    a clinic's own specialty reads in English too."""
    for rx, fmt in SUMMARIES:
        m = rx.match(text)
        if m:
            g = list(m.groups())
            g[0] = (names_en or {}).get(g[0]) or SPECIALTY_EN.get(g[0], g[0])
            out = fmt.format(*g)
            if out.startswith("Book a ") and g[0][:1].lower() in "aeiou":
                out = "Book an " + out[len("Book a "):]
            return day_en(out)
    return text


_WEEKDAYS = {"السبت": "Saturday", "الأحد": "Sunday", "الاثنين": "Monday", "الثلاثاء": "Tuesday", "الأربعاء": "Wednesday",
             "الخميس": "Thursday", "الجمعة": "Friday"}


def day_en(label: str) -> str:
    """«الخميس 2026-12-03 الساعة 17:00» -> «Thursday 2026-12-03 at 17:00»."""
    out = label.replace(" الساعة ", " at ")
    for ar, en in _WEEKDAYS.items():
        out = out.replace(ar, en)
    return out


def to_en(text: str) -> str:
    if not text:
        return text
    if text in EXACT:
        return EXACT[text]
    for rx, repl in PATTERNS:
        if rx.match(text):
            return day_en(rx.sub(repl, text))
    return text


# words the channels add around the answer (WhatsApp, Instagram/Messenger)
CHANNEL = {
    "ar": {"disclosure": "🤖 معك {assistant}، المساعد الذكي لـ{clinic}. للحالات الطارئة اتصل {emergency}.",
           "code_sent": "🔒 أرسلنا رمز من 6 أرقام للجوال المسجل المنتهي بـ {end}.",
           "code_maybe": "🔒 إذا كان الرقم مسجل عندنا بجوال، وصلك رمز على الجوال المسجل. ما وصلك رمز خلال دقيقتين؟ اكتب «كلم موظف» ويتواصلون معك، أو اتصل على العيادة أو زرها.",
           "code_type": "اكتب الرمز هنا (الأرقام فقط). صالح {minutes} دقائق.",
           "demo_code": "نسخة تجريبية: الرمز هو {code}",
           "slots_body": "اختر الموعد اللي يناسبك 👇",
           "slots_button": "المواعيد المتاحة",
           "slots_section": "المواعيد",
           "review": "✋ راجع الطلب قبل التنفيذ",
           "confirm": "تأكيد",
           "cancel": "إلغاء",
           "handoff": "تم تحويلك لموظف ✓",
           "emergency": "🚑 حالة طارئة؟ اتصل بالإسعاف فورًا: {number}",
           "heard": "🎤 سمعت: «{text}»",
           "not_heard": "ما قدرت أسمع الرسالة الصوتية بوضوح 🙏 ممكن تكتب طلبك؟",
           "verified": "✅ تم التحقق",
           "only_text": "حاليًا أقدر أساعدك بالرسائل المكتوبة والصوتية فقط ✍️🎤 اكتب طلبك وأنا حاضر.",
           "slow_down": "رسائل كثيرة ورا بعض، انتظر دقيقة وكمّل لو سمحت.",
           "staff_reply": "👤 من فريق العيادة:\n{text}",
           "more_doctors": "دكاترة ثانيين",
           "doctor_ask": "أبي مواعيد {doctor}",
           "doctor_times": "مواعيد {doctor} المتاحة 👇",
           "doctor_none": "ما فيه مواعيد متاحة مع {doctor} حاليًا. أدور لك مع دكتور ثاني؟",
           "human_quick": "أبشر، حولتك لموظف وبيتواصل معك قريب. ولو مستعجل اتصل على {phone}.",
           "no_fact": "ما عندي هالمعلومة الحين، تبي أحولك لموظف؟",
           },
    "en": {"disclosure": "🤖 This is {assistant}, the AI assistant of {clinic}. For emergencies call {emergency}.",
           "code_sent": "🔒 We sent a 6-digit code to the registered phone ending in {end}.",
           "code_maybe": "🔒 If this number is registered with us with a mobile, a code was sent to that mobile. No code within two minutes? Write «talk to staff» and they will contact you, or call or visit the clinic.",
           "code_type": "Type the code here (digits only). Valid for {minutes} minutes.",
           "demo_code": "Demo version: the code is {code}",
           "slots_body": "Pick the time that suits you 👇",
           "slots_button": "Available times",
           "slots_section": "Times",
           "review": "✋ Please review before anything changes",
           "confirm": "Confirm",
           "cancel": "Cancel",
           "handoff": "You've been transferred to a staff member ✓",
           "emergency": "🚑 Emergency? Call an ambulance now: {number}",
           "heard": "🎤 I heard: «{text}»",
           "not_heard": "I couldn't hear the voice note clearly 🙏 could you type your request?",
           "verified": "✅ Verified",
           "only_text": "For now I can help with text and voice messages only ✍️🎤 please write your request.",
           "slow_down": "Many messages in a row; please wait a minute and continue.",
           "staff_reply": "👤 From the clinic's team:\n{text}",
           "more_doctors": "Other doctors",
           "doctor_ask": "I'd like {doctor}'s times",
           "doctor_times": "{doctor}'s available times 👇",
           "doctor_none": "{doctor} has no free times right now. Shall I look with another doctor?",
           "human_quick": "Sure, I've transferred you to a staff member who will contact you soon. If it's urgent, call {phone}.",
           "no_fact": "I don't have that information right now. Shall I transfer you to a staff member?",
           },
}


# the emergency answer written by the code (ai/safety.emergency_text): with or without the clinic's own emergency department
EMERGENCY = {
    "ar": {"no_dept": "إذا الحالة طارئة اتصل الآن على الإسعاف {number} أو توجه لأقرب طوارئ. ما عندنا قسم طوارئ في {clinic}. "
                      "وللاستشارة الصحية تقدر تتصل على {moh}.",
           "dept": "إذا الحالة طارئة اتصل الآن على الإسعاف {number} أو توجه لقسم الطوارئ في {clinic} أو أقرب طوارئ. "
                   "وللاستشارة الصحية تقدر تتصل على {moh}."},
    "en": {"no_dept": "If this is an emergency, call an ambulance now on {number} or go to the nearest emergency department. "
                      "{clinic} has no emergency department. For health advice you can call {moh}.",
           "dept": "If this is an emergency, call an ambulance now on {number} or go to the emergency department of {clinic} "
                   "or the nearest one. For health advice you can call {moh}."},
}


def emergency(lang: str, kind: str, **kw) -> str:
    return EMERGENCY.get(lang, EMERGENCY["ar"])[kind].format(**kw)


def ch(lang: str, key: str, **kw) -> str:
    return CHANNEL.get(lang, CHANNEL["ar"])[key].format(**kw)


def pick_slot(lang: str, day: str, doctor: str, branch: str = "") -> str:
    """The message sent for the patient when they tap a time (in their language, so the chat does not switch).
    The exact slot goes to the model in a note next to it (Assistant.pick_slot)."""
    if lang == "en":
        return f"I'd like the appointment on {day_en(day)} with {doctor}" + (f" at {branch}" if branch else "")
    return f"أبي موعد {day} مع {doctor}" + (f" في {branch}" if branch else "")


def verified_msg(lang: str, first_name: str) -> str:
    return f"Verified, I'm {first_name}" if lang == "en" else f"تم التحقق، أنا {first_name}"
