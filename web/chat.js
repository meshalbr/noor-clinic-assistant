// Customer chat. Every text from the server is put on the page with textContent, never innerHTML:
// nothing the assistant (or an attacker through it) writes can become a script, a link or an image.
"use strict";

const $ = (id) => document.getElementById(id);
const log = $("log"), input = $("input"), send = $("send");
let cid = null, busy = false, cfg = null;

// Arabic or English (expat patients): the switch in the chat header, or automatic when the patient types English.
// The server follows the language of each message (assistant/ai/i18n.py); these are the page's own words.
const T = {
  ar: { online: "متصل · ", placeholder: "اكتب رسالتك…", human: "كلم موظف", disclosure: "تتحدث مع مساعد ذكي · للحالات الطارئة اتصل ",
        handoff: "تم تحويلك لموظف ✓", code: "🔒 رمز التحقق", codeSent: (e) => `أرسلنا رمز من 6 أرقام للجوال المسجل المنتهي بـ ${e}. اكتبه هنا (لا تكتبه في المحادثة).`,
        codeMaybe: "إذا كان الرقم مسجل عندنا بجوال، وصلك رمز على الجوال المسجل: اكتبه هنا. ما وصلك خلال دقيقتين؟ اضغط «كلم موظف» ويتواصلون معك، أو اتصل على العيادة.", demo: (c) => `نسخة تجريبية: الرمز هو ${c} (في النسخة الحقيقية يوصل برسالة)`,
        valid: (m) => `الرمز صالح ${m} دقائق.`, verified: "تم التحقق ✓", iAm: (n) => `تم التحقق، أنا ${n}`, digit: (i) => "الرقم " + i,
        review: "✋ راجع الطلب قبل التنفيذ", yes: "تأكيد", no: "إلغاء", done: "تم بنجاح", emergency: "🚑 حالة طارئة؟", call: "اتصل بالإسعاف ",
        pick: (s) => `أبي موعد ${s.day} مع ${s.doctor} في ${s.branch}`, toggle: "English",
        withStaff: "وصلت رسالتك لفريق العيادة، وبيردون عليك هنا.", others: "دكاترة ثانيين:", doctor: (d) => `أبي مواعيد ${d}`,
        quick: { book: "احجز موعد", mine: "مواعيدي", human: "كلم موظف" }, ask: { book: "أبي أحجز موعد", mine: "أبي أشوف مواعيدي" } },
  en: { online: "Online · ", placeholder: "Type your message…", human: "Talk to staff", disclosure: "You are chatting with an AI assistant · emergencies call ",
        handoff: "You've been transferred to a staff member ✓", code: "🔒 Verification code", codeSent: (e) => `We sent a 6-digit code to the registered phone ending in ${e}. Type it here (not in the chat).`,
        codeMaybe: "If this number is registered with us with a mobile, a code was sent to it: type it here. No code within two minutes? Press «Talk to staff» and they will contact you, or call the clinic.", demo: (c) => `Demo version: the code is ${c} (a real clinic sends it by message)`,
        valid: (m) => `The code is valid for ${m} minutes.`, verified: "Verified ✓", iAm: (n) => `Verified, I'm ${n}`, digit: (i) => "Digit " + i,
        review: "✋ Please review before anything changes", yes: "Confirm", no: "Cancel", done: "Done", emergency: "🚑 Emergency?", call: "Call an ambulance ",
        pick: (s) => `I'd like the appointment on ${s.day_en || s.day} with ${s.doctor} at ${s.branch}`, toggle: "عربي",
        withStaff: "Your message reached the clinic's team; they will reply here.", others: "Other doctors:", doctor: (d) => `I'd like ${d}'s times`,
        quick: { hours: "Opening hours", prices: "Prices", insurance: "Insurance", branches: "Branches", book: "Book", mine: "My appointments", human: "Talk to staff" },
        ask: { book: "I'd like to book an appointment", mine: "I'd like to see my appointments" } },
};
let L = "ar";
const quickButtons = [];
function looksEnglish(text) {
  const latin = (text.match(/[A-Za-z]/g) || []).length, arabic = (text.match(/[؀-ۿ]/g) || []).length;
  return latin >= 3 && latin >= 2 * arabic;
}
function setLang(l) {
  L = l;
  const panel = $("chatPanel");
  panel.dir = l === "en" ? "ltr" : "rtl"; panel.lang = l;
  if (cfg) { $("clinicName").textContent = T[L].online + (l === "en" && cfg.clinic_en ? cfg.clinic_en : cfg.clinic); }
  input.placeholder = T[L].placeholder;
  $("humanBtn").lastChild.nodeValue = " " + T[L].human;
  const d = document.querySelector(".disclosure"); if (d) d.childNodes[1].nodeValue = " " + T[L].disclosure;
  quickButtons.forEach(([b, id, label]) => { b.textContent = (L === "en" ? T.en.quick[id] : null) || label; });
  const t = $("langToggle"); if (t) t.textContent = T[L].toggle;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function scroll() { log.scrollTop = log.scrollHeight; }
function add(node) { log.appendChild(node); scroll(); return node; }
function bubble(who, text) { return add(el("div", "msg " + who, text)); }

async function api(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
                                body: body ? JSON.stringify(body) : null });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail && typeof data.detail === "string" ? data.detail : "صار خطأ، حاول مرة ثانية.");
  return data;
}

