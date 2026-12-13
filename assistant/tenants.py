"""Creating a clinic on the platform (api/platform.py): its folder, settings, keys file, database and owner login; and
the one switch that takes a clinic out of demo mode.

    python -m assistant.cli new-clinic <slug> "<clinic name>" <host>
    python -m assistant.cli go-live [<slug>]

A new clinic starts in demo mode (codes on screen, for the owner's own trial) with the PDPL privacy notice on. In demo
mode no real file can come in (CSV import, staff add and chat registration are refused: Config.demo_refusal), and a
code is shown on screen only for a made-up file (patients.demo). go_live checks the clinic, turns demo mode off and
switches the made-up files off, so their invented phone numbers never receive a real code.
"""

from __future__ import annotations

import os
import re
import secrets
import string
import time
from pathlib import Path

import yaml

from .api.security import hash_password, password_problem
from .core.config import PRIVACY_NOTICE, PRIVACY_NOTICE_EN, ROOT, load_config
from .core.store import Store

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,29}$")
TENANTS = Path(os.environ.get("CLINIC_TENANTS", ROOT / "tenants"))   # one folder per clinic


def strong_password() -> str:
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(14)) + secrets.choice("!@#%&*") + secrets.choice(string.digits)
        if not password_problem(pw, "owner"):
            return pw


def create_clinic(tenants_dir: Path, slug: str, name: str, host: str, template: Path | None = None) -> str:
    """Makes tenants/<slug>/ and returns the owner's first password (shown once, stored only as a hash)."""
    if not SLUG.match(slug):
        raise ValueError("slug: 2-30 small letters, digits or -, e.g. alwaha")
    folder = tenants_dir / slug
    if folder.exists():
        raise ValueError(f"{folder} already exists")
    raw = yaml.safe_load((template or ROOT / "config" / "clinic.yaml").read_text(encoding="utf-8"))
    raw["slug"], raw["hosts"] = slug, [host.lower()]
    raw["clinic"] = {"name": name, "name_en": "", "city": "", "phone": "", "emergency": "997", "moh_line": "937", "website": "",
                     "hours": "", "insurance": "", "branches": [], "prices": [], "rules": []}
    raw["security"].update({"demo_mode": True, "demo_data": False, "frame_ancestors": [],   # trial: codes on screen, no fake patients
                            "staff_2fa_roles": ["owner", "manager", "hr", "reception"]})   # real clinic: two-step login (reception opens files: N2-9)
    raw.setdefault("channels", {}).setdefault("whatsapp", {}).update({"enabled": False, "phone_number_id": ""})
    raw.setdefault("sms", {}).update({"provider": "", "sender": ""})
    raw.setdefault("reminders", {})["quiet_hours"] = ["22:00", "08:00"]   # a real clinic: no patient message at night
    raw["privacy"] = {"notice": PRIVACY_NOTICE, "notice_en": PRIVACY_NOTICE_EN}   # PDPL: on from the first message
    (folder / "data").mkdir(parents=True)
    (folder / "clinic.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (folder / ".env").write_text("# this clinic's own keys (WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID, ...): never shared\n", encoding="utf-8")
    store = Store(folder / "data" / "clinic.db")
    pw = strong_password()
    with store.tx() as c:
        c.execute("INSERT INTO admins(username, pw_hash, role, created_at) VALUES ('owner',?,?,?)", (hash_password(pw), "owner", time.time()))
        store.audit(c, "cli", "clinic_created", None, {"slug": slug})
    return pw


GO_LIVE_STEPS = [
    "dashboard > إعدادات العيادة: the clinic's facts and doctors (the checklist there lists what is missing)",
    "codes: the WhatsApp code template (channels.whatsapp.code_template) or an SMS provider (README \"Verification codes\")",
    "two-step login for the owner (dashboard), and https_only_cookies: true behind HTTPS",
    "privacy.notice in clinic.yaml: the PDPL notice, on by default; adapt it, never empty it",
    "python -m assistant.cli go-live <slug>   <- demo mode off; ONLY THEN import patients, add them or let them register",
]


def go_live_problems(cfg) -> tuple[list[str], list[str]]:
    """(what blocks going live, what should be checked) for a loaded Config."""
    block, check = [], []
    if not cfg.privacy_notice():
        block.append("privacy.notice is empty: a real clinic must show the PDPL notice (core/config.py PRIVACY_NOTICE)")
    wa = (cfg.raw.get("channels") or {}).get("whatsapp") or {}
    if not wa.get("code_template") and not (cfg.raw.get("sms") or {}).get("provider"):
        check.append("no way to send codes (WhatsApp code_template or sms.provider): every verification becomes a staff request")
    if not cfg.security.get("staff_2fa_roles"):
        check.append("security.staff_2fa_roles is empty: real clinics use [owner, manager, hr, reception]")
    if not cfg.security.get("https_only_cookies"):
        check.append("security.https_only_cookies is false: set it true behind HTTPS")
    return block, check


def go_live(config_path: str | os.PathLike, db_path: str | os.PathLike) -> list[str]:
    """Demo mode off (security.demo_mode and demo_data false), after the checks; the made-up files are switched off
    (status inactive) so their invented phones never get a code. Raises ValueError with what blocks it; returns what
    should still be checked. The file is edited line by line, so its comments stay."""
    path = Path(config_path)
    cfg = load_config(path)
    block, check = go_live_problems(cfg)
    if block:
        raise ValueError("; ".join(block))
    text = path.read_text(encoding="utf-8")
    for key in ("demo_mode", "demo_data"):
        text = re.sub(rf"^(\s*{key}:\s*)(true|True|yes)(?![\w])", r"\g<1>false", text, flags=re.M)
    path.write_text(text, encoding="utf-8")
    if load_config(path).security["demo_mode"]:
        raise ValueError(f"could not switch demo_mode off in {path}: set it to false by hand")
    store = Store(db_path)
    with store.tx() as c:
        n = c.execute("UPDATE patients SET status='inactive' WHERE demo=1 AND status!='inactive'").rowcount
        store.audit(c, "cli", "went_live", None, {"demo_files_switched_off": n})
    return check
