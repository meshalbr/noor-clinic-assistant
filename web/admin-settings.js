// Staff dashboard view (loaded after admin.js, which has the helpers and the menu). Clinic settings: the facts the assistant may state, and the doctors with their weekly hours.
// All server text goes on the page through textContent (never innerHTML).
"use strict";

async function clinicSettings(v) {
  const data = await api("/api/staff/clinic");
  const p = data.profile;
  const f = {};
  const info = el("div", "grid2");
  [["name", "اسم العيادة"], ["name_en", "الاسم بالإنجليزي"], ["city", "المدينة"], ["phone", "رقم الهاتف"], ["emergency", "رقم الطوارئ"],
   ["moh_line", "رقم وزارة الصحة (937)"], ["website", "الموقع (https://)"]].forEach(([k, label]) => { f[k] = input(p[k]); info.appendChild(labeled(label, f[k])); });
  const er = el("input"); er.type = "checkbox"; er.checked = !!p.has_emergency_dept; info.appendChild(labeled("عندنا قسم طوارئ", er));
  f.hours = area(p.hours, "مثال: الأحد إلى الخميس 9 الصبح إلى 9 الليل، الجمعة مغلق");
  f.insurance = area(p.insurance, "ملاحظة عامة عن التأمين، مثل: أحضر بطاقة التأمين والهوية");
  const insurers = rowsEditor((p.insurance_companies || []).map((x) => ({ ...x, aliases: (x.aliases || []).join("، ") })),
    [["name", "شركة التأمين"], ["aliases", "أسماء ثانية، مثل: Bupa، بوپا"], ["note", "ملاحظة، مثل: الدرجة الذهبية فقط", 2]], {});
  const branches = rowsEditor(p.branches, [["id", "رمز (إنجليزي) مثل north", 0.6], ["name", "اسم الفرع"], ["address", "العنوان", 2],
    ["map_url", "رابط الخريطة https://", 1.4], ["phone", "هاتف الفرع", 0.8]], {});
  const prices = rowsEditor(p.prices, [["item", "الخدمة", 2], ["price", "السعر بالريال", 0.6]], {});
  const rules = rowsEditor((p.rules || []).map((t) => ({ t })), [["t", "تعليمة للمراجعين، مثل: احضر قبل موعدك بربع ساعة", 3]], {});
  const msg = el("div", "notice");
  const save = el("button", "btn", "حفظ معلومات العيادة"); save.type = "button";
  save.onclick = async () => {
    msg.className = "notice"; msg.textContent = "يحفظ…";
    try {
      const r = await api("/api/staff/clinic", { method: "PUT", json: { profile: {
        ...Object.fromEntries(Object.entries(f).map(([k, i]) => [k, i.value.trim()])),
        has_emergency_dept: er.checked, insurance_companies: insurers.value(), branches: branches.value(), prices: prices.value(),
        rules: rules.value().map((r) => r.t).filter(Boolean) } } });
      msg.textContent = r.message;
    } catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
  };
  const gaps = el("ul"); (data.missing || []).forEach((m) => gaps.appendChild(el("li", null, m.label)));
  if (gaps.children.length) v.appendChild(panel("أسئلة يسألها المراجعون وما لها معلومة عندك بعد (أضفها في التعليمات أو ارفع ملف عام)", gaps));
  v.append(panel("معلومات العيادة", info, labeled("أوقات الدوام", f.hours), labeled("التأمين", f.insurance), insurers.node),
           panel("الفروع", branches.node), panel("الأسعار (هذي الأرقام فقط اللي تقدر نور تذكرها)", prices.node),
           panel("تعليمات للمراجعين", rules.node), panel(null, save, msg));
  v.appendChild(doctorsPanel(data, p.branches));
}

