// Patients (WP3, docs/UPGRADE-PLAN.md): search, add, edit (phone too), link a relative, CSV import, files waiting
// for reception (opened from the chat). Uses the helpers of admin.js; every text goes on the page through textContent.
"use strict";

const PT = {
  kinds: { national: "هوية وطنية", iqama: "إقامة", border: "رقم حدود", gcc: "هوية خليجية", passport: "جواز سفر", none: "بدون هوية (رقم ملف)" },
  status: { active: "فعّال", pending: "ينتظر الاستقبال", inactive: "موقوف" },
  relations: { child: "ابن / ابنة", spouse: "زوج / زوجة", parent: "أب / أم", worker: "عامل / عاملة منزلية", other: "أخرى" },
};

function ptSelect(options, value) {
  const s = el("select");
  Object.entries(options).forEach(([k, label]) => { const o = el("option", null, label); o.value = k; s.appendChild(o); });
  if (value != null) s.value = value;
  return s;
}

async function patients(v) {
  const q = input("", "اسم، رقم هوية أو جوال"), only = ptSelect({ "": "الكل", pending: "ينتظر الاستقبال", active: "فعّال", inactive: "موقوف", no_mobile: "بدون جوال" }, "");
  const list = el("div"), form = el("div"), note = el("div", "small");
  async function load() {
    const r = await api("/api/staff/patients?q=" + encodeURIComponent(q.value.trim()) + "&status=" + only.value);
    note.textContent = (r.pending ? `${r.pending} ملف ينتظر إكمال الاستقبال (فُتح من المحادثة: تحقق من الهوية عند الحضور). ` : "")
      + (r.no_mobile ? `${r.no_mobile} ملف بدون جوال: ما يقدر صاحبه يتحقق من المحادثة حتى تضيفون جواله (اختر «بدون جوال»).` : "");
    clear(list).appendChild(table([["الاسم", (p) => p.name], ["الهوية", (p) => (PT.kinds[p.id_type] || p.id_type) + " " + p.national_id],
      ["الجوال", (p) => p.phone || ""], ["الميلاد", (p) => p.birth_date],
      ["الحالة", (p) => p.status === "active" ? tag(PT.status.active, "public") : tag(PT.status[p.status] || p.status, "warn")],
      ["صلة", (p) => p.guardian_id ? (PT.relations[p.relation] || "تابع") : ""]], r.patients, (p) => edit(p.id)));
  }
  async function edit(id) {
    const r = id ? await api("/api/staff/patients/" + id) : { patient: { id_type: "national", status: "active" }, family: [] };
    const p = r.patient;
    const f = { name: input(p.name), national_id: input(p.id_type === "none" ? "" : p.national_id, "فاضي للطفل بدون هوية"),
                id_type: ptSelect(PT.kinds, p.id_type), phone: input(p.phone, "05XXXXXXXX"), birth_date: input(p.birth_date, "1990-01-31"),
                gender: ptSelect({ "": "—", male: "ذكر", female: "أنثى" }, p.gender || ""), status: ptSelect(PT.status, p.status) };
    f.birth_date.type = "date";
    const grid = el("div", "grid2");
    [["name", "الاسم الكامل"], ["id_type", "نوع الهوية"], ["national_id", "رقم الهوية / الجواز"], ["phone", "الجوال (تصله رموز التحقق)"],
     ["birth_date", "تاريخ الميلاد"], ["gender", "الجنس"], ["status", "الحالة"]].forEach(([k, label]) => grid.appendChild(labeled(label, f[k])));
    const msg = el("div", "notice"), save = el("button", "btn", id ? "حفظ" : "إضافة المراجع"); save.type = "button";
    save.onclick = async () => {
      const patient = Object.fromEntries(Object.entries(f).map(([k, i]) => [k, i.value.trim()]));
      try {
        await api(id ? "/api/staff/patients/" + id : "/api/staff/patients", { method: id ? "PUT" : "POST", json: { patient } });
        clear(form); await load();
      } catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
    };
    const parts = [grid, save, msg];
    if (id) parts.push(linkBox(id, p, r.guardian, r.guardian_national_id),el("p", "small", "التابعين: " + (r.family.map((x) => x.name).join("، ") || "لا يوجد")));
    clear(form).appendChild(panel(id ? "ملف " + p.name : "مراجع جديد", ...parts));
  }
  function linkBox(id, p, guardian, guardianId) {
    const gid = input(guardianId || "", "رقم هوية ولي الأمر أو رقم ملفه (فاضي: فك الربط)"), rel = ptSelect(PT.relations, p.relation || "child");
    const msg = el("div", "small", guardian ? "تحت ملف: " + guardian : "");
    const b = el("button", "btn ghost", "ربط / فك الربط"); b.type = "button";
    b.onclick = async () => {
      try {
        await api(`/api/staff/patients/${id}/link`, { method: "POST", json: { guardian_national_id: gid.value.trim() || null, relation: rel.value } });
        msg.textContent = "تم"; await load();
      } catch (e) { msg.textContent = e.message; }
    };
    const row = el("div", "row"); row.append(labeled("هوية ولي الأمر", gid), labeled("صلة القرابة", rel), b);
    const w = el("div"); w.append(el("h4", null, "ربط بولي أمر (الزوجة، الوالدين، العاملة المنزلية يربطهم الاستقبال فقط)"), row, msg);
    return w;
  }
  function importBox() {
    const file = el("input"); file.type = "file"; file.accept = ".csv,text/csv";
    const out = el("div", "small"), b = el("button", "btn ghost", "استيراد"); b.type = "button";
    b.onclick = async () => {
      if (!file.files[0]) return;
      const form = new FormData(); form.append("file", file.files[0]);
      try {
        const r = await api("/api/staff/patients/import", { method: "POST", form });
        out.textContent = `أضيف ${r.created} مراجع.` + (r.errors.length ? " صفوف لم تضف: " + r.errors.map((e) => `سطر ${e.line}: ${e.error}`).join(" · ") : "");
        await load();
      } catch (e) { out.textContent = e.message; }
    };
    const row = el("div", "row"); row.append(file, b);
    return panel("استيراد من ملف CSV", el("p", "small", "الأعمدة: national_id, id_type, name, phone, birth_date, gender, guardian_national_id, relation (أو بالعربي: رقم الهوية، الاسم، الجوال، تاريخ الميلاد…)"), row, out);
  }
  q.oninput = () => { clearTimeout(q._t); q._t = setTimeout(load, 300); };
  only.onchange = load;
  const add = el("button", "btn ghost", "+ مراجع جديد"); add.type = "button"; add.onclick = () => edit(null);
  const bar = el("div", "row"); bar.append(q, only, add);
  v.append(panel("المراجعين", bar, note, list), form, importBox());
  await load();
}

VIEWS.push(["patients", "المراجعين", patients]);
