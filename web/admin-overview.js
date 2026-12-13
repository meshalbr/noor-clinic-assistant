// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Overview: today's numbers and the model's usage.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function overview(v) {
  const o = await api("/api/staff/overview");
  $("botSwitch").setAttribute("aria-checked", String(o.bot_enabled));
  $("pill").textContent = o.bot_enabled ? "المساعد يعمل" : "المساعد موقوف";
  const u = o.usage || {};
  const g = el("div", "grid");
  g.append(stat("محادثات آخر 24 ساعة", o.conversations_24h), stat("حجوزات عن طريق المساعد", o.booked_by_assistant_24h),
           stat("طلبات تنتظر موظف", o.open_handoffs), stat("مواعيد اليوم", o.appointments_today));
  v.appendChild(g);
  const tin = u.tokens_in || 0, cached = u.cached_in || 0;
  const g2 = el("div", "grid");
  g2.append(stat("ردود بدون نموذج (0 تكلفة)", (u.fast_answers || 0) + (u.cache_hits || 0), "أزرار سريعة + ذاكرة الأجوبة + طوارئ"),
            stat("استدعاءات النموذج اليوم", u.llm_calls || 0, "الحد اليومي يحمي الفاتورة"),
            stat("توكنز داخلة اليوم", tin.toLocaleString("en"), `${(u.tokens_out || 0).toLocaleString("en")} خارجة · ${tin ? Math.round(100 * cached / tin) : 0}% من الكاش (بنصف السعر)`),
            stat("ردود تم إيقافها للأمان", u.blocked || 0, "أرقام غير مؤكدة، نصائح دوائية…"));
  v.appendChild(g2);
}
