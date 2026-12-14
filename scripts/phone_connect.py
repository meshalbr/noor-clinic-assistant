"""Always-on-top helper: a REAL phone call with Noor, through a free Twilio trial account. You make the account and
paste the keys here (hidden, saved only in the .env files); then press CALL ME and Noor calls your mobile.

One server process (REVIEW-2 N1-4, README "Going live"): this window uses THE Noor server (start.bat's, on 127.0.0.1:8790,
or starts that same server hidden if none runs) and puts a Cloudflare quick tunnel in front of it. The tunnel's address
is no clinic's, so only the webhooks answer there; Twilio's go to the clinic you pick in step 3 (CHANNELS_CLINIC).
Twilio's signature is checked against the address the call came to, so the changing tunnel address needs no restart.
It also points your Twilio number at Noor, so calling that number from any phone reaches her too. Closing the window
stops the tunnel, and the server only if this window started it. Trial accounts first play a short Twilio message:
press any key, then Noor speaks.

    .venv\\Scripts\\pythonw.exe scripts\\phone_connect.py
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from noor_server import ENV, Server, clinics, env_get, env_set, tunnel


def e164(number: str) -> str:
    """05xxxxxxxx / 9665xxxxxxxx / +1... -> +E.164"""
    d = re.sub(r"\D", "", number or "")
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("05") and len(d) == 10:
        d = "966" + d[1:]
    return "+" + d if d else ""


# ----------------------------------------------------------------------------------------------- Twilio REST
def twilio(method: str, path: str, data: dict | None = None) -> dict:
    sid, token = env_get("TWILIO_ACCOUNT_SID"), env_get("TWILIO_AUTH_TOKEN")
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}{path}"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode()})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read() or b"{}")


def twilio_error(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        try:
            d = json.loads(e.read())
            return f"✗ Twilio: {d.get('message', e.code)}"
        except Exception:
            return f"✗ Twilio answered {e.code}"
    return f"✗ Could not reach Twilio ({type(e).__name__})"


def check_keys(sid: str, token: str, number: str) -> str:
    env_set(ENV, TWILIO_ACCOUNT_SID=sid, TWILIO_AUTH_TOKEN=token)
    try:
        acc = twilio("GET", ".json")
        nums = twilio("GET", "/IncomingPhoneNumbers.json?" + urllib.parse.urlencode({"PhoneNumber": number}))
    except Exception as e:
        return twilio_error(e)
    if not nums.get("incoming_phone_numbers"):
        return f"✗ The keys work ({acc.get('type', '')} account), but {number} is not a number in this account. Copy it from «Active numbers»."
    return f"✓ Works: {acc.get('type', 'Trial')} account, number {number}"


def point_number_at(url: str) -> str:
    """The Twilio number's 'A call comes in' webhook -> Noor (so calling the number reaches her)."""
    try:
        nums = twilio("GET", "/IncomingPhoneNumbers.json?" + urllib.parse.urlencode({"PhoneNumber": env_get("TWILIO_FROM")}))
        sid = nums["incoming_phone_numbers"][0]["sid"]
        twilio("POST", f"/IncomingPhoneNumbers/{sid}.json", {"VoiceUrl": url + "/api/phone/twilio/voice", "VoiceMethod": "POST",
                                                             "StatusCallback": url + "/api/phone/twilio/status", "StatusCallbackMethod": "POST"})
        return "✓ Your Twilio number now rings Noor."
    except Exception as e:
        return twilio_error(e)


def call_me(url: str) -> str:
    try:
        c = twilio("POST", "/Calls.json", {"To": env_get("PHONE_TEST_TO"), "From": env_get("TWILIO_FROM"),
                                          "Url": url + "/api/phone/twilio/voice", "Method": "POST",
                                          "StatusCallback": url + "/api/phone/twilio/status", "StatusCallbackMethod": "POST"})
        return f"📞 Calling you now… (status: {c.get('status', '?')}). Trial: press any key after Twilio's message."
    except Exception as e:
        msg = twilio_error(e)
        if "permission" in msg.lower() or "geo" in msg.lower() or "21215" in msg:
            msg += "\nTurn on Saudi Arabia in Voice → Settings → Geo permissions (step 2), then CALL ME again."
        return msg


