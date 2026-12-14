"""Always-on-top helper: connect Noor to WhatsApp with Meta's free TEST number, so you can chat with it from your own
WhatsApp. You do the clicks in Meta and paste the keys here; they go into the .env files, hidden, never printed.

One server process (REVIEW-2 N1-4, README "Going live"): this window uses THE Noor server (start.bat's, on 127.0.0.1:8790,
or starts that same server hidden if none runs) and puts a Cloudflare quick tunnel in front of it. The tunnel's address
is no clinic's, so only the webhooks answer there, and each WhatsApp number goes to the clinic you pick in step 3 (its
own .env). Dashboard edits reach WhatsApp patients at once (no second copy with old facts). Closing the window stops
the tunnel, and the server only if this window started it. The quick-tunnel address changes every time: step 5 shows it.

    .venv\\Scripts\\pythonw.exe scripts\\whatsapp_connect.py
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser

from noor_server import ENV, LOG, ROOT, Server, clinics, env_get, env_set, tunnel


# ----------------------------------------------------------------------------------------------- checks
def check_token(number_id: str, token: str) -> str:
    url = f"https://graph.facebook.com/v23.0/{number_id.strip()}?fields=display_phone_number,verified_name"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": "Bearer " + token.strip()}), timeout=20) as r:
            d = json.loads(r.read())
        return f"✓ Works: test number {d.get('display_phone_number', '?')}"
    except urllib.error.HTTPError as e:
        return "✗ Meta refused: copy the Phone number ID and a NEW token again." if e.code in (400, 401, 403) else f"✗ Meta answered {e.code}"
    except Exception as e:
        return f"✗ Could not reach Meta ({type(e).__name__})"


def check_gemini(key: str) -> str:
    """The key works AND the model named in config/clinic.yaml (llm.more_fallbacks) still exists."""
    model = (re.search(r'model: "(gemini[^"]+)"', (ROOT / "config" / "clinic.yaml").read_text(encoding="utf-8")) or [None, "gemini-2.5-flash"])[1]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
    try:
        urllib.request.urlopen(urllib.request.Request(url, headers={"x-goog-api-key": key.strip()}), timeout=20)
        return f"✓ Gemini key works ({model})"
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return f"✗ The key may be fine, but the model «{model}» no longer exists: tell Claude to update clinic.yaml."
        return "✗ Google refused this key: copy it again." if e.code in (400, 401, 403) else f"✗ Google answered {e.code}"
    except Exception as e:
        return f"✗ Could not reach Google ({type(e).__name__})"


# ----------------------------------------------------------------------------------------------- the window
STEPS = [
    ("0. Backup AI key (optional)", ["Today's free AI quota is used up. A free Gemini key keeps Noor answering.",
                                      "Open the page, sign in with Google, press «Create API key», copy it,",
                                      "paste it below and press SAVE. Or press SKIP and try tomorrow morning."],
     ("Open Google AI Studio", "https://aistudio.google.com/apikey"), "gemini"),
    ("1. Create the Meta app", ["Sign in with your Facebook account.",
                                "Create app → use case «Connect with customers through WhatsApp»",
                                "(or Other → Business), then add WhatsApp. Open WhatsApp → API Setup. NEXT."],
     ("Open Meta for Developers", "https://developers.facebook.com/apps/creation/"), None),
    ("2. Add your phone as a tester", ["In API Setup, under «To», choose «Manage phone number list».",
                                        "Add YOUR WhatsApp number and type the code WhatsApp sends you.",
                                        "Then press NEXT."], None, None),
    ("3. Number ID and token", ["In API Setup press «Generate access token» and copy it.",
                                 "Copy the «Phone number ID» too (under the test number). Pick the clinic",
                                 "that answers this number, paste both, then SAVE (the token stays hidden)."], None, "token"),
    ("4. App secret", ["In Meta: App settings → Basic → App secret → Show",
                       "(Meta asks your Facebook password there, not here). Copy it,",
                       "paste it below, then SAVE."], None, "secret"),
    ("5. Connect the webhook", ["In Meta: WhatsApp → Configuration → Webhook → Edit.",
                                "Paste the two values below (COPY buttons), press «Verify and save».",
                                "Then «Webhook fields» → Manage → subscribe «messages»."], None, "webhook"),
    ("6. Try it 🎉", ["From YOUR WhatsApp send «السلام عليكم» to the test number",
                     "(shown in API Setup). Noor answers there.",
                     "Keep this window open: closing it stops the public address."], None, "done"),
]

server = Server()
tunnel_proc = None
public = {"url": ""}
root = tk.Tk()
root.title("Noor on WhatsApp")
root.attributes("-topmost", True)
root.geometry(f"600x440+{root.winfo_screenwidth() - 630}+40")
root.configure(bg="#0b1220")
F = ("Segoe UI", 11)
title = tk.Label(root, font=("Segoe UI", 15, "bold"), fg="#5eead4", bg="#0b1220", anchor="w")
title.pack(fill="x", padx=20, pady=(16, 6))
body = tk.Label(root, font=F, fg="#e2e8f0", bg="#0b1220", justify="left", anchor="w")
body.pack(fill="x", padx=20)
frame = tk.Frame(root, bg="#0b1220")
frame.pack(fill="x", padx=20, pady=10)
status = tk.Label(root, font=("Segoe UI", 11, "bold"), fg="#fcd34d", bg="#0b1220", wraplength=560, justify="left", anchor="w")
status.pack(fill="x", padx=20)
tunnel_line = tk.Label(root, font=("Segoe UI", 9), fg="#8ea3c4", bg="#0b1220", anchor="w")
tunnel_line.pack(side="bottom", fill="x", padx=20, pady=6)
buttons = tk.Frame(root, bg="#0b1220")
buttons.pack(side="bottom", pady=8)
state = {"i": 0}


def on_url(url: str):
    public["url"] = url
    root.after(0, lambda: tunnel_line.config(text=("Public address ready ✓  " + url) if url else "✗ cloudflared not found"))


def copy(text: str):
    root.clipboard_clear(); root.clipboard_append(text); status.config(text="Copied ✓ now paste it in Meta")


def field(label: str, hidden: bool) -> tk.Entry:
    tk.Label(frame, text=label, font=F, fg="#cbd5e1", bg="#0b1220", anchor="w").pack(fill="x")
    e = tk.Entry(frame, show="•" if hidden else "", font=("Segoe UI", 12), width=52)
    e.pack(fill="x", pady=(0, 8))
    return e


def btn(text, cmd, main=False):
    b = tk.Button(buttons, text=text, command=cmd, font=("Segoe UI", 13 if main else 11, "bold" if main else "normal"),
                  bg="#fcd34d" if main else "#1f2a40", fg="#0b1220" if main else "white", relief="flat", padx=16)
    b.pack(side="left", padx=6)


def show(i: int):
    state["i"] = i
    t, lines, link, kind = STEPS[i]
    title.config(text=t); body.config(text="\n".join(lines)); status.config(text="")
    for w in list(frame.children.values()) + list(buttons.children.values()):
        w.destroy()
    if link:
        tk.Button(frame, text=link[0], command=lambda: webbrowser.open(link[1]), font=F, bg="#1f2a40", fg="white", relief="flat").pack(anchor="w", pady=4)
    nxt = lambda: show(i + 1)
    if kind == "gemini":
        e = field("Gemini API key", True)

        def save_checked():
            key = e.get().strip()
            if len(key) < 20:
                return status.config(text="The box looks empty: paste the key (Ctrl+V).")
            msg = check_gemini(key)
            e.delete(0, "end")
            if msg.startswith("✓"):
                env_set(ENV, GEMINI_API_KEY=key)
                root.after(900, nxt)
            status.config(text=msg)
        btn("SKIP", nxt); btn("SAVE", save_checked, True)
    elif kind == "token":
        n, tok = field("Phone number ID", False), field("Access token (hidden)", True)
        options = clinics()
        pick = tk.StringVar(value=options[-1][0] if len(options) == 2 else options[0][0])
        tk.Label(frame, text="Clinic that answers this number", font=F, fg="#cbd5e1", bg="#0b1220", anchor="w").pack(fill="x")
        tk.OptionMenu(frame, pick, *[o[0] for o in options]).pack(anchor="w")

        def save():
            nid, token = n.get().strip(), tok.get().strip()
            if not nid.isdigit() or len(token) < 30:
                return status.config(text="Paste the Phone number ID (digits) and the token.")
            msg = check_token(nid, token)
            tok.delete(0, "end")
            status.config(text=msg)
            if msg.startswith("✓"):
                own = next(o[2] for o in options if o[0] == pick.get())   # that clinic's own .env (Config.own_secret)
                env_set(own, WHATSAPP_ENABLED="1", WHATSAPP_PHONE_NUMBER_ID=nid, WHATSAPP_TOKEN=token)
                root.after(1200, nxt)
        btn("SAVE", save, True)
    elif kind == "secret":
        s = field("App secret (hidden)", True)

        def save():
            sec = s.get().strip()
            if not re.fullmatch(r"[0-9a-fA-F]{32}", sec):
                return status.config(text="An App secret is 32 letters/digits: press Show in Meta and copy it again.")
            s.delete(0, "end")
            # the platform checks Meta's signature for every clinic with the shared keys (api/platform.py)
            env_set(ENV, WHATSAPP_APP_SECRET=sec, WHATSAPP_VERIFY_TOKEN=env_get("WHATSAPP_VERIFY_TOKEN") or secrets.token_urlsafe(24))
            server.restart(root, lambda m: status.config(text=m), lambda: root.after(1500, nxt))   # keys are read at start
        btn("SAVE", save, True)
    elif kind == "webhook":
        url = (public["url"] + "/api/whatsapp/webhook") if public["url"] else "(waiting for the public address…)"
        for label, value in (("Callback URL", url), ("Verify token", env_get("WHATSAPP_VERIFY_TOKEN"))):
            row = tk.Frame(frame, bg="#0b1220"); row.pack(fill="x", pady=3)
            tk.Label(row, text=label, width=12, anchor="w", font=F, fg="#cbd5e1", bg="#0b1220").pack(side="left")
            tk.Label(row, text=value[:46] + ("…" if len(value) > 46 else ""), anchor="w", font=("Consolas", 10), fg="white", bg="#16213a").pack(side="left", fill="x", expand=True)
            tk.Button(row, text="COPY", command=lambda v=value: copy(v), bg="#1f2a40", fg="white", relief="flat").pack(side="left", padx=6)
        since = LOG.stat().st_size if LOG.exists() else 0   # only Meta's check from now on (the log is the server's own)

        def watch():   # Meta's check shows up in the server's log (api/platform.py)
            text = LOG.read_bytes()[since:].decode("utf-8", errors="ignore") if LOG.exists() else ""
            if re.search(r"GET /api/whatsapp/webhook -> 200", text):
                status.config(text="✓ Meta connected to Noor. Subscribe «messages», then NEXT.")
            elif state["i"] == 5:
                root.after(1500, watch)
        watch()
        btn("NEXT", nxt, True)
    elif kind == "done":
        btn("CLOSE", closing, True)
    else:
        btn("NEXT", nxt, True)


def closing():
    if tunnel_proc and tunnel_proc.poll() is None:
        tunnel_proc.terminate()
    server.stop()   # only a server this window started
    root.destroy()


root.protocol("WM_DELETE_WINDOW", closing)
show(0)
status.config(text=server.ensure())   # THE Noor server: start.bat's, or the same one started here
tunnel_proc = tunnel(on_url)
tunnel_line.config(text="Starting the public address…")
if os.environ.get("HELPER_SMOKE") == "1":   # self-check: draw every step, then close (used before handing it over)
    for k in range(len(STEPS)):
        root.after(400 * (k + 1), lambda k=k: show(k))
    root.after(400 * (len(STEPS) + 2), closing)
root.mainloop()
