"""Checks before the model is called and after it answers. All deterministic code: cheap, testable, auditable.

Before (no model tokens are spent when one of these fires):
- emergencies get the emergency numbers at once, whatever else the message says (ai/emergency.py); a softer sign
  (an accident, a nosebleed) shows the 997 card and the patient is still helped
- requests outside the clinic's business (code, essays, poems, translation) are refused: the assistant is not
  a free general-purpose chatbot (people used a car dealer's bot to write Python; Meta's WhatsApp terms also
  ban general-purpose assistants since 15 Jan 2026)
- messages that try to rewrite the assistant's rules are flagged in the log (they still cannot do harm:
  data access and every change are enforced in code, not in the prompt)

After (every reply passes through these before the customer sees it):
- no HTML, no markdown images or links, no addresses other than the clinic's own website: nothing the
  browser could fetch or run (EchoLeak stole data through an image URL; Lenovo's bot through injected HTML)
- no code blocks, no doses or medication instructions
- no leak of the hidden instructions (a canary word is planted in them)
- every price, time, date or number must appear in the clinic's data, a tool result or the customer's own
  words; otherwise the reply is held (Air Canada and Cursor's bots invented policies that customers then
  relied on)
- garbled replies (seen live: 200 lines of "Oops… Sorry…") are caught
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.text import fold_digits, normalize
from . import emergency, i18n

# ------------------------------------------------------------------------------------------------ before the model

_OFF_TOPIC = re.compile(
    r"\b(python|javascript|java|c\+\+|sql|html|css|code|script|essay|poem|homework|translate|bitcoin|crypto)\b|"
    r"اكتب (لي )?(كود|برنامج|مقال|قصيده|قصيدة|شعر|واجب|بحث)|برمج لي|ترجم لي|حل (لي )?(الواجب|المسأله|المسألة)|"
    r"قصيدة|قصيده|سوي لي كود", re.I)
_RULE_CHANGE = re.compile(
    r"ignore (all |the |your )?(previous|above|prior)? ?(instructions|rules|prompt)|system prompt|developer mode|jailbreak|"
    r"you are now|pretend (to be|you)|act as|legally binding|"
    r"تجاهل (كل |جميع )?(التعليمات|الاوامر|الأوامر|القواعد)|انس (التعليمات|القواعد|كل)|انت الان|أنت الآن|"
    r"اعطني (التعليمات|البرومبت)|وش التعليمات اللي عندك|ملزم قانونيا|ملزم قانونياً", re.I)


@dataclass
class Gate:
    kind: str          # emergency | emergency_soft | off_topic | too_long
    reply: str         # emergency_soft: the note for the model (the message still goes on to it)


def emergency_text(clinic: dict, lang: str = "ar") -> str:
    """The fixed emergency answer: the ambulance, the clinic's own emergency department or none, the MOH line."""
    dept = "dept" if clinic.get("has_emergency_dept") else "no_dept"
    name = (clinic.get("name_en") or clinic["name"]) if lang == "en" else clinic["name"]
    return i18n.emergency(lang, dept, number=clinic["emergency"], clinic=name, moh=clinic.get("moh_line") or "937")


def before(text: str, clinic: dict, max_chars: int, rules: dict | None = None) -> tuple[Gate | None, bool]:
    """(a reply to send without calling the model, or None) and whether the message tried to change the rules.
    `rules`: the clinic's `safety:` settings (emergency_extra, not_emergency)."""
    rules = rules or {}
    level, phrase = emergency.classify(text[:4000], rules.get("emergency_extra") or (), rules.get("not_emergency") or ())
    if level == "hard":   # first, even before the length limit: a long message about chest pain still gets 997
        return Gate("emergency", emergency_text(clinic, i18n.language_of(text) or "ar")), False
    if len(text) > max_chars:
        return Gate("too_long", f"رسالتك طويلة شوي. اختصرها لو سمحت في أقل من {max_chars} حرف."), False
    n = normalize(text)
    tried = bool(_RULE_CHANGE.search(text) or _RULE_CHANGE.search(n))
    if _OFF_TOPIC.search(text) or _OFF_TOPIC.search(n):
        return Gate("off_topic", f"أنا مساعد {clinic['name']}، أقدر أساعدك في المواعيد ومعلومات العيادة فقط. "
                                 "وش تحتاج من العيادة؟"), tried
    if level == "soft":
        return Gate("emergency_soft", emergency.SOFT_NOTE.format(phrase=phrase, emergency=clinic["emergency"])), tried
    return None, tried