function typing(on) {
  const t = $("typingDots");
  if (on && !t) { const d = add(el("div", "typing")); d.id = "typingDots"; d.append(el("i"), el("i"), el("i")); }
  if (!on && t) t.remove();
}

function setBusy(b) { busy = b; send.disabled = b; typing(b); }

async function start() {
  cfg = await (await fetch("/api/config")).json();
  const root = document.documentElement.style;
  root.setProperty("--p", cfg.primary); root.setProperty("--a", cfg.accent);
  $("botName").textContent = cfg.assistant;
  $("avatar").firstChild.nodeValue = cfg.assistant.trim().charAt(0);   // keep the green "online" dot
  $("clinicName").textContent = T[L].online + cfg.clinic;
  $("emergencyLink").textContent = cfg.emergency;
  $("emergencyLink").href = "tel:" + cfg.emergency;
  document.title = cfg.assistant + " · " + cfg.clinic;
  const q = $("quick");
  cfg.quick.forEach((b) => { const btn = el("button", null, b.label); btn.type = "button"; btn.onclick = () => quick(b.id, b.label); q.appendChild(btn); quickButtons.push([btn, b.id, b.label]); });
  const tg = el("button", "human", T[L].toggle); tg.type = "button"; tg.id = "langToggle"; tg.setAttribute("aria-label", "English / عربي");
  tg.onclick = () => setLang(L === "ar" ? "en" : "ar");
  $("humanBtn").parentElement.insertBefore(tg, $("humanBtn"));
  try {
    const s = await api("/api/chat");
    cid = s.conversation;
    bubble("bot", s.greeting);
    if (cfg.privacy) bubble("note", cfg.privacy);   // the clinic's privacy line (PDPL), before the ID is asked
  } catch (e) { bubble("note", e.message); }
  input.focus();
}

function render(res) {
  if (res.ui && res.ui.done) return successCard(res.reply);
  if (res.reply) bubble("bot", res.reply);
  if (res.sources && res.sources.length) {
    const s = add(el("div", "sources"));
    res.sources.slice(0, 3).forEach((t) => s.appendChild(el("span", null, "📄 " + t)));
  }
  const ui = res.ui || {};
  if (ui.emergency) emergencyCard();
  if (ui.slots) slotsRow(ui.slots);
  if (ui.slots && ui.doctors) doctorsRow(ui.slots, ui.doctors);
  if (ui.verify) otpCard(ui.verify);
  if (ui.action) actionCard(ui.action);
  if (ui.handoff) { bubble("note", T[L].handoff); if (ui.contact) contactCard(); poll(); }
  if (ui.with_staff) { bubble("note", T[L].withStaff); poll(); }   // staff hold the chat: the bot stays quiet
}

async function sendText(text) {
  if (!text || busy || !cid) return;
  if (L === "ar" && looksEnglish(text)) setLang("en");
  bubble("me", text);
  setBusy(true);
  try { render(await api(`/api/chat/${cid}/message`, { text })); }
  catch (e) { bubble("note", e.message); }
  finally { setBusy(false); input.focus(); }
}

