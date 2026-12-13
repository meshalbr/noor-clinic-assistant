"""What a call says and how screen text becomes speech (used by channels/phone.py and phone_slots.py): the fixed
lines in Arabic and English (SAY, read by ear), and the pure functions that turn a reply into something a voice reads
well (no emoji, no links, dates and times in words, digits one by one).
"""

from __future__ import annotations

import re

MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

# The Arabic lines were checked by ear (Whisper on the voice's own audio, video/scripts/check-lines.mjs): the voice said
# «لجوانك المسجن» for «لجوالك المسجل», «وافد» for «واحد» at the end of a sentence, «الطريقة» for «الطارئة», and
# «ادخل» for «قل». These wordings were heard as written.
SAY = {
    "ar": {"greeting": "معك {assistant}، المساعد الذكي لـ{clinic}. للطوارئ اتصل {emergency}.",
           "hello": "كيف أقدر أساعدك؟ تكلم بعد الصافرة.",
           "silence": "ما سمعتك. تقدر تتكلم الحين.",
           "bye_silence": "ما وصلني صوت. نرسل لك رسالة واتساب تكمل منها حجزك. مع السلامة.",
           "bye": "شكراً لاتصالك. مع السلامة.",
           "not_understood": "ما فهمت الرقم. ",
           "slot": "الخيار {n}: {day}، مع {doctor}.",
           "slots_keys": "اضغط رقم الخيار، أو قل اليوم والوقت اللي يناسبك.",
           "doctors": "عندنا {doctors}.",
           "and": " و",
           "or": "، أو ",
           "slot_time": "{day}: {choices}.",
           "slot_choice": "مع {doctor} اضغطْ {press}",
           "doctor_at": "{doctor} في {branch}",
           "doctor_menu": "عندنا {n} دكاترة.",
           "doctor_key": "لـ{doctor} اضغطْ {press}",
           "nearest_key": "ولأقرب موعد مع أي دكتور اضغطْ {press}.",
           "slots_keys_doctors": "أو قل اليوم والوقت اللي يناسبك.",
           "confirm_keys": "للتأكيد اضغطْ واحِد، وللإلغاء اضغطْ اثنين.",
           "code_sent": "أرسلنا رمز التحقق إلى رقمك المسجّل، آخره {end}.",
           "code_maybe": "إذا رقمك مسجل عندنا، وصلك رمز التحقق.",
           "code_keys": "اكتب الرمز على لوحة الأرقام.",
           "demo_code": "هذي نسخة تجريبية، والرمز هو {code}.",
           "transfer": "أحولك الحين لموظف الاستقبال، لحظة من فضلك.",
           "callback": "سجلت طلبك، وموظف من العيادة بيتصل عليك على نفس الرقم في أقرب وقت.",
           "callback_hidden": "سجلت طلبك. رقمك مخفي، فاتصل علينا أو راسلنا على الواتساب لو سمحت.",
           "too_long": "خلني أحولك لموظف يكمل معك.",
           "error": "صار خطأ عندنا. اتصل مرة ثانية لو سمحت.",
           "ready": "جهزت لك الطلب.",
           "slots_intro": "هذي أقرب المواعيد المتاحة.",
           "am": "صباحاً",
           "pm": "مساءً",
           "noon": "ظهراً",
           "half": "ونص",
           "quarter": "وربع",
           },
    "en": {"greeting": "This is {assistant}, the AI assistant of {clinic}. For emergencies call {emergency}.",
           "hello": "How can I help you? Please speak after the tone.",
           "silence": "I didn't hear you. You can speak now.",
           "bye_silence": "I couldn't hear anything. We'll send you a WhatsApp message so you can book there. Goodbye.",
           "bye": "Thank you for calling. Goodbye.",
           "not_understood": "I didn't get that number. ",
           "slot": "Option {n}: {day}, with {doctor}.",
           "slots_keys": "Press the option number, or say the day and time that suits you.",
           "doctors": "We have {doctors}.",
           "and": " and ",
           "or": ", or ",
           "slot_time": "{day}: {choices}.",
           "slot_choice": "with {doctor} press {press}",
           "doctor_at": "{doctor} at {branch}",
           "doctor_menu": "We have {n} doctors.",
           "doctor_key": "for {doctor} press {press}",
           "nearest_key": "For the nearest time with any doctor press {press}.",
           "slots_keys_doctors": "Or say the day and time that suits you.",
           "confirm_keys": "To confirm press 1, to cancel press 2.",
           "code_sent": "We sent a six-digit code to your registered phone ending in {end}.",
           "code_maybe": "If your number is registered with us, you received a six-digit code.",
           "code_keys": "Please type the code on your keypad.",
           "demo_code": "This is a demo, and the code is {code}.",
           "transfer": "I'm transferring you to reception now, one moment please.",
           "callback": "I've noted your request. Someone from the clinic will call you back on this number soon.",
           "callback_hidden": "I've noted your request. Your number is hidden, so please call or WhatsApp us.",
           "too_long": "Let me transfer you to a staff member.",
           "error": "Something went wrong on our side. Please call again.",
           "ready": "Here is your request.",
           "slots_intro": "Here are the nearest available times.",
           "am": "AM",
           "pm": "PM",
           "noon": "PM",
           "half": ":30",
           "quarter": ":15",
           },
}


