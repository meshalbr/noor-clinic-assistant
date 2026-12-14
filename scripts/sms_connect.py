"""Always-on-top helper: connect an SMS provider for Noor's one-time codes and send yourself a real test SMS.
Keys go into hidden boxes and are saved in clinic-assistant\\.env (never printed). Your number is saved as the only
number that may receive SMS while the demo is on (the demo patients' made-up numbers never get one).

    .venv\\Scripts\\pythonw.exe scripts\\sms_connect.py      (or double-click connect-sms.bat)
"""

from __future__ import annotations

import re
import subprocess
import tkinter as tk
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")   # the project's own Python (uv venv)
NO_WINDOW = 0x08000000

PROVIDERS = {
    "taqnyat": ("Taqnyat (Saudi)", "https://taqnyat.sa/", [("TAQNYAT_TOKEN", "Bearer token (from your Taqnyat account)")]),
    "unifonic": ("Unifonic (Saudi)", "https://www.unifonic.com/", [("UNIFONIC_APPSID", "AppSid (from your Unifonic account)")]),
    "twilio": ("Twilio (quick test)", "https://www.twilio.com/try-twilio", [("TWILIO_ACCOUNT_SID", "Account SID"), ("TWILIO_AUTH_TOKEN", "Auth token")]),
}


def env_get(name: str) -> str:
    if not ENV.exists():
        return ""
    m = re.search(rf"^{name}=(.*)$", ENV.read_text(encoding="utf-8-sig"), re.M)
    return m.group(1).strip() if m else ""


