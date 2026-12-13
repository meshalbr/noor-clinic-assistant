// Reception desk (WP4, docs/UPGRADE-PLAN.md): the whole front-desk day on one page. A day grid per doctor; book by
// phone, walk-in, move, cancel, block a slot, arrived / done / no-show, all in a dialog over the grid. The desk and the
// chat read and write the same slots (api/reception.py), and the grid refreshes itself every 30 seconds.
// The clinic calendar rules the desk too: a closed day, a same-time visit or an inactive file is refused with a reason,
// and staff may go ahead on purpose («تجاوز وأكمل», force). Visits the calendar no longer allows are listed on top
// (read-only; managed on the calendar page) so reception can phone those patients.
// Uses the helpers of admin.js (el, clear, api, panel, tag, input, labeled); server text only through textContent.
"use strict";

(() => {
  const STATUS = { booked: ["محجوز", ""], arrived: ["وصل ✓", "public"], done: ["انتهت الزيارة", "public"], no_show: ["لم يحضر", "hr"] };
  const SET_STATUS = [["arrived", "وصل"], ["done", "انتهت الزيارة"], ["no_show", "لم يحضر"], ["booked", "لم يصل بعد"]];
  const S = { day: null, doctor: "", moving: null, timer: null, data: null, docKey: null };   // the desk's state while the page is open
  const FORCEABLE = "تتجاوز";   // in a refusal staff may override (api/reception.py FORCE_HINT)

  const today = () => new Date(Date.now() + 3 * 3600e3).toISOString().slice(0, 10);   // Riyadh, UTC+3 all year
  const shift = (day, n) => { const d = new Date(day + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
  const weekday = (day) => new Date(day + "T12:00:00Z").toLocaleDateString("ar-SA-u-nu-latn-ca-gregory",
    { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });
  const button = (label, cls, onclick) => { const b = el("button", "btn " + (cls || ""), label); b.type = "button"; b.onclick = onclick; return b; };
  const line = (...kids) => { const r = el("div", "desk-line"); r.append(...kids); return r; };
  const errBox = () => el("div", "notice bad");

  function soonTime() {   // the next 5-minute mark at least 5 minutes from now (a walk-in's default time)
    const [h, m] = new Date(Date.now() + 3 * 3600e3).toISOString().slice(11, 16).split(":").map(Number);
    const t = Math.min(23 * 60 + 55, Math.ceil((h * 60 + m + 5) / 5) * 5);
    return String(Math.floor(t / 60)).padStart(2, "0") + ":" + String(t % 60).padStart(2, "0");
  }

  // ------------------------------------------------------------------------------------------ dialog + actions
  function sheet(title, ...kids) {
    const d = clear(S.dlg);
    d.append(el("h3", null, title), ...kids, button("إغلاق", "ghost", () => d.close()));
    d.showModal();
  }

  async function act(path, body, msg) {
    msg.textContent = "";
    try { await api("/api/staff/desk" + path, { method: "POST", json: body || {} }); S.dlg.close(); await load(); return true; }
    catch (e) {   // the server's reason, in Arabic; a rule staff may override on purpose gets its own button
      msg.textContent = e.message;
      if (e.message.includes(FORCEABLE) && !(body && body.force)) msg.append(" ", button("تجاوز وأكمل", "danger", () => act(path, { ...(body || {}), force: true }, msg)));
      return false;
    }
  }

  function picker() {   // find the patient by name, ID or mobile; numbers come back as their last 4 digits only
    const q = input("", "اسم المراجع أو رقم الهوية أو الجوال"), list = el("div", "desk-results");
    let chosen = null, seq = 0, timer = null;
    async function search() {
      const mine = ++seq, text = q.value.trim(); chosen = null;
      if (text.length < 2) { clear(list); return; }
      const rows = await api("/api/staff/desk/patients?q=" + encodeURIComponent(text));
      if (mine !== seq) return;   // an older answer arriving late
      clear(list);
      if (!rows.length) list.appendChild(el("div", "small", "ما فيه ملف بهذا الاسم أو الرقم. افتح ملفاً جديداً من صفحة المرضى."));
      rows.forEach((p) => {
        const b = el("button", "desk-pick"); b.type = "button";
        b.append(el("b", null, p.name), el("small", null, [p.birth_date, "هوية تنتهي بـ " + p.national_id, p.phone && "جوال ينتهي بـ " + p.phone,
          p.guardian && "ولي الأمر: " + p.guardian].filter(Boolean).join(" · ")));
        if (p.no_shows) b.appendChild(tag("لم يحضر " + p.no_shows + " مرة", "warn"));
        b.onclick = () => { chosen = p.id; list.querySelectorAll(".desk-pick").forEach((x) => x.classList.toggle("on", x === b)); };
        list.appendChild(b);
      });
    }
    q.oninput = () => { clearTimeout(timer); timer = setTimeout(() => search().catch(() => {}), 250); };
    const wrap = el("div"); wrap.append(labeled("المراجع", q), list);
    return { node: wrap, id: () => chosen, focus: () => setTimeout(() => q.focus(), 0) };
  }

  function freeSlot(d, s) {
    const pick = picker(), reason = input("", "مثال: مراجعة، ألم أسنان"), note = input("", "مثال: حجز بالهاتف"), msg = errBox();
    const book = () => pick.id() ? act("/book", { patient_id: pick.id(), slot_id: s.slot_id, reason: reason.value, note: note.value }, msg)
      : (msg.textContent = "اختر المراجع من القائمة أولاً.");
    sheet(`حجز ${s.time} · ${d.name}`, pick.node, labeled("سبب الزيارة (اختياري)", reason), labeled("ملاحظة (اختياري)", note),
      line(button("احجز", "primary", book), button("إقفال هذا الوقت", "danger", () => act(`/slots/${s.slot_id}/block`, null, msg))), msg);
    pick.focus();
  }

  function blockedSlot(d, s) {
    const msg = errBox();
    sheet(`${s.time} · ${d.name}`, el("p", null, "هذا الوقت مقفل: لا يظهر في المحادثة ولا يُحجز."),
      line(button("فتح الوقت للحجز", "primary", () => act(`/slots/${s.slot_id}/unblock`, null, msg))), msg);
  }

  function bookedSlot(d, s) {
    const msg = errBox(), aid = s.appointment_id;
    const facts = [s.phone && "جوال ينتهي بـ " + s.phone, s.reason && "السبب: " + s.reason, s.note && "ملاحظة: " + s.note,
      s.no_shows && `لم يحضر ${s.no_shows} مرة في آخر 90 يوم`].filter(Boolean);
    const kids = [el("p", null, s.patient), ...facts.map((f) => el("div", "small", f))];
    if (S.day <= today()) kids.push(line(...SET_STATUS.filter(([k]) => k !== s.status)
      .map(([k, label]) => button(label, k === "no_show" ? "danger" : "", () => act(`/appointments/${aid}/status`, { status: k }, msg)))));
    else kids.push(el("div", "small", "الحضور والغياب يُسجّلان يوم الموعد."));
    if (s.status === "booked") kids.push(line(
      button("نقل لوقت آخر", "", () => { S.moving = { aid, patient: s.patient, specialty: d.specialty, specialty_ar: d.specialty_ar, from: `${S.day} ${s.time}` }; S.dlg.close(); render(); }),
      button("إلغاء الموعد", "danger", () => confirm(`إلغاء موعد ${s.patient}؟ الوقت يرجع فاضياً ويُعرض على قائمة الانتظار، إلا إذا كان اليوم مغلقاً في التقويم.`) && act(`/appointments/${aid}/cancel`, null, msg))));
    sheet(`${s.time} · ${d.name}`, ...kids, msg);
  }

  function walkIn(d) {
    const t = el("input"), pick = picker(), reason = input("", "سبب الزيارة"), here = el("input"), msg = errBox();
    t.type = "time"; t.value = S.day === today() ? soonTime() : "09:00"; here.type = "checkbox"; here.checked = S.day === today();
    const start = () => `${S.day} ${t.value}`;
    const save = () => pick.id() ? act("/slots", { doctor_id: d.id, start: start(), patient_id: pick.id(), reason: reason.value, arrived: here.checked }, msg)
      : (msg.textContent = "اختر المراجع من القائمة أولاً.");
    sheet(`مراجع بدون موعد · ${d.name}`, labeled("الوقت", t), pick.node, labeled("سبب الزيارة (اختياري)", reason), labeled("وصل الآن", here),
      line(button("سجّل المراجع", "primary", save), button("أضف وقتاً فاضياً فقط", "", () => act("/slots", { doctor_id: d.id, start: start() }, msg))), msg);
    pick.focus();
  }

  async function moveTo(d, s) {
    const m = S.moving;
    if (!confirm(`نقل موعد ${m.patient} إلى ${weekday(S.day)} ${s.time} مع ${d.name}؟`)) return;
    const go = (force) => api(`/api/staff/desk/appointments/${m.aid}/move`, { method: "POST", json: { new_slot_id: s.slot_id, force } });
    try { await go(false); }
    catch (e) {   // a rule staff may override on purpose: ask once, then force
      if (!e.message.includes(FORCEABLE)) { alert(e.message); return; }
      if (!confirm(e.message + "\n\nتجاوز وأكمل النقل؟")) return;
      try { await go(true); } catch (e2) { alert(e2.message); return; }
    }
    S.moving = null; await load();
  }

  // ------------------------------------------------------------------------------------------ the grid
  function slotRow(d, s) {
    const r = el("button", `desk-slot ${s.state}${s.past ? " past" : ""}`), body = el("span", "desk-body");
    r.type = "button"; r.append(el("span", "desk-time", s.time), body);
    const target = S.moving && s.state === "free" && !s.past && d.specialty === S.moving.specialty;
    if (s.state === "free") body.appendChild(el("span", null, target ? "انقل هنا" : "فاضي"));
    else if (s.state === "blocked") body.appendChild(el("span", null, "مقفل"));
    else {
      const [label, cls] = STATUS[s.status] || [s.status, ""];
      body.append(el("b", null, s.patient), tag(label, cls), tag(s.source === "assistant" ? "المساعد" : "الاستقبال", s.source === "assistant" ? "public" : ""));
      if (s.no_shows) body.appendChild(tag("لم يحضر " + s.no_shows, "warn"));
      if (s.confirmed_at) body.appendChild(tag("أكّد بالواتساب", "public")); else if (s.reminder_sent) body.appendChild(tag("أُرسل تذكير"));
    }
    r.disabled = S.moving ? !target : s.state === "free" && s.past;
    r.onclick = () => target ? moveTo(d, s) : s.state === "free" ? freeSlot(d, s) : s.state === "blocked" ? blockedSlot(d, s) : bookedSlot(d, s);
    return r;
  }

  function column(d, slots) {
    const col = el("div", "desk-col"), head = el("div", "desk-head");
    const booked = slots.filter((s) => s.state === "booked").length, free = slots.filter((s) => s.state === "free" && !s.past).length;
    head.append(el("b", null, d.name), el("small", null, `${d.specialty_ar} · ${d.branch_name}`), el("small", null, `${booked} محجوز · ${free} فاضي`));
    if (d.closed) head.appendChild(tag("مغلق: " + d.closed, "hr"));   // the calendar: no new visits; booked ones must move
    col.append(head, button("+ مراجع بدون موعد", "ghost", () => walkIn(d)));
    if (!slots.length) col.appendChild(el("div", "small", "لا توجد أوقات لهذا الطبيب في هذا اليوم."));
    slots.forEach((s) => col.appendChild(slotRow(d, s)));
    return col;
  }

  function render() {
    const g = S.data, m = S.moving;
    clear(S.banner);
    if (m) S.banner.append(el("div", "desk-move", `نقل موعد ${m.patient} (${m.from}): اختر وقتاً فاضياً في ${m.specialty_ar}، في هذا اليوم أو غيّر اليوم.`),
      button("إلغاء النقل", "", () => { S.moving = null; render(); }));
    const docs = g.doctors.filter((d) => !S.doctor || String(d.id) === S.doctor);
    clear(S.board);
    if (!docs.length) S.board.appendChild(el("div", "small", "لا يوجد أطباء في هذا اليوم."));
    docs.forEach((d) => S.board.appendChild(column(d, g.slots.filter((s) => s.doctor_id === d.id))));
  }

  function fillDoctors(doctors) {
    const key = doctors.map((d) => d.id).join();
    if (key === S.docKey) return;   // unchanged: keep the list as it is (a refresh must not close it under the mouse)
    S.docKey = key;
    const sel = clear(S.docSel), all = el("option", null, "كل الأطباء"); all.value = ""; sel.appendChild(all);
    doctors.forEach((d) => { const o = el("option", null, `${d.name} · ${d.specialty_ar}`); o.value = String(d.id); sel.appendChild(o); });
    sel.value = doctors.some((d) => String(d.id) === S.doctor) ? S.doctor : "";
  }

  function mustMove(rows) {   // read-only: who to phone; moving or cancelling is done on the visit's day below
    clear(S.must);
    if (!rows.length) return;
    const list = el("div", "desk-results");
    rows.forEach((r) => {
      const b = el("button", "desk-pick"); b.type = "button";
      b.append(el("b", null, `${r.patient} · ${r.day}`), el("small", null, [r.doctor, r.why, r.phone && "جوال " + r.phone].filter(Boolean).join(" · ")));
      b.onclick = () => { S.date.value = r.start.slice(0, 10); load(); };
      list.appendChild(b);
    });
    S.must.appendChild(panel(`مواعيد لازم تتغير (${rows.length}): اتصل بالمراجع وانقل الموعد أو ألغه`, list));
  }

  async function load() {
    S.day = S.date.value || today(); S.date.value = S.day;
    const [data, must] = await Promise.all([api("/api/staff/desk/day?day=" + S.day), api("/api/staff/desk/must-move").catch(() => [])]);
    S.data = data; mustMove(must);
    fillDoctors(S.data.doctors); render();
    S.info.textContent = weekday(S.day) + (S.day === today() ? " (اليوم)" : "") + " · آخر تحديث "
      + new Date().toLocaleTimeString("ar-SA-u-nu-latn", { hour: "2-digit", minute: "2-digit" });
  }

  async function desk(v) {
    S.day = S.day || today();
    S.date = el("input"); S.date.type = "date"; S.date.value = S.day; S.date.onchange = () => load();
    S.docSel = el("select"); S.docKey = null; S.docSel.onchange = () => { S.doctor = S.docSel.value; render(); };
    S.info = el("span", "small"); S.must = el("div"); S.banner = el("div", "desk-line"); S.board = el("div", "desk-board"); S.dlg = el("dialog", "desk-dialog");
    const step = (n) => { S.date.value = n === 0 ? today() : shift(S.date.value || today(), n); load(); };
    const bar = line(button("→ اليوم السابق", "", () => step(-1)), S.date, button("اليوم", "", () => step(0)), button("اليوم التالي ←", "", () => step(1)), S.docSel);
    v.append(panel(null, bar, S.info), S.must, S.banner, S.board, S.dlg);
    clearInterval(S.timer);
    S.timer = setInterval(() => {   // bookings made in the chat appear without pressing anything
      if (!S.board.isConnected) return clearInterval(S.timer);
      if (!S.dlg.open) load().catch(() => {});
    }, 30000);
    await load();
  }

  const css = el("link"); css.rel = "stylesheet"; css.href = "/static/admin-desk.css";   // CSP: no inline styles
  document.head.appendChild(css);

  const at = VIEWS.findIndex(([id]) => id === "appointments");   // next to the day's list in the menu
  VIEWS.splice(at < 0 ? VIEWS.length : at, 0, ["desk", "مكتب الاستقبال", desk]);
})();
