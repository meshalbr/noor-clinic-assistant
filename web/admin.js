// Staff dashboard core: helpers, login, the menu (VIEWS) and boot. Each view lives in its own admin-<view>.js,
// loaded after this file. All server text goes on the page through textContent (never innerHTML).
"use strict";

const $ = (id) => document.getElementById(id);
let me = null;

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
function when(t) { return t ? new Date(t * 1000).toLocaleString("ar-SA-u-nu-latn", { dateStyle: "short", timeStyle: "short" }) : ""; }

async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.json) { o.body = JSON.stringify(opts.json); o.headers["Content-Type"] = "application/json"; }
  if (opts.form) o.body = opts.form;
  if (o.method !== "GET" && me) o.headers["X-CSRF-Token"] = me.csrf;
  const r = await fetch(path, o);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== "/api/staff/login") { showLogin(); throw new Error("سجل دخول"); }
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "خطأ " + r.status);
  return data;
}

function table(cols, rows, onClick) {
  const t = el("table"), head = el("tr");
  cols.forEach((c) => head.appendChild(el("th", null, c[0])));
  t.appendChild(head);
  if (!rows.length) { const tr = el("tr"); const td = el("td", "small", "لا يوجد شيء بعد."); td.colSpan = cols.length; tr.appendChild(td); t.appendChild(tr); }
  rows.forEach((r) => {
    const tr = el("tr", onClick ? "click" : null);
    cols.forEach((c) => { const v = c[1](r); const td = el("td"); if (v instanceof Node) td.appendChild(v); else td.textContent = v ?? ""; tr.appendChild(td); });
    if (onClick) tr.onclick = () => onClick(r);
    t.appendChild(tr);
  });
  return t;
}
function panel(title, ...kids) { const p = el("div", "panel"); if (title) p.appendChild(el("h3", null, title)); kids.forEach((k) => p.appendChild(k)); return p; }
function stat(label, value, note) { const s = el("div", "stat"); s.append(el("small", null, label), el("b", null, value)); if (note) s.appendChild(el("em", null, note)); return s; }
function tag(label, cls) { return el("span", "tag " + (cls || ""), label); }

const VIEWS = [
  ["overview", "نظرة عامة", (v) => overview(v)],
  ["settings", "إعدادات العيادة", (v) => clinicSettings(v)],
  ["reports", "التقارير", (v) => reports(v)],
  ["handoffs", "طلبات الموظف", (v) => handoffs(v)],
  ["appointments", "قائمة المواعيد", (v) => appointments(v)],
  ["conversations", "المحادثات", (v) => conversations(v)],
  ["documents", "ملفات الشركة", (v) => documents(v)],
  ["assistant", "المساعد الداخلي", (v) => staffAssistant(v)],
  ["users", "المستخدمين", (v) => users(v)],
  ["audit", "سجل الأحداث", (v) => audit(v)],
];

async function boot() {
  try { me = await api("/api/staff/me"); } catch { return showLogin(); }
  $("loginView").hidden = true; $("appView").hidden = false;
  if (me.needs_2fa_setup) return twoStepSetup();
  showAlerts();
  const cfg = await (await fetch("/api/config")).json();
  document.documentElement.style.setProperty("--p", cfg.primary);
  $("clinic").textContent = cfg.clinic;
  $("whoami").textContent = me.username + " · " + me.role_ar;
  const nav = clear($("nav"));
  VIEWS.filter(([id]) => me.perms.includes(id)).forEach(([id, label, fn]) => {
    const b = el("button", null); b.type = "button"; b.dataset.id = id; b.appendChild(el("span", null, label));
    b.onclick = () => go(id, label, fn); nav.appendChild(b);
  });
  $("botSwitch").parentElement.hidden = !me.perms.includes("settings");
  const first = VIEWS.find(([id]) => me.perms.includes(id));
  go(...first);
}

async function go(id, label, fn) {
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("on", b.dataset.id === id));
  $("title").textContent = label; $("pill").textContent = "";
  const v = clear($("view"));
  try { await fn(v); } catch (e) { v.appendChild(el("div", "notice bad", e.message)); }
}

function showLogin() {
  $("appView").hidden = true; $("loginView").hidden = false;
  $("u").parentElement.hidden = false; $("pw").parentElement.hidden = false; if ($("step2")) $("step2").hidden = true;
  $("u").focus();
}

let ticket = null;   // two-step login: the password was right, now the 6-digit code from the app
$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault(); $("loginErr").textContent = "";
  try {
    if (ticket) {
      me = await api("/api/staff/login/2fa", { method: "POST", json: { ticket, code: $("code2").value.trim() } });
      ticket = null; $("code2").value = ""; boot(); return;
    }
    const r = await api("/api/staff/login", { method: "POST", json: { username: $("u").value, password: $("pw").value } });
    $("pw").value = "";
    if (r.need_2fa) { ticket = r.ticket; showSecondStep(); return; }
    me = r; boot();
  } catch (err) { $("loginErr").textContent = err.message; if (/انتهت/.test(err.message)) { ticket = null; showLogin(); } }
});
function showSecondStep() {
  let box = $("step2");
  if (!box) {
    box = el("label", "field"); box.id = "step2";
    const i = el("input"); i.id = "code2"; i.inputMode = "numeric"; i.autocomplete = "one-time-code"; i.placeholder = "123456 أو رمز استرداد";
    box.append(el("span", null, "رمز التحقق من تطبيق المصادقة"), i);
    $("loginForm").insertBefore(box, $("loginErr"));
  }
  box.hidden = false; $("u").parentElement.hidden = true; $("pw").parentElement.hidden = true; $("code2").focus();
}
$("logout").onclick = async () => { try { await api("/api/staff/logout", { method: "POST" }); } catch {} me = null; showLogin(); };
$("botSwitch").onclick = async () => {
  const on = $("botSwitch").getAttribute("aria-checked") !== "true";
  if (!on && !confirm("إيقاف المساعد؟ كل الرسائل بتتحول للموظفين.")) return;
  const r = await api("/api/staff/settings", { method: "POST", json: { bot_enabled: on } });
  $("botSwitch").setAttribute("aria-checked", String(r.bot_enabled));
};

