// Operator dashboard core: helpers, login (password, then the authenticator code), the menu (VIEWS) and boot.
// Views: operator-clients.js (overview, usage), operator-forms.js (edit, new client, go live), operator-alerts.js.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

const $ = (id) => document.getElementById(id);
let me = null, ticket = null, data = null;   // data: the last /api/operator/overview

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
function when(t) { return t ? new Date(t * 1000).toLocaleString("ar-SA-u-nu-latn", { dateStyle: "short", timeStyle: "short" }) : "—"; }
function sar(n) { return Number(n || 0).toLocaleString("en-US", { maximumFractionDigits: 2 }) + " ر.س"; }

async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.json) { o.body = JSON.stringify(opts.json); o.headers["Content-Type"] = "application/json"; }
  if (o.method !== "GET" && me) o.headers["X-CSRF-Token"] = me.csrf;
  const r = await fetch(path, o);
  const body = await r.json().catch(() => ({}));
  if (r.status === 401 && !path.startsWith("/api/operator/login")) { showLogin(); throw new Error("سجل دخول"); }
  if (!r.ok) {
    const d = body.detail, err = new Error(typeof d === "string" ? d : (d && d.message) || "خطأ " + r.status);
    err.detail = d; throw err;
  }
  return body;
}

function table(cols, rows) {
  const t = el("table"), head = el("tr");
  cols.forEach((c) => head.appendChild(el("th", null, c[0])));
  t.appendChild(head);
  if (!rows.length) { const tr = el("tr"), td = el("td", "small", "لا يوجد شيء بعد."); td.colSpan = cols.length; tr.appendChild(td); t.appendChild(tr); }
  rows.forEach((r) => {
    const tr = el("tr");
    cols.forEach((c) => { const v = c[1](r), td = el("td"); if (v instanceof Node) td.appendChild(v); else td.textContent = v ?? ""; tr.appendChild(td); });
    t.appendChild(tr);
  });
  const w = el("div", "scroll"); w.appendChild(t); return w;
}
function panel(title, ...kids) { const p = el("div", "panel"); if (title) p.appendChild(el("h3", null, title)); kids.forEach((k) => p.appendChild(k)); return p; }
function stat(label, value, note) { const s = el("div", "stat"); s.append(el("small", null, label), el("b", null, value)); if (note) s.appendChild(el("em", null, note)); return s; }
function tag(label, cls) { return el("span", "tag " + (cls || ""), label); }
function button(label, onClick, cls) { const b = el("button", "btn " + (cls || ""), label); b.type = "button"; b.onclick = onClick; return b; }
function input(value, type) { const i = el("input"); i.value = value ?? ""; if (type) i.type = type; return i; }
function labeled(label, node) { const w = el("label", "field"); w.append(el("span", null, label), node); return w; }
function select(options, value) {
  const s = el("select");
  options.forEach(([v, label]) => { const o = el("option", null, label); o.value = v; s.appendChild(o); });
  s.value = value ?? ""; return s;
}
function link(label, href) { const a = el("a", "btn", label); a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; return a; }

// a modal box built from nodes; returns the dialog (closed by its own buttons)
function dialog(title, ...kids) {
  const d = clear($("dlg"));
  d.append(el("h3", null, title), ...kids);
  if (!d.open) d.showModal();
  return d;
}
function closeDialog() { $("dlg").close(); }

const VIEWS = [
  ["overview", "نظرة عامة", (v) => overviewView(v)],
  ["usage", "الاستخدام (30 يوم)", (v) => usageView(v)],
  ["alerts", "التنبيهات", (v) => alertsView(v)],
  ["new", "عميل جديد", (v) => newClientView(v)],
  ["audit", "سجل الأحداث", (v) => auditView(v)],
];
let current = VIEWS[0];

async function boot() {
  try { me = await api("/api/operator/me"); } catch { return showLogin(); }
  $("loginView").hidden = true; $("appView").hidden = false;
  $("whoami").textContent = me.username;
  const nav = clear($("nav"));
  VIEWS.forEach((v) => { const b = el("button", null); b.type = "button"; b.dataset.id = v[0]; b.appendChild(el("span", null, v[1])); b.onclick = () => go(v); nav.appendChild(b); });
  go(current);
}

async function go(v) {
  current = v;
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("on", b.dataset.id === v[0]));
  $("title").textContent = v[1]; $("pill").textContent = "";
  const box = clear($("view"));
  try { await v[2](box); } catch (e) { box.appendChild(el("div", "notice bad", e.message)); }
}
function refresh() { go(current); }

function showLogin() {
  $("appView").hidden = true; $("loginView").hidden = false;
  $("u").parentElement.hidden = false; $("pw").parentElement.hidden = false; $("step2").hidden = true; ticket = null;
  $("u").focus();
}

$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault(); $("loginErr").textContent = "";
  try {
    if (ticket) {
      me = await api("/api/operator/login/2fa", { method: "POST", json: { ticket, code: $("code2").value.trim() } });
      ticket = null; $("code2").value = ""; boot(); return;
    }
    const r = await api("/api/operator/login", { method: "POST", json: { username: $("u").value, password: $("pw").value } });
    $("pw").value = ""; ticket = r.ticket;
    $("u").parentElement.hidden = true; $("pw").parentElement.hidden = true; $("step2").hidden = false; $("code2").focus();
  } catch (err) { $("loginErr").textContent = err.message; if (/انتهت/.test(err.message)) showLogin(); }
});
$("logout").onclick = async () => { try { await api("/api/operator/logout", { method: "POST" }); } catch {} me = null; showLogin(); };

document.addEventListener("DOMContentLoaded", boot);   // after operator-*.js (deferred) are loaded
