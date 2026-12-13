"""When a reminder goes out and what the code says to the patient (used by reminders.py). Pure functions: no clock, no phone.

Settings (config/clinic.yaml `reminders:`; a clinic file without them behaves as before: one reminder 36 h before):
    schedule: [36, 3]        hours before the visit. The nearest one above policies.change_min_hours carries the buttons
                             «تأكيد الحضور» / «إلغاء الموعد» and goes out only while cancelling is still allowed; the others
                             are a short note without buttons (WhatsApp template channels.whatsapp.reminder_note_template).
    quiet_hours: [22:00, 08:00]   Riyadh time: no patient message in between. A due reminder waits for the morning and
                             never goes out after the visit started.
    sms_fallback: true       an SMS (sms: provider) when WhatsApp cannot send.
"""

from __future__ import annotations

import re
from datetime import datetime

_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def schedule(cfg) -> list[float]:
    """The reminder times in hours before the visit, largest first (old key `hours_before` still read)."""
    r = cfg.raw.get("reminders") or {}
    steps = r.get("schedule") or [r.get("hours_before", 36)]
    return sorted({float(h) for h in steps if float(h) > 0}, reverse=True)


def button_step(steps: list[float], change_min_hours: float) -> float | None:
    """The one reminder that carries the cancel button: the nearest one still above the cancel limit."""
    return min((s for s in steps if s > change_min_hours), default=None)


def due_step(hours_left: float, steps: list[float], change_min_hours: float) -> float | None:
    """The reminder whose time has come, or None. Each one is due until the next one's time (the button one only while
    the cancel button still works, with half an hour to spare): a missed reminder is never sent after a later one."""
    button = button_step(steps, change_min_hours)
    for i, s in enumerate(steps):
        lower = steps[i + 1] if i + 1 < len(steps) else 0.0
        if s == button:
            lower = max(lower, change_min_hours + 0.5)
        if lower < hours_left <= s:
            return s
    return None


def quiet_hours(cfg) -> tuple[str, str] | None:
    q = (cfg.raw.get("reminders") or {}).get("quiet_hours") or []
    if len(q) == 2 and all(_HM.match(str(x)) for x in q) and q[0] != q[1]:
        return str(q[0]), str(q[1])
    return None


def is_quiet(quiet: tuple[str, str] | None, now: datetime) -> bool:
    """`quiet` = (from, to), Riyadh time; the window may cross midnight (22:00 -> 08:00)."""
    if not quiet:
        return False
    a, b, hm = quiet[0], quiet[1], now.strftime("%H:%M")
    return a <= hm < b if a < b else (hm >= a or hm < b)


# What the code says (WhatsApp replies to the buttons, SMS reminders), in the patient's language.
TEXT = {
    "ar": {"old_button": "هذا الزر قديم أو غير صحيح. اكتب طلبك وأنا أساعدك.",
           "gone": "هذا الموعد ملغي أو منتهي.",
           "not_owner": "هذا الزر يعمل فقط من رقم الجوال المسجل في ملف المراجع.",
           "confirmed": "شكرًا، تم تأكيد حضورك ✓ موعدك {day}. نشوفك على خير.",
           "cancel_card": "راجع طلب الإلغاء واضغط «تأكيد»:",
           "offer_over": "انتهى هذا العرض. بتبقى في قائمة الانتظار ونرسل لك أول موعد يفضى.",
           "offer_taken": "للأسف الموعد انحجز قبل لحظات. بتبقى في قائمة الانتظار.",
           "move_card": "نقدّم موعدك للموعد اللي فضى. راجع واضغط «تأكيد»:",
           "book_card": "راجع الحجز واضغط «تأكيد»:",
           "too_late": "ما يمكن التغيير قبل الموعد بأقل من {hours} ساعة. تواصل مع العيادة على {phone}.",
           "slot_taken": "للأسف الموعد انحجز قبل لحظات.",
           "late_handoff": "الموعد قريب وما أقدر أغيره من هنا. حولت طلبك لموظف من العيادة بيتواصل معك.",
           "staff_booking": "الحجز هذي المرة يكون عن طريق موظف العيادة. حولت طلبك وبيتواصل معك.",
           "overlap": "عندك موعد ثاني في نفس الوقت، فما نقدر نحجز هذا. اكتب طلبك وأساعدك بوقت ثاني.",
           "age": "هذا التخصص ما يناسب عمر المراجع حسب نظام العيادة. تواصل مع العيادة على {phone}.",
           "unavailable": "هذا الموعد ما عاد متاح للحجز من هنا. اكتب طلبك وأدور لك وقت ثاني.",
           "failed": "ما قدرت أجهز الطلب. أحولك لموظف؟",
           "sms_buttons": "تذكير من {clinic}: موعدك {day} مع {doctor} في {branch}. للإلغاء أو التغيير قبل الموعد بـ{hours} "
                          "ساعة أو أكثر تواصل معنا على {phone}.",
           "sms_note": "تذكير من {clinic}: موعدك {day} مع {doctor} في {branch}. نشوفك على خير."},
    "en": {"old_button": "This button is old or not valid. Write your request and I'll help you.",
           "gone": "This appointment is cancelled or over.",
           "not_owner": "This button works only from the mobile number on the patient's file.",
           "confirmed": "Thank you, your attendance is confirmed ✓ Your appointment: {day}. See you then.",
           "cancel_card": "Please review the cancellation and press «Confirm»:",
           "offer_over": "This offer has ended. You stay on the waiting list and we'll send you the next free time.",
           "offer_taken": "Sorry, that time was just taken. You stay on the waiting list.",
           "move_card": "We'll move your appointment to the time that came free. Review and press «Confirm»:",
           "book_card": "Please review the booking and press «Confirm»:",
           "too_late": "Changes are not possible less than {hours} hours before the appointment. Please call the clinic on {phone}.",
           "slot_taken": "Sorry, that time was just taken.",
           "late_handoff": "The appointment is too close for me to change it here. A staff member will contact you.",
           "staff_booking": "This time the booking is made by the clinic's staff. A staff member will contact you.",
           "overlap": "You already have another appointment at that time, so this one cannot be booked. Write to me for another time.",
           "age": "This specialty does not fit the patient's age under the clinic's rules. Please call the clinic on {phone}.",
           "unavailable": "This time can no longer be booked from here. Write to me and I'll find another time.",
           "failed": "I couldn't prepare the request. Shall I transfer you to a staff member?",
           "sms_buttons": "Reminder from {clinic}: your appointment is {day} with {doctor} at {branch}. To cancel or change it, "
                          "{hours} hours or more before, contact us on {phone}.",
           "sms_note": "Reminder from {clinic}: your appointment is {day} with {doctor} at {branch}. See you then."},
}


def text(lang: str, key: str, **kw) -> str:
    return TEXT.get(lang, TEXT["ar"])[key].format(**kw)