// ---------------------------------------------------------------------------------------------- alerts banner
async function showAlerts() {
  let list = [];
  try { list = await api("/api/staff/alerts"); } catch { return; }
  let bar = $("alertBar");
  if (bar) bar.remove();
  if (!list.length) return;
  bar = el("div", "alertbar"); bar.id = "alertBar";
  const items = el("ul"); list.slice(0, 5).forEach((a) => items.appendChild(el("li", null, when(a.at) + " — " + a.message)));
  const ok = el("button", "btn", "تم الاطلاع"); ok.type = "button";
  ok.onclick = async () => { await api("/api/staff/alerts/seen", { method: "POST" }); bar.remove(); };
  bar.append(el("b", null, "⚠ تنبيهات تحتاج انتباهك"), items, ok);
  $("view").parentElement.insertBefore(bar, $("view"));
}

// ---------------------------------------------------------------------------------------------- two-step login setup
async function twoStepSetup() {
  clear($("nav")); $("title").textContent = "تفعيل التحقق بخطوتين"; $("pill").textContent = "";
  const v = clear($("view")), msg = el("div", "notice");
  const intro = el("p", null, "لحماية بيانات المرضى، حسابك يحتاج رمزًا من تطبيق مصادقة على جوالك بعد كلمة المرور "
    + "(مثل Google Authenticator أو Microsoft Authenticator).");
  const start = el("button", "btn", "ابدأ"); start.type = "button";
  start.onclick = async () => {
    const r = await api("/api/staff/2fa/start", { method: "POST" });
    const key = el("code", "ltr", r.secret.match(/.{1,4}/g).join(" "));
    const link = el("a", "btn ghost", "افتح في تطبيق المصادقة (من الجوال)"); link.href = r.uri;
    const code = input("", "الرمز من التطبيق (6 أرقام)"); code.inputMode = "numeric";
    const ok = el("button", "btn", "تأكيد"); ok.type = "button";
    ok.onclick = async () => {
      try {
        const done = await api("/api/staff/2fa/confirm", { method: "POST", json: { code: code.value.trim() } });
        const list = el("ol", "ltr"); done.recovery.forEach((c) => list.appendChild(el("li", null, c)));
        const go = el("button", "btn", "حفظتها، كمّل"); go.type = "button"; go.onclick = () => boot();
        clear(v).appendChild(panel("تم التفعيل ✓ رموز الاسترداد",
          el("p", null, "احفظ هذه الرموز في مكان آمن. كل رمز يُستخدم مرة واحدة إذا ضاع جوالك. لن تظهر مرة ثانية."), list, go));
      } catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
    };
    clear(v).appendChild(panel("أضف المفتاح في التطبيق",
      el("p", null, "في التطبيق: إضافة حساب ← إدخال مفتاح الإعداد، واكتب هذا المفتاح:"), key, link,
      el("p", null, "ثم اكتب الرمز اللي يظهر في التطبيق:"), code, ok, msg));
  };
  v.appendChild(panel("خطوة أمان مطلوبة", intro, start));
}

// ---------------------------------------------------------------------------------------------- form helpers
function input(value, ph, cls) { const i = el("input", cls); i.value = value ?? ""; if (ph) i.placeholder = ph; return i; }
function area(value, ph) { const t = el("textarea"); t.value = value ?? ""; t.rows = 3; if (ph) t.placeholder = ph; return t; }
function labeled(label, node) { const w = el("label", "field"); w.append(el("span", null, label), node); return w; }

function rowsEditor(items, cols, blank) {
  // a small table editor: one row per item, inputs per column, add / remove buttons
  const box = el("div", "rows"), rows = [];
  function addRow(item) {
    const r = el("div", "row"), ins = cols.map(([key, ph, w]) => { const i = input(item[key], ph); i.style.flex = w || 1; r.appendChild(i); return [key, i]; });
    const x = el("button", "btn ghost", "حذف"); x.type = "button"; x.onclick = () => { r.remove(); rows.splice(rows.indexOf(ins), 1); };
    r.appendChild(x); box.appendChild(r); rows.push(ins);
  }
  (items || []).forEach(addRow);
  const add = el("button", "btn ghost", "+ إضافة"); add.type = "button"; add.onclick = () => addRow(blank);
  const wrap = el("div"); wrap.append(box, add);
  return { node: wrap, value: () => rows.map((ins) => Object.fromEntries(ins.map(([k, i]) => [k, i.value.trim()]))) };
}

document.addEventListener("DOMContentLoaded", boot);   // after admin-*.js (deferred) have added their VIEWS
