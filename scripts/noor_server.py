"""The ONE Noor server the helper windows use (REVIEW-2 N1-4, README "Going live").

There is a single server process: the platform server of start.bat (assistant.api.platform on 127.0.0.1:8790), with
every clinic, the chat, the dashboard and the webhooks. The helpers (whatsapp_connect.py, phone_connect.py) never start
a second copy any more (a second copy kept old prices and facts after a dashboard edit and served only the demo clinic):
  - Server.ensure()   uses the server that is already running, or starts that same server hidden
  - Server.restart()  after new keys are saved (keys are read when the server starts): restarts the server this
                      window started; one started by start.bat is closed by you, then this window starts it again
  - tunnel()          a Cloudflare quick tunnel to that server. Its address is no clinic's, so the platform serves only
                      the webhooks there (api/platform.py), routed to the right clinic
  - clinics()         the clinics on this laptop and the .env each one reads its own number from
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"            # the server's shared keys (app secret, verify token, model keys)
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")   # the project's own Python (uv venv)
PORT = 8790                    # start.bat's port
LOG = ROOT / "logs" / "assistant.log"
NO_WINDOW = 0x08000000         # CREATE_NO_WINDOW: no black console windows


# ----------------------------------------------------------------------------------------------- .env files
def env_get(name: str, path: Path = ENV) -> str:
    if not path.exists():
        return ""
    m = re.search(rf"^{name}=(.*)$", path.read_text(encoding="utf-8-sig"), re.M)
    return m.group(1).strip() if m else ""


def env_set(path: Path = ENV, **values: str) -> None:
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    lines = [ln for ln in lines if ln.split("=", 1)[0] not in values]
    lines += [f"{k}={v.strip()}" for k, v in values.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clinics() -> list[tuple[str, str, Path]]:
    """(label, slug, its .env): the demo clinic (config/clinic.yaml, the shared .env) and every tenants/<slug>/ folder.
    A clinic folder reads its WhatsApp number and phone switch from its OWN .env only (Config.own_secret)."""
    out = [("Demo clinic (config/clinic.yaml)", "default", ENV)]
    tenants = Path(os.environ.get("CLINIC_TENANTS", ROOT / "tenants"))
    for folder in sorted(tenants.glob("*")) if tenants.exists() else []:
        if (folder / "clinic.yaml").exists():
            out.append((f"{folder.name} (tenants/{folder.name})", folder.name, folder / ".env"))
    return out


# ----------------------------------------------------------------------------------------------- the server
def running() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


class Server:
    def __init__(self):
        self.proc = None

    @property
    def owned(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def ensure(self) -> str:
        if running():
            return "Using the Noor server that is already running (start.bat)."
        self.start()
        return "Started the Noor server (the same one as start.bat)."

    def start(self) -> None:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        for k in ("CLINIC_ROUTES", "CLINIC_LOG_DIR"):   # the full platform, logging to logs/ like start.bat
            env.pop(k, None)
        self.proc = subprocess.Popen([PY, "-m", "uvicorn", "assistant.api.platform:app", "--host", "127.0.0.1", "--port", str(PORT)],
                                     cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)

    def stop(self) -> None:
        if self.owned:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def restart(self, root, say, done=None) -> None:
        """Keys are read when the server starts. `root`: the Tk window (polls without blocking); `say`: shows a line;
        `done`: called once the server runs with the new keys."""
        if self.owned:
            self.stop()
            self.start()
            say("✓ Noor restarted with the new keys.")
        elif running():
            say("Keys saved ✓ Now close the black Noor window (start.bat): this window starts Noor again with them…")
            root.after(1500, lambda: self.restart(root, say, done))
            return
        else:
            self.start()
            say("✓ Noor started with the new keys. Closing this window stops it: run start.bat again for daily use.")
        if done:
            done()


def tunnel(on_url):
    """A Cloudflare quick tunnel to the one server. Returns the process (or None without cloudflared); on_url(url) is
    called with the public address once it is known ("" if cloudflared is missing)."""
    exe = shutil.which("cloudflared")
    if not exe:
        on_url("")
        return None
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, creationflags=NO_WINDOW)

    def read():
        seen = False
        for line in proc.stderr:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and not seen:
                seen = True
                on_url(m.group(0))
    threading.Thread(target=read, daemon=True).start()
    return proc