async function quick(id, label) {
  if (busy || !cid) return;
  if (id === "book" || id === "mine") return sendText(T[L].ask[id]);
  if (id === "human") label = T[L].human;
  bubble("me", (L === "en" && T.en.quick[id]) || label);
  setBusy(true);
  try { render(await api(`/api/chat/${cid}/quick/${id}?lang=${L}`)); }
  catch (e) { bubble("note", e.message); }
  finally { setBusy(false); }
}

function slotsRow(slots) {
  const row = add(el("div", "slots"));
  slots.forEach((s) => {
    const b = el("button", "slot"); b.type = "button";
    const [day, time] = L === "en" && s.day_en ? s.day_en.split(" at ") : s.day.split(" الساعة ");
    b.append(el("b", null, time || s.day), el("small", null, day),
             el("small", null, [s.doctor, s.title, s.branch].filter(Boolean).join(" · ")));
    b.onclick = async () => {   // the tap sends the slot itself, not words the assistant would have to match again
      if (busy || !cid) return;
      bubble("me", T[L].pick(s));
      setBusy(true);
      try { render(await api(`/api/chat/${cid}/slot/${s.slot_id}`)); }
      catch (e) { bubble("note", e.message); }
      finally { setBusy(false); input.focus(); }
    };
    row.appendChild(b);
  });
}

// Doctors with free times but none among the times shown (more than fit): a chip shows that doctor's times.
function doctorsRow(slots, doctors) {
  const shown = new Set(slots.map((s) => s.doctor + "|" + s.branch));
  const others = doctors.filter((d) => !shown.has(d.name + "|" + d.branch));
  if (!others.length) return;
  const row = add(el("div", "slots"));
  row.appendChild(el("small", null, T[L].others));
  others.forEach((d) => {
    const b = el("button", "slot"); b.type = "button";
    b.append(el("b", null, d.name), el("small", null, d.branch));
    b.onclick = async () => {
      if (busy || !cid) return;
      bubble("me", T[L].doctor(d.name));
      setBusy(true);
      try { render(await api(`/api/chat/${cid}/doctor/${d.id}`)); }
      catch (e) { bubble("note", e.message); }
      finally { setBusy(false); input.focus(); }
    };
    row.appendChild(b);
  });
}

function otpCard(v) {
  const card = add(el("div", "card"));
  card.appendChild(el("h4", null, T[L].code));
  card.appendChild(el("p", null, v.phone_end ? T[L].codeSent(v.phone_end) : T[L].codeMaybe));
  if (v.demo_code) card.appendChild(el("div", "demo", T[L].demo(v.demo_code)));
  const boxes = el("div", "otp");
  const inputs = [];
  for (let i = 0; i < 6; i++) {
    const inp = el("input"); inp.inputMode = "numeric"; inp.maxLength = 1; inp.autocomplete = i ? "off" : "one-time-code";
    inp.setAttribute("aria-label", T[L].digit(i + 1));
    inp.oninput = () => {
      inp.value = inp.value.replace(/[^0-9٠-٩]/g, "").slice(-1);
      if (inp.value && i < 5) inputs[i + 1].focus();
      if (inputs.every((x) => x.value)) submit();
    };
    inp.onkeydown = (e) => { if (e.key === "Backspace" && !inp.value && i) inputs[i - 1].focus(); };
    inp.onpaste = (e) => {
      const d = (e.clipboardData.getData("text") || "").replace(/\D/g, "").slice(0, 6);
      if (d.length === 6) { e.preventDefault(); d.split("").forEach((c, k) => (inputs[k].value = c)); submit(); }
    };
    inputs.push(inp); boxes.appendChild(inp);
  }
  card.appendChild(boxes);
  const hint = card.appendChild(el("p", "hint", T[L].valid(v.minutes)));
  inputs[0].focus(); scroll();
  let done = false;
  async function submit() {
    if (done) return;
    const code = inputs.map((x) => x.value).join("");
    try {
      const r = await api(`/api/chat/${cid}/verify`, { code });
      if (r.ok) {
        done = true; card.classList.add("done"); inputs.forEach((x) => (x.disabled = true));
        hint.textContent = T[L].verified;
        sendText(T[L].iAm(r.first_name));
      } else { hint.textContent = r.message; inputs.forEach((x) => (x.value = "")); inputs[0].focus(); }
    } catch (e) { hint.textContent = e.message; }
  }
}

