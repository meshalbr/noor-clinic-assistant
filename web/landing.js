// Showcase page behaviour: brand name from the settings, sections fade in as they scroll into view.
"use strict";

// /embed = the chat alone, inside the clinic's own website (opened by widget.js). Its close button sits in the chat's
// own header and asks the widget to close (the page cannot close a panel of another site itself).
if (location.pathname === "/embed") {
  document.documentElement.classList.add("embed");
  const x = document.createElement("button");
  x.type = "button"; x.className = "embed-close"; x.setAttribute("aria-label", "إغلاق"); x.textContent = "×";
  x.onclick = () => window.parent.postMessage({ type: "clinic-assistant:close" }, "*");   // carries no data
  document.querySelector(".chat-head").appendChild(x);
}

(async () => {
  try {
    const cfg = await (await fetch("/api/config")).json();
    document.getElementById("brandName").textContent = cfg.assistant + " · المساعد الذكي لـ" + cfg.clinic;
  } catch { /* the chat itself reports connection problems */ }

  const items = document.querySelectorAll(".reveal");
  if (!("IntersectionObserver" in window)) { items.forEach((n) => n.classList.add("in")); return; }
  const io = new IntersectionObserver((entries) => {
    entries.forEach((e) => {
      if (!e.isIntersecting) return;
      const siblings = [...e.target.parentElement.children].filter((c) => c.classList.contains("reveal"));
      e.target.style.transitionDelay = Math.max(0, siblings.indexOf(e.target)) * 90 + "ms";
      e.target.classList.add("in");
      io.unobserve(e.target);
    });
  }, { threshold: 0.15 });
  items.forEach((n) => io.observe(n));
})();
