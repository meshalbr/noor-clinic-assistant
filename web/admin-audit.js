// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). The audit log: every login, change and security event.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function audit(v) {
  const rows = await api("/api/staff/audit");
  v.appendChild(panel("كل دخول وتغيير وحدث أمني", table([["الوقت", (r) => when(r.at)], ["من", (r) => r.actor], ["الحدث", (r) => r.event],
    ["المحادثة", (r) => r.ref], ["تفاصيل", (r) => r.detail === "{}" ? "" : el("code", "ltr", r.detail)]], rows)));   // JSON reads left to right
}
