"""The checks on the model's reply before the customer reads it (Assistant._loop): what safety.after holds (invented
numbers, links, prompt leaks), a garbled or empty reply, a claim of something the system did not do, and «no
appointments» that no search backed. One retry with a note; then a fixed text written by code (fixed_text).
"""

from __future__ import annotations

import re

from .. import hours
from ..core.text import fold_digits, normalize
from . import prompts, safety

TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
# "no appointments available": only allowed when a search in this turn really came back empty (seen live: a model
# said "ما فيه مواعيد السبت الصبح" while Saturday morning had free slots)
NO_SLOTS_RE = re.compile(r"(ما\s*فيه|ما\s*في|مافي|مافيه|ماكو|ما\s*عندنا|ماعندنا|لا\s*يوجد|لا\s*توجد|ما\s*توجد|ما\s*لقيت|ما\s*حصلت|"
                         r"ما\s*يوجد|ليس\s*هناك|لا\s*تتوفر|ما\s*تتوفر|ما\s*متوفر)\s*(أي\s*|اي\s*)?"
                         r"(مواعيد|موعد|أوقات|اوقات|وقت)|(كلها|جميعها)\s*محجوز|غير\s*متاح|مو\s*متاح")
# The model may never claim an action the system did not do.
CLAIM_CODE_RE = re.compile(r"(أرسلت|ارسلت|أرسلنا|ارسلنا|تم\s*إرسال|تم\s*ارسال|بعثت|بعثنا)\s*(لك\s*)?(رمز|كود|الرمز|الكود)")
CLAIM_DONE_RE = re.compile(r"(تم|خلاص|انتهى)\s*(ال)?(حجز|إلغاء|الغاء|تغيير|نقل|تعديل)\s*(موعدك|الموعد|لك)?\b")


def fixed_text(ui: dict) -> str:
    """A reply written by code, used when the model's text failed a check but the screen shows the right card."""
    if ui.get("action"):
        return "جهزت لك الطلب 👇 راجعه واضغط «تأكيد» إذا كل شي صحيح."
    if ui.get("verify"):
        return "أرسلت لك رمز تحقق، اكتبه في المربع اللي تحت."
    if ui.get("slots"):
        return "هذي أقرب المواعيد المتاحة 👇 اختر اللي يناسبك."
    if ui.get("handoff"):
        return "حولتك لموظف وبيتواصل معك قريب."
    return safety.HELD_GENERIC


def review(text: str, evidence: list[str], canary: str, clinic: dict, config, conv: dict, ui: dict, slot_counts: list[int],
           confirmed_before: bool, retried: bool) -> tuple[str | None, str | None, str | None]:
    """(note, reply, blocked). A note: retry once with it (only when not `retried`). Otherwise the reply to send and why
    it was held, if it was."""
    checked = safety.after(text, "\n".join(evidence), canary, safety.allowed_sites(clinic))
    if not checked.blocked and safety.garbled(checked.text, conv.get("lang") or "ar"):
        if not retried:
            return prompts.NOTE_GARBLED, None, None
        return None, fixed_text(ui), "garbled"
    if checked.blocked and checked.blocked.startswith("ungrounded") and not retried:
        return prompts.NOTE_UNGROUNDED.format(numbers=checked.blocked[11:]), None, None
    if checked.blocked == "empty" and not retried:
        return prompts.NOTE_GARBLED, None, None
    false_claim = ((CLAIM_DONE_RE.search(checked.text) and not confirmed_before)
                   or (CLAIM_CODE_RE.search(checked.text) and not ui.get("verify") and not conv.get("otp_sends")))
    if not checked.blocked and false_claim:
        if not retried:
            return prompts.NOTE_FALSE_CLAIM, None, None
        return None, fixed_text(ui), "false_claim"
    if (not checked.blocked and NO_SLOTS_RE.search(normalize(checked.text) + " " + checked.text) and 0 not in slot_counts
            and not hours.mentions_closed_day(config, checked.text)):   # "closed on Friday": from the hours
        if not retried:
            return prompts.NOTE_NO_SLOTS, None, None
        return None, fixed_text(ui) if ui.get("slots") else prompts.HELD_NO_SLOTS, "unbacked_no_slots"
    reply, blocked = checked.text, checked.blocked
    if blocked and ui and blocked != "prompt_leak":
        reply = fixed_text(ui)   # the card on screen is right (written by code): say so plainly
    elif ui.get("slots") and len(TIME_RE.findall(fold_digits(reply))) >= 3:
        reply = fixed_text({"slots": True})   # the times are on the cards; a typed list only repeats them
    return None, reply, blocked
