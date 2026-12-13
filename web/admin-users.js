// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Staff accounts: add, disable, reset two-step login.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function users(v) {
  const rows = await api("/api/staff/users");
  const f = el("form", "row"), u = el("input"), p = el("input"), role = el("select"), b = el("button", "primary", "إضافة");
  u.placeholder = "اسم المستخدم (إنجليزي)"; p.type = "password"; p.placeholder = "كلمة مرور 12 حرف أو أكثر"; b.type = "submit";
  [["reception", "استقبال"], ["hr", "موارد بشرية"], ["manager", "مدير"], ["owner", "المالك"]].forEach(([k, t]) => { const o = el("option", null, t); o.value = k; role.appendChild(o); });
  const msg = el("div");
  f.append(u, p, role, b);
  f.onsubmit = async (e) => { e.preventDefault(); clear(msg);
    try { await api("/api/staff/users", { method: "POST", json: { username: u.value, password: p.value, role: role.value } }); go("users", "المستخدمين", users); }
    catch (err) { msg.appendChild(el("div", "notice bad", err.message)); } };
  v.appendChild(panel("إضافة موظف", f, msg));
  v.appendChild(panel("الحسابات", table([["المستخدم", (r) => r.username], ["الدور", (r) => r.role_ar],
    ["الحالة", (r) => r.active ? tag("فعال", "public") : tag("موقوف", "hr")],
    ["التحقق بخطوتين", (r) => { if (!r.two_step) return tag("غير مفعّل"); const t = el("span"); t.append(tag("مفعّل ✓", "public"));
      if (r.username !== me.username) { const x = el("button", "btn", "إعادة ضبط"); x.type = "button";
        x.onclick = async () => { await api(`/api/staff/users/${r.username}/reset-2fa`, { method: "POST" }); go("users", "المستخدمين", users); }; t.append(" ", x); }
      return t; }],
    ["", (r) => { if (!r.active || r.username === me.username) return ""; const x = el("button", "btn danger", "إيقاف");
      x.onclick = async () => { if (confirm("إيقاف الحساب؟")) { await api(`/api/staff/users/${r.username}/disable`, { method: "POST" }); go("users", "المستخدمين", users); } }; return x; }],
  ], rows)));
}
