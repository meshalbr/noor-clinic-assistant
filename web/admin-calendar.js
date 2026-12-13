// Calendar: closures (Eid, National Day, a doctor's leave), special hours (Ramadan) and the booked visits that must
// move (WP2, docs/UPGRADE-PLAN.md). Loaded after admin.js; uses its helpers. Permission "calendar".
"use strict";

VIEWS.push(["calendar", "التقويم والإجازات", calendarView]);

const CAL_WEEK = ["sat", "sun", "mon", "tue", "wed", "thu", "fri"];
// reasons a Saudi clinic closes; the Eid dates follow the moon, so only the fixed days fill a date
const CAL_REASONS = [["عيد الفطر"], ["عيد الأضحى"], ["اليوم الوطني", "09-23"], ["يوم التأسيس", "02-22"], ["إجازة طبيب"], ["صيانة"]];

function calOptions(select, items, value) {
  items.forEach(([v, label]) => { const o = el("option", null, label); o.value = v; select.appendChild(o); });
  if (value != null) select.value = value;
  return select;
}

function calDate(value) { const i = input(value); i.type = "date"; return i; }

function calNextDay(mmdd) {
  const now = new Date(), y = now.getFullYear(), d = `${y}-${mmdd}`;
  return d >= now.toISOString().slice(0, 10) ? d : `${y + 1}-${mmdd}`;
}

// who a rule covers: the whole clinic, one branch, or one doctor
function calScope(data) {
  const kind = calOptions(el("select"), [["clinic", "العيادة كلها"], ["branch", "فرع"], ["doctor", "طبيب"]], "clinic");
  const which = el("select");
  function fill() {
    clear(which);
    if (kind.value === "branch") calOptions(which, data.branches.map((b) => [b.id, b.name]));
    if (kind.value === "doctor") calOptions(which, data.doctors.map((d) => [String(d.id), d.name]));
    which.hidden = kind.value === "clinic";
  }
  kind.onchange = fill; fill();
  const node = el("div", "row"); node.append(kind, which);
  return { node, kind: () => kind.value, ref: () => (kind.value === "clinic" ? null : which.value) };
}

function calWhere(data, scope, ref) {
  if (scope === "branch") return (data.branches.find((b) => b.id === ref) || {}).name || ref;
  if (scope === "doctor") return (data.doctors.find((d) => String(d.id) === String(ref)) || {}).name || ref;
  return "العيادة كلها";
}

async function calendarView(v) {
  const data = await api("/api/staff/calendar");
  const msg = el("div", "notice");
  async function act(path, opts) {
    msg.className = "notice"; msg.textContent = "يحفظ…";
    try { await api(path, opts); go("calendar", "التقويم والإجازات", calendarView); }
    catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
  }
  v.append(msg, calMustMove(data, act), calClosures(data, act), calSpecialHours(data, act));
}

function calMustMove(data, act) {
  const keep = (r) => { const b = el("button", "btn", "تم التواصل"); b.type = "button";
    b.onclick = () => act(`/api/staff/calendar/must-move/${r.appointment_id}/keep`, { method: "POST" }); return b; };
  const t = table([["المراجع", (r) => r.patient], ["الجوال", (r) => r.phone || "—"], ["الموعد", (r) => r.day],
    ["الطبيب", (r) => r.doctor], ["السبب", (r) => tag(r.why, "warn")], ["", keep]], data.must_move);
  const note = el("p", "small", "مواعيد محجوزة ما يسمح بها التقويم الآن. انقلها من مكتب الاستقبال أو كلم المراجع، ثم اضغط «تم التواصل».");
  return panel(`مواعيد لازم تتغير (${data.must_move.length})`, note, t);
}

