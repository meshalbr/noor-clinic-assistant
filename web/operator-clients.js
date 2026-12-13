// Overview (every client, totals, actions) and usage (last 30 days, counts only). Filters: sector, status.
"use strict";

const STATUS_AR = { trial: "تجربة", paying: "مشترك", paused: "موقوف", ended: "منتهي" };
const filters = { sector: "", status: "" };

function planName(id) { const p = (data.plans || []).find((x) => x.id === id); return p ? p.name : id; }
function filtered() { return data.clients.filter((c) => (!filters.sector || c.sector === filters.sector) && (!filters.status || c.status === filters.status)); }

function filterBar(onChange) {
  const sector = select([["", "كل القطاعات"], ...data.sectors.map((s) => [s.id, s.label])], filters.sector);
  const status = select([["", "كل الحالات"], ...Object.entries(STATUS_AR)], filters.status);
  sector.onchange = () => { filters.sector = sector.value; onChange(); };
  status.onchange = () => { filters.status = status.value; onChange(); };
  const bar = el("div", "toolbar"); bar.append(labeled("القطاع", sector), labeled("الحالة", status)); return bar;
}

function trialText(c) {
  if (c.trial_days_left == null) return "—";
  return c.trial_days_left < 0 ? "انتهت" : c.trial_days_left + " يوم";
}

async function overviewView(v) {
  data = await api("/api/operator/overview");
  const t = data.totals;
  $("pill").textContent = data.today;
  const grid = el("div", "grid");
  grid.append(stat("الدخل الشهري المتكرر", sar(t.mrr), t.paying + " مشترك"), stat("في التجربة", t.trials),
    stat("تجارب تنتهي خلال 7 أيام", t.trials_ending), stat("دفعات مستحقة", t.payments_due, "خلال 7 أيام أو متأخرة"),
    stat("العملاء", t.clients));
  const holder = el("div");
  const draw = () => clear(holder).appendChild(clientsTable(filtered()));
  v.append(grid, filterBar(draw), holder);
  draw();
}

function clientsTable(rows) {
  return panel("العملاء", table([
    ["المنشأة", (c) => { const w = el("div"); w.append(el("b", null, c.name), el("div", "small ltr", c.slug)); return w; }],
    ["القطاع", (c) => c.sector_label],
    ["العنوان", (c) => el("span", "ltr", (c.hosts[0] || c.local_hosts[0] || ""))],
    ["الباقة", (c) => planName(c.plan) + (c.addons.length ? " + " + c.addons.map(planName).join("، ") : "")],
    ["الحالة", (c) => tag(STATUS_AR[c.status] || c.status, c.status === "paying" ? "ok" : c.status)],
    ["شهرياً", (c) => sar(c.monthly)],
    ["باقي التجربة", (c) => trialText(c)],
    ["مدفوع حتى", (c) => { const w = el("div", null, c.paid_until || "—"); if (c.payment_due) w.appendChild(tag("مستحق", "warn")); return w; }],
    ["الوضع", (c) => { const w = el("div"); w.appendChild(tag(c.live ? "حقيقي" : "تجريبي", c.live ? "ok" : "warn"));
      if (c.restart_needed) w.appendChild(el("div", "small", "يحتاج إعادة تشغيل")); return w; }],
    ["المساعد", (c) => tag(c.assistant_on ? "يعمل" : "موقوف", c.assistant_on ? "ok" : "off")],
    ["آخر نشاط", (c) => when(c.last_activity)],
    ["", (c) => actions(c)],
  ], rows));
}

function actions(c) {
  const w = el("div");
  w.appendChild(button("تعديل", () => editClient(c)));
  w.appendChild(c.assistant_on
    ? button("إيقاف المساعد", () => switchAssistant(c, false), "danger")
    : button("تشغيل المساعد", () => switchAssistant(c, true)));
  if (!c.live && c.can_go_live) w.appendChild(button("تفعيل حقيقي", () => goLive(c)));
  w.appendChild(link("لوحته", c.admin_url));
  return w;
}

async function switchAssistant(c, on) {
  const q = on ? `تشغيل مساعد «${c.name}» من جديد؟` : `إيقاف مساعد «${c.name}»؟ كل رسائل عملائه بتتحول لموظفيه.`;
  if (!confirm(q)) return;
  try { await api(`/api/operator/clients/${encodeURIComponent(c.slug)}/assistant`, { method: "POST", json: { on } }); refresh(); }
  catch (e) { alert(e.message); }
}

async function usageView(v) {
  data = await api("/api/operator/overview");
  $("pill").textContent = "آخر " + data.days + " يوم · أعداد فقط";
  const holder = el("div");
  const n = (x) => Number(x || 0).toLocaleString("en-US");
  const draw = () => {
    const rows = filtered(), sum = (k) => rows.reduce((s, c) => s + (c.usage[k] || 0), 0);
    const all = { name: "المجموع", usage: Object.fromEntries(Object.keys((rows[0] || {}).usage || {}).map((k) => [k, sum(k)])) };
    clear(holder).appendChild(panel("استخدام كل عميل", table([
      ["المنشأة", (c) => c.name],
      ["المحادثات", (c) => n(c.usage.conversations)],
      ["الرسائل", (c) => n(c.usage.messages)],
      ["حجوزات/إجراءات المساعد", (c) => n(c.usage.actions_by_assistant)],
      ["مكالمات رد عليها", (c) => n(c.usage.calls_answered)],
      ["طلبات موظف مفتوحة", (c) => n(c.usage.open_handoffs)],
      ["تنبيهات مفتوحة", (c) => n(c.usage.open_alerts)],
      ["طلبات الذكاء الاصطناعي", (c) => n(c.usage.ai_calls)],
      ["الرموز (دخل/خرج)", (c) => el("span", "ltr", n(c.usage.tokens_in) + " / " + n(c.usage.tokens_out))],
      ["تكلفة تقديرية", (c) => sar(c.usage.ai_cost_sar)],
    ], rows.length ? [...rows, all] : rows),
    el("p", "small", "التكلفة تقدير من عدد الرموز وسعر المزود (llm.price_per_million_sar في إعدادات العميل). لا أسماء ولا أرقام ولا نصوص رسائل هنا.")));
  };
  v.append(filterBar(draw), holder);
  draw();
}
