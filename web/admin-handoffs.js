// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Staff requests (hand-offs): the plain list; admin-inbox.js builds the inbox on it.
// A request the patient wrote into while staff hold it comes first with a «رسالة جديدة» badge (an emergency also «طارئ»);
// the list asks the server again every 30 s while it is on screen.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

const HANDOFFS_REFRESH_MS = 30000;

function handoffState(r) {
  if (r.status !== "open") return tag("تم · " + (r.resolved_by || ""), "public");
  const box = el("span");
  if (r.emergency) box.appendChild(tag("🚨 طارئ", "hr"));
  if (r.patient_wrote_at) box.appendChild(tag("✉ رسالة جديدة " + when(r.patient_wrote_at), "hr"));
  box.appendChild(r.with_staff ? tag("مع موظف", "warn") : tag("مفتوح", "warn"));
  return box;
}

async function handoffs(v, onOpen) {   // the inbox (admin-inbox.js) passes onOpen: a request's thread and reply box
  clearTimeout(v._handoffsTimer);
  const rows = await api("/api/staff/handoffs");
  const p = panel("طلبات تحتاج موظف", table([
    ["الوقت", (r) => when(r.created_at)], ["النوع", (r) => tag(r.category_ar)], ["السبب", (r) => r.reason],
    ["المراجع", (r) => r.patient || ""], ["عن طريق", (r) => r.channel_ar],
    ["اتصل على", (r) => r.call ? tag("📞 " + r.call, "warn") : ""],
    ["الحالة", handoffState],
    ["", (r) => { if (r.status !== "open") return ""; const b = el("button", "btn", "تم الحل"); b.onclick = async (e) => { e.stopPropagation(); await api(`/api/staff/handoffs/${r.id}/resolve`, { method: "POST" }); handoffs(v, onOpen); }; return b; }],
  ], rows, onOpen));
  clear(v).appendChild(p);
  const waiting = rows.filter((r) => r.patient_wrote_at).length;
  $("pill").textContent = waiting ? "✉ " + waiting : "";
  v._handoffsTimer = setTimeout(() => { if (p.isConnected) handoffs(v, onOpen).catch(() => {}); }, HANDOFFS_REFRESH_MS);
}