function calClosures(data, act) {
  const del = (c) => { const b = el("button", "btn danger", "حذف"); b.type = "button";
    b.onclick = () => act("/api/staff/calendar/closures/" + c.id, { method: "DELETE" }); return b; };
  const list = table([["من", (c) => c.date_from], ["إلى", (c) => c.date_to], ["يشمل", (c) => calWhere(data, c.scope, c.ref)],
    ["السبب", (c) => c.reason], ["", del]], data.closures);
  const from = calDate(), to = calDate(), reason = input("", "السبب، مثل: عيد الفطر"), scope = calScope(data);
  const chips = el("div", "row");
  CAL_REASONS.forEach(([label, mmdd]) => { const b = el("button", "btn ghost", label); b.type = "button";
    b.onclick = () => { reason.value = label; if (mmdd) from.value = to.value = calNextDay(mmdd); }; chips.appendChild(b); });
  const save = el("button", "btn", "حفظ الإغلاق"); save.type = "button";
  save.onclick = () => act("/api/staff/calendar/closures", { method: "POST", json: { closure: {
    date_from: from.value, date_to: to.value || from.value, scope: scope.kind(), ref: scope.ref(), reason: reason.value.trim() } } });
  const form = el("div", "grid2");
  form.append(labeled("من يوم", from), labeled("إلى يوم", to), labeled("يشمل", scope.node), labeled("السبب", reason));
  const note = el("p", "small", "المواعيد الفاضية في هذي الأيام تنحذف ونور ما تعرضها. المواعيد المحجوزة ما تنحذف أبدًا: تظهر فوق في «مواعيد لازم تتغير».");
  return panel("الإغلاقات والإجازات", list, note, chips, form, save);
}

function calSpecialHours(data, act) {
  const del = (o) => { const b = el("button", "btn danger", "حذف"); b.type = "button";
    b.onclick = () => act("/api/staff/calendar/overrides/" + o.id, { method: "DELETE" }); return b; };
  const where = (o) => o.doctor_id ? calWhere(data, "doctor", o.doctor_id) : o.branch ? calWhere(data, "branch", o.branch) : "العيادة كلها";
  const list = table([["الاسم", (o) => o.label], ["من", (o) => o.date_from], ["إلى", (o) => o.date_to], ["يشمل", where],
    ["ما تقوله نور", (o) => o.hours_text], ["", del]], data.overrides);
  const label = input("رمضان"), from = calDate(), to = calDate(), scope = calScope(data);
  const text = area("", "مثال: في رمضان الدوام من 10 الصبح إلى 4 العصر، ومن 9 الليل إلى 12 الليل");
  const days = {}, grid = el("div", "grid2");
  CAL_WEEK.forEach((k) => { days[k] = input("", "مثال: 10:00-16:00، 21:00-23:59 (فاضي = مغلق)"); grid.appendChild(labeled(data.days[k], days[k])); });
  const save = el("button", "btn", "حفظ الأوقات الخاصة"); save.type = "button";
  save.onclick = () => {
    const schedule = {};
    CAL_WEEK.forEach((k) => { const parts = days[k].value.split(/[,،]/).map((x) => x.trim()).filter(Boolean);
      if (parts.length) schedule[k] = parts.map((x) => x.split("-").map((t) => t.trim())); });
    const kind = scope.kind();
    act("/api/staff/calendar/overrides", { method: "POST", json: { override: { label: label.value.trim(), date_from: from.value,
      date_to: to.value, schedule, hours_text: text.value.trim(),
      doctor_id: kind === "doctor" ? +scope.ref() : null, branch: kind === "branch" ? scope.ref() : null } } });
  };
  const top = el("div", "grid2");
  top.append(labeled("الاسم", label), labeled("يشمل", scope.node), labeled("من يوم", from), labeled("إلى يوم", to));
  const note = el("p", "small", "داخل هذي الأيام تحل هذي الأوقات محل جدول الأطباء (للعيادة أو الفرع: في أيام عمل كل طبيب فقط). النص تقوله نور للمراجعين.");
  return panel("أوقات خاصة (رمضان)", list, top, note, grid, labeled("ما تقوله نور للمراجعين", text), save);
}