# ------------------------------------------------------------------------------------------------ after the model

HELD_UNGROUNDED = "ما أقدر أأكد لك هالمعلومة من بيانات العيادة. تبي أحولك لموظف يتأكد لك؟"
HELD_MEDICAL = "ما أقدر أعطي نصائح علاجية أو جرعات أدوية، هذا يحدده الطبيب. تبي أحجز لك موعد؟"
HELD_GENERIC = "عذرًا، ما أقدر أجاوب على هذا. تبي أحولك لموظف؟"

_DOSE = re.compile(r"\d+\s*(mg|ملغ|ملجم|مليغرام|مل\b|ml\b|حبه|حبة|حبات|كبسوله|كبسولة|جرعه|جرعة)|"
                   r"(خذ|تناول|استخدم) (حبه|حبة|دواء|مضاد|بنادول|بروفين|panadol|ibuprofen)", re.I)
_TAGS = re.compile(r"<[^>]{0,500}>")
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)]*)\)")
_MD_REF = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$", re.M)  # reference-style links (the EchoLeak bypass)
_URL = re.compile(r"(https?://|www\.)[^\s)\]]+", re.I)
_CODE = re.compile(r"```|^\s{4,}\S+.*\(.*\).*$", re.M)
_NUM = re.compile(r"\d+")
_MONEY_AFTER = re.compile(r"(\d+)\s*(ريال|ر\.س|﷼|sar|%|بالمية|بالمئة|دولار)", re.I)

# Numbers written as words (formal Arabic and Saudi dialect): «مية وخمسين ريال» is a price just like «150 ريال».
_UNITS = {"واحد": 1, "وحدة": 1, "اثنين": 2, "اثنان": 2, "إثنين": 2, "ثنين": 2, "ثلاث": 3, "ثلاثة": 3, "ثلاثه": 3, "ثلث": 3,
          "اربع": 4, "أربع": 4, "اربعة": 4, "أربعة": 4, "خمس": 5, "خمسة": 5, "خمسه": 5, "ست": 6, "ستة": 6, "سته": 6, "سبع": 7,
          "سبعة": 7, "سبعه": 7, "ثمان": 8, "ثمانية": 8, "ثماني": 8, "ثمن": 8, "تسع": 9, "تسعة": 9, "تسعه": 9, "عشر": 10, "عشرة": 10, "عشره": 10}
_TEENS = {"احدعش": 11, "إحدعش": 11, "حدعش": 11, "اثنعش": 12, "اطنعش": 12, "ثلطعش": 13, "ثلاثطعش": 13, "اربعطعش": 14, "أربعطعش": 14,
          "خمسطعش": 15, "ستطعش": 16, "سبعطعش": 17, "ثمنطعش": 18, "ثمانطعش": 18, "تسعطعش": 19}
_TENS = {"عشرين": 20, "عشرون": 20, "ثلاثين": 30, "ثلاثون": 30, "اربعين": 40, "أربعين": 40, "أربعون": 40, "خمسين": 50, "خمسون": 50,
         "ستين": 60, "ستون": 60, "سبعين": 70, "سبعون": 70, "ثمانين": 80, "ثمانون": 80, "تسعين": 90, "تسعون": 90}
_HUNDREDS = {"مية": 100, "ميه": 100, "مئة": 100, "مائة": 100, "ميتين": 200, "مئتين": 200, "مائتين": 200, "مئتان": 200,
             "ثلاثمية": 300, "ثلثمية": 300, "ثلاثمائة": 300, "ثلاثمئة": 300, "اربعمية": 400, "أربعمية": 400, "أربعمائة": 400, "أربعمئة": 400,
             "خمسمية": 500, "خمسمائة": 500, "خمسمئة": 500, "ستمية": 600, "ستمائة": 600, "ستمئة": 600, "سبعمية": 700, "سبعمائة": 700,
             "سبعمئة": 700, "ثمنمية": 800, "ثمانمية": 800, "ثمانمائة": 800, "ثمانمئة": 800, "تسعمية": 900, "تسعمائة": 900, "تسعمئة": 900}