# ----------------------------------------------------------------------------------------------- the window
STEPS = [
    ("1. Make a free Twilio account", ["Sign up (email + password, on Twilio's page, not here).",
                                        "Twilio checks YOUR mobile with a code: use the mobile Noor should call.",
                                        "In the console press «Get a phone number» (free on trial). NEXT."],
     ("Open Twilio sign-up", "https://www.twilio.com/try-twilio"), None),
    ("2. Allow calls to Saudi Arabia", ["Open the page, tick «Saudi Arabia» under Middle East (Voice),",
                                         "press «Save». (Trial accounts can only call your verified mobile.)",
                                         "Then NEXT."],
     ("Open Voice geo permissions", "https://console.twilio.com/us1/develop/voice/settings/geo-permissions"), None),
    ("3. Keys and numbers", ["Console home → «Account Info»: copy Account SID and Auth Token.",
                              "Your Twilio number is in Phone Numbers → Active numbers. Pick the clinic",
                              "that answers it, paste all four below, then SAVE (the token stays hidden)."], None, "keys"),
    ("4. Call 📞", ["Press CALL ME: your mobile rings. Trial: Twilio says a sentence first, press any key.",
                    "Then talk to Noor: «أبي موعد عند دكتور العظام». Choose by key, ID 1012345678 (demo patient),",
                    "the demo code is read to you, press 1 to confirm. You can also call your Twilio number."], None, "call"),
]

server = Server()
tunnel_proc = None
public = {"url": ""}
root = tk.Tk()
root.title("Noor on a real phone call")
root.attributes("-topmost", True)
root.geometry(f"620x460+{root.winfo_screenwidth() - 650}+40")
root.configure(bg="#0b1220")
F = ("Segoe UI", 11)
title = tk.Label(root, font=("Segoe UI", 15, "bold"), fg="#5eead4", bg="#0b1220", anchor="w")
title.pack(fill="x", padx=20, pady=(16, 6))
body = tk.Label(root, font=F, fg="#e2e8f0", bg="#0b1220", justify="left", anchor="w")
body.pack(fill="x", padx=20)
frame = tk.Frame(root, bg="#0b1220")
frame.pack(fill="x", padx=20, pady=10)
status = tk.Label(root, font=("Segoe UI", 11, "bold"), fg="#fcd34d", bg="#0b1220", wraplength=580, justify="left", anchor="w")
status.pack(fill="x", padx=20)
tunnel_line = tk.Label(root, font=("Segoe UI", 9), fg="#8ea3c4", bg="#0b1220", anchor="w")
tunnel_line.pack(side="bottom", fill="x", padx=20, pady=6)
buttons = tk.Frame(root, bg="#0b1220")
buttons.pack(side="bottom", pady=8)


def on_url(url: str):
    public["url"] = url
    root.after(0, lambda: tunnel_line.config(text=("Public address ready ✓  " + url) if url else "✗ cloudflared not found"))


def field(label: str, hidden: bool, value: str = "") -> tk.Entry:
    tk.Label(frame, text=label, font=F, fg="#cbd5e1", bg="#0b1220", anchor="w").pack(fill="x")
    e = tk.Entry(frame, show="•" if hidden else "", font=("Segoe UI", 12), width=52)
    e.insert(0, value)
    e.pack(fill="x", pady=(0, 6))
    return e


def btn(text, cmd, main=False):
    tk.Button(buttons, text=text, command=cmd, font=("Segoe UI", 13 if main else 11, "bold" if main else "normal"),
              bg="#fcd34d" if main else "#1f2a40", fg="#0b1220" if main else "white", relief="flat", padx=16).pack(side="left", padx=6)


