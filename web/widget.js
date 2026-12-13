// The assistant on ANY website: the clinic pastes one line before </body>:
//
//   <script src="https://ASSISTANT-HOST/static/widget.js" defer></script>
//
// Optional attributes: data-side="left|right" (default left: Arabic sites), data-label="..." , data-color="#0B6E69".
// It adds a round button; tapping it opens the chat (ASSISTANT-HOST/embed) in a panel, full screen on phones.
// - drawn inside a shadow root: the clinic's own CSS cannot break it, and it cannot break the clinic's page
// - the chat loads only when opened (fast pages, no empty conversations from visitors who never tap)
// - the chat page may only be framed by sites listed in security.frame_ancestors (config/clinic.yaml)
(() => {
  "use strict";
  const me = document.currentScript;
  if (!me || window.__clinicAssistantWidget) return;
  window.__clinicAssistantWidget = true;
  const origin = new URL(me.src).origin;
  const side = me.dataset.side === "right" ? "right" : "left";
  const label = me.dataset.label || "تحدث مع نور";
  const color = /^#[0-9a-fA-F]{3,8}$/.test(me.dataset.color || "") ? me.dataset.color : "#0B6E69";

  const host = document.createElement("div");
  host.style.cssText = `position:fixed;z-index:2147483000;bottom:20px;${side}:20px;`;
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `
    <style>
      * { box-sizing: border-box; font-family: system-ui, "Segoe UI", Tahoma, sans-serif; }
      .open { display: flex; align-items: center; gap: 10px; border: 0; cursor: pointer; color: #fff; background: ${color};
        padding: 12px 20px 12px 14px; border-radius: 999px; font-size: 16px; font-weight: 700; direction: rtl;
        box-shadow: 0 10px 30px rgba(0,0,0,.25); transition: transform .15s; }
      .open:hover { transform: translateY(-2px); }
      .dot { width: 34px; height: 34px; border-radius: 12px; display: grid; place-items: center; background: rgba(255,255,255,.22); font-size: 18px; }
      .panel { position: fixed; bottom: 20px; ${side}: 20px; width: 400px; height: min(680px, calc(100vh - 40px)); border-radius: 22px;
        overflow: hidden; background: #fff; box-shadow: 0 24px 70px rgba(0,0,0,.3); }
      .panel[hidden], .open[hidden] { display: none; }
      iframe { width: 100%; height: 100%; border: 0; display: block; }
      @media (max-width: 600px) { .panel { inset: 0; width: 100%; height: 100%; border-radius: 0; } }
    </style>
    <button class="open" type="button"><span class="dot">💬</span><span class="txt"></span></button>
    <div class="panel" role="dialog" hidden></div>`;
  root.querySelector(".txt").textContent = label;   // text, never HTML
  const btn = root.querySelector(".open"), panel = root.querySelector(".panel");
  btn.setAttribute("aria-label", label); panel.setAttribute("aria-label", label);   // attributes, so any label is safe
  let frame = null;
  btn.onclick = () => {
    if (!frame) {
      frame = document.createElement("iframe");
      frame.title = label;
      frame.src = origin + "/embed";
      frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-popups");   // tel: links open the dialer
      panel.appendChild(frame);
    }
    panel.hidden = false; btn.hidden = true;
  };
  // the chat's own header has the close button (×): it asks us to close, and only the assistant's origin is obeyed
  window.addEventListener("message", (e) => {
    if (e.origin === origin && e.data && e.data.type === "clinic-assistant:close") { panel.hidden = true; btn.hidden = false; btn.focus(); }
  });
  document.body.appendChild(host);
})();