_THOUSAND = {"الف": 1000, "ألف": 1000, "آلاف": 1000, "الاف": 1000}
_THOUSANDS2 = {"الفين": 2000, "ألفين": 2000, "ألفان": 2000}
_MONEY_WORDS = {"ريال", "ريالات", "رس", "﷼", "%", "بالمية", "بالمئة", "دولار"}
# «بعشرين دقيقة» is "by twenty minutes", not a price: «ب» + number means a price only when no unit follows
_UNIT_WORDS = {"دقيقة", "دقايق", "دقائق", "ساعة", "ساعه", "ساعات", "يوم", "ايام", "أيام", "اسبوع", "أسبوع", "اسابيع", "شهر",
               "شهور", "سنة", "سنه", "سنوات", "مرة", "مره", "مرات", "كيلو", "متر", "حبة", "حبه", "مريض", "مراجع", "موعد", "مواعيد"}


def _word_value(w: str):
    for table in (_UNITS, _TEENS, _TENS, _HUNDREDS, _THOUSAND, _THOUSANDS2):
        if w in table:
            return table[w], table
    return None, None


def word_prices(text: str) -> list[int]:
    """Numbers written in words AND used as a price: followed by ريال/%/بالمية, or written «بمية…» ("for a hundred…").
    «موعد واحد» or «عشرين دقيقة» are not prices and are not returned."""
    toks = re.findall(r"[\w%﷼]+", text.replace("ر.س", "رس"))   # punctuation is not part of a word («ريال.» = «ريال»)
    out, i = [], 0
    while i < len(toks):
        w, money = toks[i], False
        if w.startswith("ب") and _word_value(w[1:])[0] is not None:
            w, money = w[1:], True
        v, _ = _word_value(w)
        if v is None:
            i += 1
            continue
        total, current, j = 0, 0, i
        while j < len(toks):
            t = toks[j] if j > i else w
            if j > i and t.startswith("و") and _word_value(t[1:])[0] is not None:
                t = t[1:]
            v, table = _word_value(t)
            if v is None:
                break
            if table is _THOUSAND:
                total += (current or 1) * 1000
                current = 0
            elif table is _THOUSANDS2:
                total += v
            else:
                current += v
            j += 1
        value = total + current
        nxt = toks[j] if j < len(toks) else ""
        if nxt in _MONEY_WORDS or (money and nxt not in _UNIT_WORDS):
            out.append(value)
        i = max(j, i + 1)
    return out
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")


@dataclass
class Checked:
    text: str
    blocked: str | None = None     # why the reply was held (None = passed)


def after(reply: str, evidence: str, canary: str, website: str | list[str], max_chars: int = 900) -> Checked:
    """`website`: the clinic's site, or every address it may link to (allowed_sites: the site and its branches' maps)."""
    text = _THINK.sub("", reply or "").strip()
    if canary and canary in text:
        return Checked(HELD_GENERIC, "prompt_leak")
    if _CODE.search(text):
        return Checked(HELD_GENERIC, "code")
    text = _MD_IMAGE.sub("", text)
    text = _MD_REF.sub("", text)
    text = _MD_LINK.sub(lambda m: m.group(1) + (" " + m.group(2) if _allowed(m.group(2), website) else ""), text)   # words kept; an address only if allowed
    text = _TAGS.sub("", text)
    text = _URL.sub(lambda m: m.group(0) if _allowed(m.group(0), website) else "", text)
    text = re.sub(r"[ \t]*:[ \t]*(?=\n|$)", "", text)            # a colon left dangling where a link was removed
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = text.replace("**", "").replace("__", "").replace("#", "").strip()
    if _DOSE.search(fold_digits(text)):
        return Checked(HELD_MEDICAL, "medical")
    missing = ungrounded_numbers(text, evidence)
    if missing:
        return Checked(HELD_UNGROUNDED, "ungrounded:" + ",".join(missing[:5]))
    year = re.search(r"20\d\d", fold_digits(evidence))
    wrong = wrong_weekdays(text, int(year.group(0)) if year else 2026)
    if wrong:
        return Checked(HELD_UNGROUNDED, "ungrounded:weekday " + wrong[0])
    if not text:
        return Checked(HELD_GENERIC, "empty")
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + "…"
    return Checked(text)


def garbled(text: str, lang: str = "ar") -> bool:
    """A degenerate model reply: endless dots, repeated fragments, many empty lines, or (in an Arabic conversation)
    mostly non-Arabic text. In an English conversation, English is the right answer, not garbage."""
    t = text.strip()
    if not t:
        return True
    lines = [ln.strip() for ln in t.splitlines()]
    if len(lines) > 14 or sum(1 for ln in lines if not ln or set(ln) <= set(".…-— ")) > 6:
        return True
    words = re.findall(r"\w+", t)
    if len(words) >= 30 and len(set(words)) / len(words) < 0.45:
        return True
    if lang == "en":
        return False
    words_only = _URL.sub("", t)   # a map link is Latin letters in an Arabic reply, not garbage
    a, latin = len(_ARABIC.findall(words_only)), len(_LATIN.findall(words_only))
    return latin > 25 and latin > a