def say(lang: str, key: str, **kw) -> str:
    return SAY.get(lang, SAY["ar"])[key].format(**kw)


def join_names(lang: str, names: list[str]) -> str:
    """«دكتور أحمد ودكتور خالد» / «دكتور أ، دكتور ب ودكتور ج»"""
    if len(names) < 2:
        return "".join(names)
    return ("، " if lang != "en" else ", ").join(names[:-1]) + say(lang, "and") + names[-1]


# ------------------------------------------------------------------------------------------- speech text (pure)
EMOJI_RE = re.compile("[\U0001F000-\U0001FFFF☀-➿️‍⬀-⯿]")
DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
BUTTON_RE = re.compile(r"[^.؟?!\n]*(«\s*تأكيد\s*»|في\s*المربع|البطاقة|press\s+«?confirm|the card|the box)[^.؟?!\n]*[.؟?!]?", re.I)


def speak_time(h: int, m: int, lang: str) -> str:
    h12 = h % 12 or 12
    part = say(lang, "am") if h < 12 else (say(lang, "noon") if h == 12 else say(lang, "pm"))
    if lang == "en":
        return f"{h12}{':%02d' % m if m else ''} {part}"
    mins = "" if m == 0 else " " + say(lang, "half") if m == 30 else " " + say(lang, "quarter") if m == 15 else f" و{m} دقيقة"
    return f"{h12}{mins} {part}"


def speakable(text: str, lang: str = "ar") -> str:
    """Screen text -> something a voice can read: no emoji, no markdown, no links, no talk of buttons or boxes
    (the call reads its own key instructions), dates as «3 ديسمبر», times as «5 مساءً». Heard in a test call:
    the voice read «د.» as the letter «دال» and stumbled on the stretch mark in «لـعيادات»."""
    t = EMOJI_RE.sub("", text or "").replace("ـ", "")
    t = re.sub(r"(?<![\w])د\.\s*", "دكتور " if lang != "en" else "Dr. ", t)
    t = re.sub(r"https?://\S+", "", t)
    t = BUTTON_RE.sub("", t)
    t = re.sub(r"[*_#`>|«»•]", "", t)
    months = MONTHS_EN if lang == "en" else MONTHS_AR
    t = DATE_RE.sub(lambda mt: f"{int(mt[3])} {months[int(mt[2]) - 1]}", t)
    t = TIME_RE.sub(lambda mt: speak_time(int(mt[1]), int(mt[2]), lang) if int(mt[1]) < 24 and int(mt[2]) < 60 else mt[0], t)
    t = re.sub(r"\s*\n+\s*-?\s*", "، " if lang != "en" else ", ", t)
    return re.sub(r"\s{2,}", " ", t).strip(" ،,")


def spaced(digits: str) -> str:
    """«484820» -> «4 8 4 8 2 0»: read digit by digit. Wrapped in invisible left-to-right isolate marks: inside Arabic
    text, digits split by spaces are otherwise SHOWN backwards on screen («997» appeared as «7 9 9»); voices skip them."""
    return "⁦" + " ".join(digits) + "⁩"


def for_voice(text: str) -> str:
    """What a voice gets: the screen-only direction marks removed (with them the voice skipped the first digit:
    «6 7» was heard as «7»)."""
    return (text or "").replace("⁦", "").replace("⁩", "")


def spoken_number(number: str) -> str:
    """A phone number to dial is read digit by digit: «997» -> «9 9 7» (a voice reads «997» as «تسعمئة وسبعة وتسعين»)."""
    n = str(number or "").strip()
    return spaced(n) if n.isdigit() else n
