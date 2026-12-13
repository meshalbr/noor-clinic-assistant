// Browser phone (demo): talk to the assistant like a caller. Speech goes to the server (Whisper), the answer is read
// aloud by the browser's own voice (Edge has natural Saudi Arabic voices). Keys work like a real keypad.
"use strict";
const $ = (id) => document.getElementById(id);
const S = { call: null, step: null, keys: "", rec: null, chunks: [], t0: 0, timer: null, busy: false };

function bubble(kind, text) {
  const b = document.createElement("div");
  b.className = "b " + kind;
  b.textContent = text;
  $("log").appendChild(b);
  $("log").scrollTop = $("log").scrollHeight;
}

function voiceFor(lang) {
  const vs = speechSynthesis.getVoices();
  const want = lang === "en" ? ["en-US", "en-GB", "en"] : ["ar-SA", "ar"];
  for (const w of want) {
    const pick = vs.filter((v) => v.lang.replace("_", "-").startsWith(w));
    const natural = pick.find((v) => /natural|online/i.test(v.name));
    if (natural || pick[0]) return natural || pick[0];
  }
  return null;
}

function speak(lines, lang) {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window) || !lines.length) return resolve();
    speechSynthesis.cancel();
    const v = voiceFor(lang);
    let left = lines.length;
    for (const line of lines) {
      // the screen-only direction marks around digits make the voice skip a digit: removed before speaking
      const u = new SpeechSynthesisUtterance(line.replace(/[⁦⁩]/g, ""));
      u.lang = lang === "en" ? "en-US" : "ar-SA";
      if (v) u.voice = v;
      u.rate = 1.02;
      u.onend = u.onerror = () => { if (--left === 0) resolve(); };
      speechSynthesis.speak(u);
    }
  });
}

function setState(text) { $("callState").textContent = text; }

async function play(step) {
  S.step = step;
  S.keys = "";
  $("keys").textContent = "";
  for (const line of step.say) bubble("bot", line);
  $("talk").disabled = true;
  setState("نور تتكلم…");
  await speak(step.say, step.lang);
  if (step.hangup || step.transfer) {
    bubble("sys", step.transfer ? "↪︎ تحويل المكالمة لموظف الاستقبال (في الخط الحقيقي)" : "انتهت المكالمة");
    return hangUp(false);
  }
  $("pad").classList.toggle("hot", step.listen === "menu" || step.listen === "code");
  $("talk").disabled = step.listen === "code";
  setState(step.listen === "code" ? `اكتب الرمز (${step.keys} أرقام)` : step.listen === "menu" ? "اضغط رقم أو تكلم" : "تكلم الحين");
}

async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
  return r.json();
}

async function turn(body, shown) {
  if (!S.call || S.busy) return;
  S.busy = true;
  $("talk").disabled = true;
  setState("لحظة…");
  try {
    if (shown) bubble("me", shown);
    const r = await post(`/api/phone/sim/${S.call}/turn`, body);
    if (body.audio) bubble("me", r.heard ? "🎙️ " + r.heard : "🎙️ (ما انسمع)");
    await play(r.step);
  } catch (e) {
    bubble("sys", "تعذر الاتصال: " + e.message);
    setState("حاول مرة ثانية");
    $("talk").disabled = false;
  } finally {
    S.busy = false;
  }
}

async function startCall() {
  $("log").innerHTML = "";
  $("call").textContent = "📵 إنهاء";
  $("call").classList.add("end");
  S.t0 = Date.now();
  S.timer = setInterval(() => {
    const s = Math.floor((Date.now() - S.t0) / 1000);
    $("timer").textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }, 500);
  bubble("sys", "يرن… ☎");
  try {
    const r = await post("/api/phone/sim/start");
    S.call = r.call;
    await play(r.step);
  } catch (e) {
    bubble("sys", "تعذر الاتصال: " + e.message);
    hangUp(false);
  }
}

