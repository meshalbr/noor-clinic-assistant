// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). The day's appointments as a read-only list (bookings change on the desk, admin-desk.js).
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function appointments(v) {   // the day as a read-only list; bookings are changed on the reception desk (admin-desk.js)
  const day = el("input"), box = el("div"); day.type = "date"; day.value = new Date(Date.now() + 3 * 3600e3).toISOString().slice(0, 10);
  const ST = { booked: ["محجوز"], arrived: ["وصل ✓", "public"], done: ["انتهت الزيارة", "public"], no_show: ["لم يحضر", "hr"], cancelled: ["ملغي"], late_cancel: ["ألغي متأخراً", "warn"] };
  async function load() {
    const rows = await api("/api/staff/appointments?day=" + day.value);
    clear(box).appendChild(table([["الوقت", (r) => r.start.slice(11)], ["المراجع", (r) => r.patient], ["الطبيب", (r) => r.doctor],
      ["السبب", (r) => r.reason], ["المصدر", (r) => r.source === "assistant" ? tag("المساعد", "public") : tag("الاستقبال")],
      ["الحالة", (r) => { const [t, c] = ST[r.status] || [r.status]; return c ? tag(t, c) : t; }],
      ["الحضور", (r) => r.confirmed_at ? tag("أكّد الحضور ✓", "public") : r.reminder_sent ? tag("أُرسل تذكير") : ""]], rows));
  }
  const desk = VIEWS.find(([id]) => id === "desk" && me.perms.includes(id)), open = el("button", "btn", "افتح مكتب الاستقبال"); open.type = "button";
  open.hidden = !desk; open.onclick = () => go(...desk); day.onchange = load; v.appendChild(panel(null, day, open, box)); await load();
}