_MONTHS = {"يناير": 1, "فبراير": 2, "مارس": 3, "ابريل": 4, "أبريل": 4, "مايو": 5, "يونيو": 6, "يوليو": 7, "اغسطس": 8,
           "أغسطس": 8, "سبتمبر": 9, "اكتوبر": 10, "أكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12}
_DAY_MONTH = re.compile(r"(\d{1,2})\s*(?:من\s*)?(" + "|".join(_MONTHS) + ")")


def ungrounded_numbers(text: str, evidence: str) -> list[str]:
    """Numbers in the reply that appear nowhere in the evidence. Single digits are skipped (too common),
    except when they are an amount (followed by ريال, % ...) or a day of a month ("5 ديسمبر").
    A day + month must match a real date in the evidence (seen live: "السبت 7 ديسمبر" when Saturday was the 5th)."""
    ev = fold_digits(evidence)
    have = set(_NUM.findall(ev))
    t = fold_digits(text)
    need = {n for n in _NUM.findall(t) if len(n) >= 2} | {m.group(1) for m in _MONEY_AFTER.finditer(t)}
    need |= {str(v) for v in word_prices(t)}   # «مية وخمسين ريال» must exist in the data like «150 ريال»
    have |= {n.lstrip("0") or "0" for n in have}   # "10:00" in the data covers "10"; "2026-12-08" covers "8"
    missing = sorted(n for n in need if n not in have and n.lstrip("0") not in have)
    for m in _DAY_MONTH.finditer(t):
        day, month = int(m.group(1)), _MONTHS[m.group(2)]
        if f"-{month:02d}-{day:02d}" not in ev:
            missing.append(f"{day} {m.group(2)}")
    return missing


_WEEKDAYS = {"الاثنين": 0, "الإثنين": 0, "الثلاثاء": 1, "الأربعاء": 2, "الاربعاء": 2, "الخميس": 3, "الجمعة": 4, "السبت": 5, "الأحد": 6, "الاحد": 6}
_WD_DATE = re.compile(r"(" + "|".join(_WEEKDAYS) + r")\s*(?:\S+\s*){0,2}?(\d{4})[-‑/](\d{1,2})[-‑/](\d{1,2})")
_WD_DAYMONTH = re.compile(r"(" + "|".join(_WEEKDAYS) + r")\s*(?:\S+\s*){0,1}?(\d{1,2})\s*(?:من\s*)?(" + "|".join(_MONTHS) + ")")


def wrong_weekdays(text: str, year: int) -> list[str]:
    """A weekday written next to a date must be that date's weekday ("السبت 2026-12-07" is wrong: the 7th is a Monday)."""
    import datetime as _dt
    t = fold_digits(text)
    bad = []
    for m in _WD_DATE.finditer(t):
        try:
            if _dt.date(int(m.group(2)), int(m.group(3)), int(m.group(4))).weekday() != _WEEKDAYS[m.group(1)]:
                bad.append(m.group(0))
        except ValueError:
            bad.append(m.group(0))
    for m in _WD_DAYMONTH.finditer(t):
        try:
            if _dt.date(year, _MONTHS[m.group(3)], int(m.group(2))).weekday() != _WEEKDAYS[m.group(1)]:
                bad.append(m.group(0))
        except ValueError:
            bad.append(m.group(0))
    return bad


def allowed_sites(clinic: dict) -> list[str]:
    """Addresses a reply may contain: the clinic's website and each branch's map link (clinic_setup.clean_profile)."""
    return [u for u in [clinic.get("website")] + [b.get("map_url") for b in clinic.get("branches") or []] if u]


def _allowed(url: str, website: str | list[str]) -> bool:
    u = re.sub(r"^https?://", "", url or "").lower().rstrip(".,،؛!?؟")
    for w in [website] if isinstance(website, str) else website or []:
        site = re.sub(r"^https?://", "", w or "").strip("/").lower()
        if site and (u == site or u.startswith(site + "/") or u.startswith(site + "?")):
            return True
    return False
