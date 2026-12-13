// Hand-off inbox (WP5, docs/UPGRADE-PLAN.md): the requests list (admin.js handoffs), and for one request its
// category, patient, whom to call, the conversation (personal numbers masked; opening it is audited) and a reply box
// that answers through the patient's own channel. Takes the place of the plain requests view; permission "inbox".
// The list refreshes itself every 30 s (admin-handoffs.js); a reply is only "held by staff" once it reached the patient.
"use strict";

const DELIVERY_AR = {
  sent: "وصل الرد للمراجع في نفس المحادثة ✓", web: "الرد ظاهر للمراجع في محادثة الموقع ✓",
  web_closed: "المراجع أغلق صفحة المحادثة، فما راح يشوف الرد: اتصل عليه. المساعد يكمل يرد لو رجع.",
  call: "مكالمة هاتفية: اتصل على المراجع.", no_address: "ما عندنا عنوان للرد في هذي القناة: اتصل على المراجع.",
  window_closed: "مرت 24 ساعة على آخر رسالة من المراجع، واتساب وماسنجر ما يسمحون بالرد: اتصل عليه.",
  failed: "ما قدرنا نرسل الرد. اتصل على المراجع.",
};

async function inbox(v) {
  const list = el("div"), detail = el("div");
  v.append(list, detail);
  const open = (r) => openRequest(r.id, detail, reload), reload = () => handoffs(list, open);
  await reload();
}

async function openRequest(id, box, reloadList) {
  const d = await api(`/api/staff/inbox/${id}`);
  const h = d.handoff;
  const facts = el("div", "grid2");
  facts.append(el("div", null, "النوع: " + h.category_ar), el("div", null, "السبب: " + (h.reason || "")),
               el("div", null, "المراجع: " + (h.patient || "غير موثق")), el("div", null, "المحادثة: " + h.ref));
  if (h.call) facts.appendChild(tag("📞 " + h.call, "warn"));
  if (h.emergency) facts.appendChild(tag("🚨 طارئ: المراجع كتب عن حالة طارئة ووصله رقم الإسعاف. تواصلوا معه الآن", "hr"));
  if (h.patient_wrote_at) facts.appendChild(tag("✉ المراجع كتب بعد آخر رد: " + when(h.patient_wrote_at), "hr"));
  const th = el("div", "thread");
  d.messages.forEach((m) => th.appendChild(el("div", "bubble " + m.role, (m.role === "staff" ? "👤 " : "") + m.text)));
  const kids = [facts, th];
  if (h.reply_here) {
    const text = el("textarea"); text.rows = 3; text.maxLength = 1500; text.placeholder = "اكتب ردك للمراجع… (بعد أول رد يتوقف المساعد في هذي المحادثة حتى تضغط «تم الحل»)";
    const send = el("button", "btn", "أرسل الرد"); send.type = "button";
    const note = el("div", "small", h.with_staff ? "المحادثة الحين مع موظف: المساعد ما يرد." : "");
    send.onclick = async () => {
      if (!text.value.trim()) return;
      send.disabled = true;
      try {
        const r = await api(`/api/staff/inbox/${id}/reply`, { method: "POST", json: { text: text.value.trim() } });
        await openRequest(id, box, reloadList);
        const n = box.querySelector(".notice"); if (n) n.textContent = DELIVERY_AR[r.delivery] || r.delivery;
        if (reloadList) reloadList();
      } catch (e) { note.className = "notice bad"; note.textContent = e.message; send.disabled = false; }
    };
    kids.push(text, send, note, el("div", "notice", ""));
  } else if (h.status === "open") {
    kids.push(el("div", "notice", h.call ? "الرد هنا غير متاح لهذي القناة: اتصل على " + h.call : "ما فيه رقم للتواصل."));
  }
  clear(box).appendChild(panel("الطلب", ...kids));
  box.scrollIntoView({ behavior: "smooth" });
}

{
  const i = VIEWS.findIndex(([id]) => id === "handoffs");   // the inbox replaces the plain list in the menu
  if (i >= 0) VIEWS.splice(i, 1, ["inbox", "صندوق الطلبات", inbox]); else VIEWS.push(["inbox", "صندوق الطلبات", inbox]);
}