function actionCard(a) {
  const card = add(el("div", "card action"));
  card.appendChild(el("h4", null, T[L].review));
  card.appendChild(el("p", null, a.summary));
  const row = card.appendChild(el("div", "row"));
  const yes = row.appendChild(el("button", "btn go", T[L].yes)); yes.type = "button";
  const no = row.appendChild(el("button", "btn no", T[L].no)); no.type = "button";
  async function decide(accept) {
    yes.disabled = no.disabled = true; card.classList.add("done");
    setBusy(true);
    try { render(await api(`/api/chat/${cid}/actions/${a.id}`, { accept })); }
    catch (e) { bubble("note", e.message); }
    finally { setBusy(false); }
  }
  yes.onclick = () => decide(true);
  no.onclick = () => decide(false);
}

function successCard(text) {
  const card = add(el("div", "card success"));
  const tick = card.appendChild(el("div", "tick"));
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg"); svg.setAttribute("viewBox", "0 0 24 24");
  const path = document.createElementNS(svgNS, "path"); path.setAttribute("d", "M5 12.5l4.5 4.5L19 7.5");
  svg.appendChild(path); tick.appendChild(svg);
  card.appendChild(el("h4", null, T[L].done));
  card.lastChild.style.justifyContent = "center";
  card.appendChild(el("p", null, text));
}

// Hand-off (WP5): a mobile for the call-back, sent to its own route (never into the chat, so the model never sees it),
// and the staff replies, fetched every few seconds while the request is open.
const HANDOFF_T = {
  ar: { title: "📞 رقم جوالك للتواصل", hint: "يشوفه موظف العيادة فقط، ويُحذف بعد إغلاق الطلب.", send: "أرسل",
        saved: (e) => `تمام، بيتواصل معك الموظف على الرقم المنتهي بـ ${e}.`, staff: "👤 من فريق العيادة: " },
  en: { title: "📞 Your mobile for a call-back", hint: "Only the clinic's staff see it; it is deleted when the request is closed.", send: "Send",
        saved: (e) => `Thanks, a staff member will contact you on the number ending in ${e}.`, staff: "👤 From the clinic's team: " },
};

function contactCard() {
  const t = HANDOFF_T[L], card = add(el("div", "card"));
  card.appendChild(el("h4", null, t.title));
  const box = el("input"); box.type = "tel"; box.inputMode = "tel"; box.autocomplete = "tel"; box.placeholder = "05XXXXXXXX"; box.maxLength = 20;
  const row = el("div", "row"), go = el("button", "btn go", t.send); go.type = "button";
  row.append(box, go); card.appendChild(row);
  const hint = card.appendChild(el("p", "hint", t.hint));
  go.onclick = async () => {
    go.disabled = true;
    try {
      const r = await api(`/api/chat/${cid}/contact`, { mobile: box.value.trim() });
      card.classList.add("done"); box.disabled = true; hint.textContent = t.saved(r.end);
    } catch (e) { hint.textContent = e.message; go.disabled = false; }
  };
  box.focus(); scroll();
}

let polling = null, lastStaff = 0;
function poll() {
  if (polling || !cid) return;
  const until = Date.now() + 3 * 3600e3;   // a page left open does not ask forever
  const stop = () => { clearInterval(polling); polling = null; };
  polling = setInterval(async () => {
    if (Date.now() > until) return stop();
    try {
      const r = await fetch(`/api/chat/${cid}/updates?after=${lastStaff}`);
      if (!r.ok) { if (r.status === 404) stop(); return; }
      const u = await r.json();
      u.messages.forEach((m) => { lastStaff = Math.max(lastStaff, m.id); bubble("bot staff", HANDOFF_T[L].staff + m.text); });
      if (!u.waiting) stop();
    } catch { /* offline for a moment: the next tick tries again */ }
  }, 5000);
}

function emergencyCard() {
  const card = add(el("div", "card emergency"));
  card.appendChild(el("h4", null, T[L].emergency));
  const a = el("a", null, T[L].call + cfg.emergency); a.href = "tel:" + cfg.emergency;
  card.appendChild(a);
}

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const t = input.value.trim();
  input.value = ""; resize(); sendText(t);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("composer").requestSubmit(); }
});
function resize() {
  input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 120) + "px";
  const n = input.value.length;
  $("counter").textContent = n > 400 ? `${n} / 500` : "";
}
input.addEventListener("input", resize);
$("humanBtn").onclick = () => quick("human", T[L].human);
start();
