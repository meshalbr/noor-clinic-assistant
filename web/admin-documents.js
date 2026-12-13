// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Company files: upload with an access label, change, delete.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function documents(v) {
  const docs = await api("/api/staff/documents");
  if (me.perms.includes("upload")) {
    const f = el("form"), row = el("div", "row");
    const file = el("input"); file.type = "file"; file.accept = ".txt,.md,.csv,.docx,.pdf"; file.required = true;
    const title = el("input"); title.placeholder = "عنوان الملف (مثال: سياسة الإلغاء)";
    const access = el("select");
    me.upload_labels.forEach((l) => { const o = el("option", null, me.labels_ar[l]); o.value = l; if (l === "staff") o.selected = true; access.appendChild(o); });
    const btn = el("button", "primary", "رفع الملف"); btn.type = "submit";
    const lab = (t, n) => { const l = el("label", null, t); l.appendChild(n); return l; };
    row.append(lab("الملف", file), lab("العنوان", title), lab("من يقدر يقرأه؟", access), btn);
    const note = el("div", "small", "«عام للعملاء» = المساعد يجاوب منه أي عميل. الملفات اللي فيها رواتب أو أرقام هويات أو آيبان ما يسمح النظام بجعلها عامة.");
    const msg = el("div");
    f.append(row, note, msg);
    f.onsubmit = async (e) => {
      e.preventDefault(); clear(msg);
      const fd = new FormData(); fd.append("file", file.files[0]); fd.append("title", title.value); fd.append("access", access.value);
      try {
        const r = await api("/api/staff/documents", { method: "POST", form: fd });
        msg.appendChild(el("div", "notice", `تم الرفع: ${r.chunks} أجزاء.` + (r.flags ? " تنبيه: " + r.flags : "")));
        setTimeout(() => go("documents", "ملفات الشركة", documents), 900);
      } catch (err) { msg.appendChild(el("div", "notice bad", err.message)); }
    };
    v.appendChild(panel("رفع ملف للمساعد", f));
  }
  const LABEL_CLS = { public: "public", hr: "hr", management: "management", staff: "" };
  v.appendChild(panel("الملفات اللي تقدر تشوفها", table([
    ["العنوان", (r) => r.title], ["الملف", (r) => r.filename], ["من يقرأه", (r) => tag(r.access_ar, LABEL_CLS[r.access])],
    ["تنبيهات", (r) => r.flags ? tag(r.flags.replace("instructions", "يحتوي أوامر للمساعد!"), "warn") : ""],
    ["رفعه", (r) => r.uploaded_by + " · " + when(r.uploaded_at)],
    ["", (r) => { if (!me.upload_labels.includes(r.access)) return ""; const b = el("button", "btn danger", "حذف");
      b.onclick = async () => { if (confirm("حذف الملف؟ المساعد ما بيستخدمه بعدها.")) { await api(`/api/staff/documents/${r.id}/delete`, { method: "POST" }); go("documents", "ملفات الشركة", documents); } }; return b; }],
  ], docs)));
}
