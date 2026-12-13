// Unresolved alerts of every client in one list (each with a link to that client's own dashboard), and the operator's
// audit log. Alerts carry the fixed alert text only, never the detail.
"use strict";

const EVENT_AR = {
  login: "دخول", login_recovery_code: "دخول برمز استرداد", login_failed: "كلمة مرور خاطئة", login_2fa_failed: "رمز خاطئ",
  logout: "خروج", assistant_paused: "إيقاف المساعد", assistant_resumed: "تشغيل المساعد", commercial_saved: "تعديل الاشتراك",
  client_created: "عميل جديد", went_live: "تفعيل حقيقي", go_live_refused: "رفض التفعيل", operator_created: "إنشاء الحساب",
  operator_reset: "إعادة تعيين الحساب",
};

async function alertsView(v) {
  const list = await api("/api/operator/alerts");
  $("pill").textContent = list.length + " مفتوح";
  v.appendChild(panel("تنبيهات لم يطلع عليها أحد", table([
    ["الوقت", (a) => when(a.at)],
    ["المنشأة", (a) => a.client_name],
    ["النوع", (a) => el("span", "ltr", a.kind)],
    ["التنبيه", (a) => a.message],
    ["", (a) => link("افتح لوحته", a.admin_url)],
  ], list), el("p", "small", "يُغلق التنبيه من لوحة العميل نفسه («تم الاطلاع»).")));
}

async function auditView(v) {
  const rows = await api("/api/operator/audit");
  v.appendChild(panel("كل إجراء في لوحة المشغّل", table([
    ["الوقت", (r) => when(r.at)],
    ["من", (r) => r.actor],
    ["الحدث", (r) => EVENT_AR[r.event] || r.event],
    ["العميل", (r) => r.client || "—"],
    ["التفاصيل", (r) => el("span", "ltr", r.detail && r.detail !== "{}" ? r.detail : "")],
  ], rows)));
}