def busy(work, done):
    """Run a network call off the window thread, then show its message."""
    status.config(text="…")
    threading.Thread(target=lambda: (lambda m: root.after(0, lambda: done(m)))(work()), daemon=True).start()


def show(i: int):
    t, lines, link, kind = STEPS[i]
    title.config(text=t); body.config(text="\n".join(lines)); status.config(text="")
    for w in list(frame.children.values()) + list(buttons.children.values()):
        w.destroy()
    if link:
        tk.Button(frame, text=link[0], command=lambda: webbrowser.open(link[1]), font=F, bg="#1f2a40", fg="white", relief="flat").pack(anchor="w", pady=4)
    nxt = lambda: show(i + 1)
    if kind == "keys":
        sid = field("Account SID (starts with AC)", False, env_get("TWILIO_ACCOUNT_SID"))
        tok = field("Auth Token (hidden)", True)
        num = field("Your Twilio number (e.g. +1 555 123 4567)", False, env_get("TWILIO_FROM"))
        me = field("YOUR mobile, the one you verified (05…)", False, env_get("PHONE_TEST_TO"))
        options = clinics()
        now = next((o[0] for o in options if o[1] == (env_get("CHANNELS_CLINIC") or "default")), options[0][0])
        pick = tk.StringVar(value=now)
        tk.OptionMenu(frame, pick, *[o[0] for o in options]).pack(anchor="w")

        def save():
            s, k, n, m = sid.get().strip(), tok.get().strip() or env_get("TWILIO_AUTH_TOKEN"), e164(num.get()), e164(me.get())
            if not s.startswith("AC") or len(k) < 20 or len(n) < 8 or len(m) < 10:
                return status.config(text="Fill all four boxes (SID starts with AC; paste the token with Ctrl+V).")
            tok.delete(0, "end")
            env_set(ENV, TWILIO_FROM=n, PHONE_TEST_TO=m)
            label, slug, own = next(o for o in options if o[0] == pick.get())

            def finish(msg):
                status.config(text=msg)
                if msg.startswith("✓"):   # Twilio's calls on the tunnel go to that clinic, whose phone channel is on
                    env_set(ENV, CHANNELS_CLINIC=slug)
                    env_set(own, PHONE_ENABLED="1")
                    server.restart(root, lambda t: status.config(text=t), lambda: root.after(1500, nxt))   # keys at start
            busy(lambda: check_keys(s, k, n), finish)
        btn("SAVE", save, True)
    elif kind == "call":
        def go():
            if not public["url"]:
                return status.config(text="Waiting for the public address (bottom line)… try again in a few seconds.")
            busy(lambda: point_number_at(public["url"]) + "\n" + call_me(public["url"]), lambda m: status.config(text=m))
        btn("CLOSE", closing); btn("CALL ME 📞", go, True)
    else:
        btn("NEXT", nxt, True)


def closing():
    if tunnel_proc and tunnel_proc.poll() is None:
        tunnel_proc.terminate()
    server.stop()   # only a server this window started
    root.destroy()


root.protocol("WM_DELETE_WINDOW", closing)
line_on = any(env_get("PHONE_ENABLED", o[2]) == "1" for o in clinics() if o[1] == (env_get("CHANNELS_CLINIC") or "default"))
show(3 if line_on and env_get("TWILIO_ACCOUNT_SID") and env_get("TWILIO_FROM") and env_get("PHONE_TEST_TO") else
     2 if env_get("TWILIO_ACCOUNT_SID") else 0)   # keys saved before the one-server set-up: step 3 picks the clinic
status.config(text=server.ensure())   # THE Noor server: start.bat's, or the same one started here
tunnel_proc = tunnel(on_url)
tunnel_line.config(text="Starting the public address…")
if os.environ.get("HELPER_SMOKE") == "1":   # self-check: draw every step, then close
    for k in range(len(STEPS)):
        root.after(400 * (k + 1), lambda k=k: show(k))
    root.after(400 * (len(STEPS) + 2), closing)
root.mainloop()