function hangUp(byUser) {
  if (byUser) speechSynthesis.cancel();
  if (S.rec && S.rec.state === "recording") S.rec.stop();
  S.call = null;
  clearInterval(S.timer);
  $("call").textContent = "📞 اتصال";
  $("call").classList.remove("end");
  $("talk").disabled = true;
  $("pad").classList.remove("hot");
  setState("انتهت المكالمة");
}

async function toggleTalk() {
  if (S.rec && S.rec.state === "recording") { S.rec.stop(); return; }
  speechSynthesis.cancel();
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch { bubble("sys", "المايك غير متاح. اكتب كلامك في الخانة."); return; }
  const mime = MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : "";
  S.rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
  S.chunks = [];
  S.rec.ondataavailable = (e) => S.chunks.push(e.data);
  S.rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    $("talk").classList.remove("rec");
    $("talk").textContent = "🎙️ اضغط وتكلم";
    const blob = new Blob(S.chunks, { type: S.rec.mimeType || "audio/webm" });
    if (!S.call || blob.size < 1500) { setState("ما انسمع شي، حاول مرة ثانية"); $("talk").disabled = false; return; }
    const b64 = await new Promise((ok) => { const fr = new FileReader(); fr.onload = () => ok(String(fr.result).split(",")[1]); fr.readAsDataURL(blob); });
    turn({ audio: b64, mime: (blob.type || "audio/webm").split(";")[0] });
  };
  S.rec.start();
  $("talk").classList.add("rec");
  $("talk").textContent = "⏹ خلصت";
  setState("أسمعك…");
}

// an ID typed on the keypad is shown masked (someone may be looking at the screen): ••••••••78
// (isolated left-to-right, or Arabic text shows the two digits before the dots)
const masked = (d) => "⁦" + (d.length >= 6 ? "•".repeat(d.length - 2) + d.slice(-2) : d) + "⁩";

function key(k) {
  if (!S.call || S.busy || !S.step) return;
  clearTimeout(S.keyTimer);
  if (S.step.listen === "code") {
    if (!/[0-9]/.test(k)) return;
    S.keys += k;
    $("keys").textContent = "•".repeat(S.keys.length);
    if (S.keys.length >= (S.step.keys || 6)) turn({ digits: S.keys }, "كتبت الرمز " + "•".repeat(S.keys.length));
  } else if (S.step.listen === "menu" && !S.keys && /[0-9]/.test(k)) {
    turn({ digits: k }, "ضغطت " + k);                      // one key picks an option
  } else if (k === "#") {
    if (S.keys) { const d = S.keys; turn({ digits: d }, "كتبت " + masked(d)); }   // a number typed then # (e.g. the ID)
  } else if (/[0-9]/.test(k)) {
    S.keys += k;
    $("keys").textContent = masked(S.keys) + "  ثم #";
    S.keyTimer = setTimeout(() => { if (S.keys) { const d = S.keys; turn({ digits: d }, "كتبت " + masked(d)); } }, 4000);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  try {
    const c = await (await fetch("/api/config")).json();
    $("clinicName").textContent = c.clinic;
    $("assistantName").textContent = c.assistant;
    $("callTitle").textContent = c.clinic;
    document.documentElement.style.setProperty("--p", c.primary);
  } catch { /* the page still works with the defaults */ }
  if ("speechSynthesis" in window) speechSynthesis.getVoices();   // loads the voice list early
  $("call").onclick = () => (S.call ? hangUp(true) : startCall());
  $("talk").onclick = toggleTalk;
  $("pad").addEventListener("click", (e) => { const k = e.target.closest("button")?.dataset.k; if (k) key(k); });
  document.addEventListener("keydown", (e) => { if (e.target.id !== "typeIn" && /^[0-9]$/.test(e.key)) key(e.key); });
  $("typeForm").onsubmit = (e) => {
    e.preventDefault();
    const t = $("typeIn").value.trim();
    if (!t || !S.call) return;
    $("typeIn").value = "";
    turn({ text: t }, t);
  };
});
