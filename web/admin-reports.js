// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Owner reports: the money report, activity and replies by hour.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

// ---------------------------------------------------------------------------------------------- reports
async function reports(v) {
  const pick = el("select"); [[7, "آخر 7 أيام"], [30, "آخر 30 يوم"], [90, "آخر 90 يوم"]].forEach(([d, t]) => { const o = el("option", null, t); o.value = d; pick.appendChild(o); });
  pick.value = 30;
  const box = el("div");
  async function load() {
    const r = await api("/api/staff/reports?days=" + pick.value);
    const n = (x) => (x ?? 0).toLocaleString("en");
    const g1 = el("div", "grid"), g2 = el("div", "grid"), g3 = el("div", "grid");
    // the money report: the number the owner cares about first, then where it came from
    const hero = el("div", "money");
    hero.append(el("small", null, `قيمة تقديرية جابتها نور لعيادتك في ${r.days} يوم`), el("b", null, n(r.estimated_value) + " ريال"),
                el("p", "small", r.return_per_riyal ? `كل ريال من الاشتراك رجع لك تقريباً ${r.return_per_riyal} ريال` :
                  `الحجوزات + المواعيد اللي رجعت تنملي × متوسط سعر الزيارة (${n(r.avg_visit_price)} ريال)`));
    g3.append(stat("حجوزات خارج الدوام", n(r.booked_after_hours), `≈ ${n(r.value_after_hours)} ريال كانت بتروح على العيادة`),
              stat("مواعيد ملغاة رجعت تنملي", n(r.slots_refilled), `≈ ${n(r.value_refilled)} ريال`),
              stat("مكالمات ردت عليها نور", n(r.calls_answered), n(r.calls_booked) + " منها انتهت بحجز"),
              stat("ساعات عمل وفرتها على الاستقبال", n(r.staff_hours_saved), `${n(r.missed_calls_texted)} مكالمة فائتة رجعت للمريض برسالة`));
    g1.append(stat("محادثات مع المرضى", n(r.conversations)),
              stat("منها خارج الدوام", n(r.after_hours), "مرضى كانوا بينتظرون للصباح"),
              stat("حجوزات سوّتها نور", n(r.booked_by_assistant)),
              stat("قيمة تقديرية للحجوزات", n(r.estimated_value) + " ريال", `الحجوزات × متوسط سعر الزيارة (${n(r.avg_visit_price)} ريال)`));
    g2.append(stat("تذكيرات أُرسلت", n(r.reminders_sent), n(r.attendance_confirmed) + " أكّدوا الحضور"),
              stat("مواعيد ملغاة انملت من قائمة الانتظار", n(r.slots_refilled)),
              stat("حُوّلت لموظف", n(r.handoffs)),
              stat("وقت الرد (الوسيط)", r.reply_seconds == null ? "—" : r.reply_seconds + " ث"));
    const max = Math.max(1, ...r.by_hour), bars = el("div", "bars");
    r.by_hour.forEach((c, h) => { const b = el("div", "bar"); b.style.height = (c / max * 100) + "%"; b.title = `${h}:00 — ${c}`; const w = el("div", "barw"); w.append(b, el("small", null, h)); bars.appendChild(w); });
    clear(box).append(hero, g3, g1, g2, panel("المحادثات حسب الساعة", bars, el("p", "small", r.hours_note)));
  }
  pick.onchange = load;
  v.appendChild(panel(null, pick, box)); await load();
}