def env_set(**values: str) -> None:
    lines = ENV.read_text(encoding="utf-8-sig").splitlines() if ENV.exists() else []
    lines = [ln for ln in lines if ln.split("=", 1)[0] not in values]
    lines += [f"{k}={v.strip()}" for k, v in values.items()]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def send_test() -> str:
    """Sends one real SMS to your test number through the same code Noor uses (assistant/channels/sms.py)."""
    code = ("import sys; sys.path.insert(0, '.');"
            "from assistant.core.config import ROOT, load_config, load_env_file; load_env_file(ROOT / '.env');"
            "from assistant.channels.sms import Sms; import os;"
            "s = Sms(load_config(None)); n = os.environ.get('SMS_TEST_NUMBERS', '').split(',')[0];"
            "print('NOTREADY' if not s.ready else ('OK' if s.send(n, 'رسالة تجربة من نور: الرسائل تعمل ✓') else 'FAIL'))")
    try:
        out = subprocess.run([PY, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=40, creationflags=NO_WINDOW,
                             env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8", "CLINIC_LOG_DIR": str(ROOT / "logs")}).stdout.strip()
    except Exception as e:
        return f"✗ Could not run the test ({type(e).__name__})"
    return {"OK": "✓ Sent! Check your phone in a few seconds.", "NOTREADY": "✗ Something is missing: provider, key or sender name.",
            "FAIL": "✗ The provider refused it: check the key and the sender name (it must be approved in your account)."}.get(
        out.splitlines()[-1] if out else "", "✗ Unexpected result: tell Claude.")


root = tk.Tk()
root.title("Noor SMS")
root.attributes("-topmost", True)
root.geometry(f"580x430+{root.winfo_screenwidth() - 610}+40")
root.configure(bg="#0b1220")
F = ("Segoe UI", 11)
title = tk.Label(root, font=("Segoe UI", 15, "bold"), fg="#5eead4", bg="#0b1220", anchor="w")
title.pack(fill="x", padx=20, pady=(16, 6))
body = tk.Label(root, font=F, fg="#e2e8f0", bg="#0b1220", justify="left", anchor="w")
body.pack(fill="x", padx=20)
frame = tk.Frame(root, bg="#0b1220")
frame.pack(fill="x", padx=20, pady=10)
status = tk.Label(root, font=("Segoe UI", 11, "bold"), fg="#fcd34d", bg="#0b1220", wraplength=540, justify="left", anchor="w")
status.pack(fill="x", padx=20)
buttons = tk.Frame(root, bg="#0b1220")
buttons.pack(side="bottom", pady=12)
state = {"provider": env_get("SMS_PROVIDER") or "taqnyat"}


def clear():
    for w in list(frame.children.values()) + list(buttons.children.values()):
        w.destroy()
    status.config(text="")


def btn(text, cmd, main=False):
    tk.Button(buttons, text=text, command=cmd, font=("Segoe UI", 13 if main else 11, "bold" if main else "normal"),
              bg="#fcd34d" if main else "#1f2a40", fg="#0b1220" if main else "white", relief="flat", padx=16).pack(side="left", padx=6)


def field(label: str, hidden: bool, value: str = "") -> tk.Entry:
    tk.Label(frame, text=label, font=F, fg="#cbd5e1", bg="#0b1220", anchor="w").pack(fill="x")
    e = tk.Entry(frame, show="•" if hidden else "", font=("Segoe UI", 12), width=50)
    e.insert(0, value)
    e.pack(fill="x", pady=(0, 6))
    return e


def step1():
    clear()
    title.config(text="1. Choose the SMS provider")
    body.config(text="Taqnyat or Unifonic: Saudi, for real clinics (the sender name needs your CR).\n"
                     "Twilio: international, quick to try today with a free trial.\nOpen its page, create an account, then NEXT.")
    var = tk.StringVar(value=state["provider"])
    for key, (name, url, _) in PROVIDERS.items():
        row = tk.Frame(frame, bg="#0b1220"); row.pack(fill="x", pady=2)
        tk.Radiobutton(row, text=name, variable=var, value=key, font=F, fg="white", bg="#0b1220", selectcolor="#1f2a40",
                       activebackground="#0b1220").pack(side="left")
        tk.Button(row, text="Open page", command=lambda u=url: webbrowser.open(u), bg="#1f2a40", fg="white", relief="flat").pack(side="right")

    def nxt():
        state["provider"] = var.get(); step2()
    btn("NEXT", nxt, True)


def step2():
    clear()
    name, _, keys = PROVIDERS[state["provider"]]
    title.config(text=f"2. Keys for {name}")
    body.config(text="Paste them from your provider account (hidden here).\n"
                     "Sender: the approved sender name (Taqnyat/Unifonic) or your Twilio phone number (+1…).")
    entries = {k: field(label, True) for k, label in keys}
    sender = field("Sender", False, env_get("SMS_SENDER"))

    def save():
        vals = {k: e.get().strip() for k, e in entries.items()}
        if any(len(v) < 6 for v in vals.values()) or not sender.get().strip():
            return status.config(text="Paste every key and the sender (Ctrl+V).")
        env_set(SMS_PROVIDER=state["provider"], SMS_SENDER=sender.get().strip(), **vals)
        for e in entries.values():
            e.delete(0, "end")
        step3()
    btn("BACK", step1); btn("SAVE", save, True)


def step3():
    clear()
    title.config(text="3. Your phone number")
    body.config(text="While the demo is on, ONLY this number can receive SMS from Noor.\n"
                     "A demo patient file with this number is created: national ID 1999999999.")
    num = field("Your mobile (05XXXXXXXX)", False, env_get("SMS_TEST_NUMBERS"))

    def save():
        d = "".join(ch for ch in num.get() if ch.isdigit())
        if not re.fullmatch(r"(05\d{8}|9665\d{8})", d):
            return status.config(text="Write a Saudi mobile like 05XXXXXXXX.")
        env_set(SMS_TEST_NUMBERS=d)
        step4()
    btn("BACK", step2); btn("SAVE", save, True)


def step4():
    clear()
    title.config(text="4. Send yourself a test SMS")
    body.config(text="Press SEND: a real SMS goes to your number through Noor's own SMS code.\n"
                     "Then tell Claude: «SMS ready», and the assistant restarts with it.")

    def go():
        status.config(text="Sending…"); root.update()
        status.config(text=send_test())
    btn("BACK", step3); btn("SEND TEST SMS", go, True); btn("CLOSE", root.destroy)


step1()
root.mainloop()