function doctorsPanel(data, branches) {
  const box = el("div"), form = el("div");
  const days = ["sat", "sun", "mon", "tue", "wed", "thu", "fri"];
  function list(docs) {
    clear(box).appendChild(table([["الطبيب", (d) => d.name + (d.title ? " · " + d.title : "")], ["التخصص", (d) => data.specialties[d.specialty] || d.specialty],
      ["الفرع", (d) => (branches.find((b) => b.id === d.branch) || {}).name || d.branch], ["مواعيد فاضية", (d) => d.free_slots],
      ["الحالة", (d) => d.active ? tag("يعمل", "public") : tag("موقوف")]], docs, (d) => edit(d)));
  }
  function edit(d) {
    d = d || { name: "", specialty: Object.keys(data.specialties)[0], branch: (branches[0] || {}).id, slot_minutes: 30, schedule: {}, active: 1 };
    const name = input(d.name, "د. الاسم");
    const spec = el("select"); Object.entries(data.specialties).forEach(([k, ar]) => { const o = el("option", null, ar); o.value = k; spec.appendChild(o); }); spec.value = d.specialty;
    const br = el("select"); branches.forEach((b) => { const o = el("option", null, b.name); o.value = b.id; br.appendChild(o); }); br.value = d.branch;
    const len = el("select"); [10, 15, 20, 30, 40, 45, 60, 90].forEach((m) => { const o = el("option", null, m + " دقيقة"); o.value = m; len.appendChild(o); }); len.value = d.slot_minutes || 30;
    const act = el("input"); act.type = "checkbox"; act.checked = !!d.active;
    // optional: patients may ask for a female doctor, a consultant, or a doctor's fee (the assistant quotes these)
    const gender = el("select"); [["", "—"], ["female", "طبيبة"], ["male", "طبيب"]].forEach(([v, t]) => { const o = el("option", null, t); o.value = v; gender.appendChild(o); }); gender.value = d.gender || "";
    const title = input(d.title || "", "مثال: استشاري، أخصائي"), fee = input(d.fee == null ? "" : String(d.fee), "فاضي = حسب قائمة الأسعار");
    const sched = {}, grid = el("div", "grid2");
    days.forEach((k) => {
      sched[k] = input((d.schedule[k] || []).map((p) => p.join("-")).join("، "), "مثال: 09:00-12:00، 16:00-21:00 (فاضي = إجازة)");
      grid.appendChild(labeled(data.days[k], sched[k]));
    });
    const msg = el("div", "notice"), save = el("button", "btn", d.id ? "حفظ الطبيب" : "إضافة الطبيب"); save.type = "button";
    save.onclick = async () => {
      const schedule = {};
      for (const k of days) {
        const parts = sched[k].value.split(/[,،]/).map((x) => x.trim()).filter(Boolean);
        if (parts.length) schedule[k] = parts.map((x) => x.split("-").map((t) => t.trim()));
      }
      try {
        const r = await api(d.id ? "/api/staff/doctors/" + d.id : "/api/staff/doctors", { method: d.id ? "PUT" : "POST",
          json: { doctor: { name: name.value.trim(), specialty: spec.value, branch: br.value, slot_minutes: +len.value, schedule, active: act.checked,
                            gender: gender.value || null, title: title.value.trim(), fee: fee.value.trim() } } });
        list(r.doctors); clear(form); msg.textContent = "";
      } catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
    };
    const top = el("div", "grid2");
    top.append(labeled("الاسم", name), labeled("التخصص", spec), labeled("الفرع", br), labeled("مدة الموعد", len), labeled("يستقبل مواعيد", act),
               labeled("طبيب أو طبيبة", gender), labeled("اللقب", title), labeled("سعر الكشف (ريال)", fee));
    clear(form).appendChild(panel(d.id ? "تعديل " + d.name : "طبيب جديد", top, el("p", "small", "أوقات العمل لكل يوم (المواعيد المحجوزة لا تتأثر بأي تعديل):"), grid, save, msg));
  }
  list(data.doctors);
  const add = el("button", "btn ghost", "+ طبيب جديد"); add.type = "button"; add.onclick = () => edit(null);
  const wrap = el("div"); wrap.append(panel("الأطباء وأوقات العمل", box, add), form);
  return wrap;
}
