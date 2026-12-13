// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Conversations: the latest list and one thread, personal numbers masked by the server.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function conversations(v) {
  const rows = await api("/api/staff/conversations");
  const detail = el("div");
  // append (not appendChild): two panels, the list and the details (appendChild silently dropped the details panel)
  v.append(panel("آخر المحادثات (الأرقام الشخصية مخفية)", table([
    ["آخر نشاط", (r) => when(r.seen_at)], ["أول رسالة", (r) => (r.first || "").slice(0, 60)], ["رسائل", (r) => r.user_messages],
    ["تحقق", (r) => r.verified ? tag("موثق", "public") : ""], ["توكنز", (r) => r.tokens_in + r.tokens_out],
  ], rows, async (r) => {
    const msgs = await api("/api/staff/conversations/" + r.ref);
    const th = clear(detail).appendChild(el("div", "thread"));
    msgs.forEach((m) => {
      const b = el("div", "bubble " + m.role, m.text); th.appendChild(b);
      const meta = JSON.parse(m.meta || "{}");
      if (m.role === "assistant") b.appendChild(el("div", "meta", [meta.path, meta.blocked ? "⛔ " + meta.blocked : "", meta.ms ? meta.ms + "ms" : "",
        (meta.tools || []).join("، ")].filter(Boolean).join(" · ")));
    });
    detail.scrollIntoView({ behavior: "smooth" });
  })), panel("تفاصيل المحادثة", detail));
}
