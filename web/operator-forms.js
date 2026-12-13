// Edit a client's commercial data, take a client live (through the existing go-live checks), add a new client.
"use strict";

function editClient(c) {
  const plans = data.plans.filter((p) => p.kind === "plan"), addons = data.plans.filter((p) => p.kind === "addon");
  const f = {
    sector: select(data.sectors.map((s) => [s.id, s.label]), c.sector),
    plan: select(plans.map((p) => [p.id, `${p.name} (${p.monthly_price})`]), c.plan),
    price: input(c.price ?? "", "number"),
    status: select(Object.entries(STATUS_AR), c.status),
    trial_start: input(c.trial_start, "date"), trial_end: input(c.trial_end, "date"), paid_until: input(c.paid_until, "date"),
    notes: el("textarea"),
  };
  f.price.placeholder = "سعر الباقة"; f.price.min = "0"; f.notes.rows = 3; f.notes.value = c.notes || "";
  const checks = el("div", "checks"), boxes = addons.map((a) => {
    const b = input("", "checkbox"); b.checked = c.addons.includes(a.id); b.value = a.id;
    const l = el("label"); l.append(b, el("span", null, `${a.name} (+${a.monthly_price})`)); checks.appendChild(l); return b;
  });
  const msg = el("div", "notice");
  const grid = el("div", "grid2");
  grid.append(labeled("القطاع", f.sector), labeled("الباقة", f.plan), labeled("السعر الشهري (فارغ = سعر الباقة)", f.price),
    labeled("الحالة", f.status), labeled("بداية التجربة", f.trial_start), labeled("نهاية التجربة", f.trial_end),
    labeled("مدفوع حتى", f.paid_until));
  const save = button("حفظ", async () => {
    if (!confirm(`حفظ بيانات «${c.name}»؟`)) return;
    const body = { sector: f.sector.value, plan: f.plan.value, price: f.price.value === "" ? null : Number(f.price.value),
      addons: boxes.filter((b) => b.checked).map((b) => b.value), status: f.status.value, trial_start: f.trial_start.value || null,
      trial_end: f.trial_end.value || null, paid_until: f.paid_until.value || null, notes: f.notes.value };
    try { await api(`/api/operator/clients/${encodeURIComponent(c.slug)}/commercial`, { method: "POST", json: body }); closeDialog(); refresh(); }
    catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
  }, "primary");
  const box = el("div", "actions"); box.append(save, button("إلغاء", closeDialog));
  dialog("بيانات الاشتراك: " + c.name, grid, labeled("الإضافات", checks), labeled("ملاحظات", f.notes), msg, box);
}

function problems(title, list, cls) {
  const w = el("div"); if (!list || !list.length) return w;
  const ul = el("ul", cls); list.forEach((x) => ul.appendChild(el("li", "ltr", x))); w.append(el("b", null, title), ul); return w;
}

async function goLive(c) {
  let check;
  try { check = await api(`/api/operator/clients/${encodeURIComponent(c.slug)}/go-live`); } catch (e) { return alert(e.message); }
  const msg = el("div", "notice"), box = el("div", "actions");
  const intro = el("p", null, check.block.length ? "ما يقدر يتفعل قبل إصلاح هذا:" :
    "التفعيل يوقف وضع التجربة (الرموز تروح لجوال الملف فقط) ويوقف الملفات الوهمية. بعدها أعد تشغيل الخادم.");
  const go = button("تفعيل الآن", async () => {
    if (!confirm(`تفعيل «${c.name}» للعملاء الحقيقيين؟`)) return;
    try {
      const r = await api(`/api/operator/clients/${encodeURIComponent(c.slug)}/go-live`, { method: "POST" });
      clear(box).appendChild(button("تم", () => { closeDialog(); refresh(); }));
      msg.className = "notice"; msg.textContent = "تم التفعيل. أعد تشغيل الخادم ليبدأ الوضع الحقيقي.";
      msg.after(problems("راجع أيضاً:", r.check, "list-warn"));
    } catch (e) {
      msg.className = "notice bad"; msg.textContent = e.message;
      if (e.detail && e.detail.block) msg.after(problems("السبب:", e.detail.block, "list-bad"));
    }
  }, "primary");
  go.disabled = check.block.length > 0;
  box.append(go, button("إلغاء", closeDialog));
  dialog("تفعيل حقيقي: " + c.name, intro, problems("يمنع التفعيل:", check.block, "list-bad"),
    problems("للمراجعة:", check.check, "list-warn"), msg, box);
}

async function newClientView(v) {
  if (!data) data = await api("/api/operator/overview");
  const f = { name: input(""), slug: input(""), host: input(""),
    sector: select(data.sectors.map((s) => [s.id, s.label]), "clinic"),
    plan: select(data.plans.filter((p) => p.kind === "plan").map((p) => [p.id, `${p.name} (${p.monthly_price})`]), "basic") };
  f.slug.placeholder = "alwaha"; f.host.placeholder = "alwaha.noor.sa"; f.slug.className = f.host.className = "ltr";
  const msg = el("div", "notice"), out = el("div");
  const grid = el("div", "grid2");
  grid.append(labeled("اسم المنشأة", f.name), labeled("الاسم المختصر (إنجليزي صغير)", f.slug), labeled("العنوان", f.host),
    labeled("القطاع", f.sector), labeled("الباقة", f.plan));
  const create = button("إنشاء", async () => {
    if (!confirm(`إنشاء «${f.name.value}» على ${f.host.value}؟ تبدأ بتجربة 14 يوم في وضع التجربة.`)) return;
    const body = { name: f.name.value.trim(), slug: f.slug.value.trim(), host: f.host.value.trim().toLowerCase(), sector: f.sector.value, plan: f.plan.value };
    try {
      const r = await api("/api/operator/clients", { method: "POST", json: body });
      msg.className = "notice"; msg.textContent = "تم الإنشاء في وضع التجربة. كلمة مرور المالك تظهر مرة واحدة فقط: أعطها له، ويقدر يغيرها.";
      clear(out).append(el("p", null, "اسم المستخدم: " + r.owner_user), el("div", "secret", r.owner_password));
      create.disabled = true; data = null;
    } catch (e) { msg.className = "notice bad"; msg.textContent = e.message; }
  }, "primary");
  v.appendChild(panel("عميل جديد", grid, el("p", "small", "نفس أمر new-clinic: مجلد خاص، قاعدة بيانات خاصة، مفاتيح خاصة، وحساب مالك."),
    create, msg, out));
}
