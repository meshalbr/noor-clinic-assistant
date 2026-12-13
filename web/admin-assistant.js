// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). The staff assistant: answers only from the files the role may read.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function staffAssistant(v) {
  const s = await api("/api/staff/assistant", { method: "POST" });
  const logBox = el("div", "chatlog"), input = el("input"), btn = el("button", "primary", "اسأل");
  input.placeholder = "اسأل عن أي شي في ملفات الشركة المسموحة لك…";
  logBox.appendChild(el("div", "bubble assistant", s.greeting));
  const form = el("form", "row"); form.append(input, btn); btn.type = "submit";
  form.onsubmit = async (e) => {
    e.preventDefault(); const t = input.value.trim(); if (!t) return; input.value = "";
    logBox.appendChild(el("div", "bubble user", t)); btn.disabled = true;
    try {
      const r = await api(`/api/staff/assistant/${s.conversation}`, { method: "POST", json: { text: t } });
      const b = el("div", "bubble assistant", r.reply);
      if (r.sources && r.sources.length) b.appendChild(el("div", "meta", "📄 " + r.sources.join("، ")));
      logBox.appendChild(b);
    } catch (err) { logBox.appendChild(el("div", "notice bad", err.message)); }
    btn.disabled = false; logBox.scrollTop = logBox.scrollHeight;
  };
  v.appendChild(panel("يجاوب فقط من الملفات المسموحة لدورك: " + me.role_ar, el("div", "chatbox")));
  v.lastChild.lastChild.append(logBox, form);
}
