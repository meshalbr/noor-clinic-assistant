"""Command line: create staff accounts, purge old conversations.

    python -m assistant.cli add-user <username> <owner|manager|hr|reception> [<slug>]   (asks for the password, hidden)
    python -m assistant.cli purge [<slug>]
    python -m assistant.cli restore <backup.db.enc> <new.db>             (decrypts a daily backup)
    python -m assistant.cli new-clinic <slug> "<clinic name>" <host>   (a new clinic on the platform, prints its owner password once)
    python -m assistant.cli import-patients <file.csv> [<slug>]         (patient files from the clinic's old system)
    python -m assistant.cli go-live [<slug>]                            (demo mode off, after the checks; README "Going live")
No <slug>: the single clinic (config/clinic.yaml, data/clinic.db). With one: tenants/<slug>/ (REVIEW-2 N2-4).
    python -m assistant.cli operator-init <username> [--reset]          (the operator dashboard's account: password + key, shown once)
"""

from __future__ import annotations

import getpass
import os
import sys
import time

from .core.config import ROOT, load_config
from .api.security import hash_password, password_problem
from .core.store import Store


def clinic_paths(slug: str | None):
    """(settings file, database) of a clinic folder tenants/<slug>/, or of the single clinic when no slug is given."""
    if slug:
        from .tenants import TENANTS
        if not (TENANTS / slug / "clinic.yaml").exists():
            raise SystemExit(f"no clinic {slug} in {TENANTS}")
        return TENANTS / slug / "clinic.yaml", TENANTS / slug / "data" / "clinic.db"
    return (os.environ.get("CLINIC_CONFIG", ROOT / "config" / "clinic.yaml"),
            os.environ.get("CLINIC_DB", ROOT / "data" / "clinic.db"))


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "new-clinic":
        from .tenants import GO_LIVE_STEPS, TENANTS, create_clinic
        pw = create_clinic(TENANTS, argv[1], argv[2], argv[3])
        print(f"clinic {argv[1]} created in tenants/{argv[1]}  (address: {argv[3]}, or {argv[1]}.localhost on this laptop)")
        print(f"owner login: owner / {pw}   <- shown ONCE: give it to the clinic owner; they can change it")
        print("\nIt starts in DEMO MODE: codes show on screen, so no real patient may use it yet. Before real patients:")
        print("\n".join(f"  {i}. {step}" for i, step in enumerate(GO_LIVE_STEPS, 1)).replace("<slug>", argv[1]))
        return 0
    if argv[:1] == ["go-live"] and len(argv) <= 2:
        from .tenants import go_live
        path, db = clinic_paths(argv[1] if len(argv) == 2 else None)
        try:
            warnings = go_live(path, db)
        except ValueError as e:
            print(f"NOT live: {e}")
            return 2
        print("demo mode is OFF: codes now go only to the phone on each file. Restart the server.")
        for w in warnings:
            print(f"  check: {w}")
        return 0
    if argv[:1] == ["operator-init"] and len(argv) in (2, 3) and argv[2:] in ([], ["--reset"]):
        from .operator.auth import init_operator
        from .operator.store import OpStore, operator_db_path
        try:
            s = init_operator(OpStore(operator_db_path()), argv[1], reset=argv[2:] == ["--reset"])
        except ValueError as e:
            print(e)
            return 2
        print(f"operator {argv[1]} saved in {operator_db_path()}. Shown ONCE, keep it in a password manager:")
        print(f"  password:          {s['password']}")
        print(f"  authenticator key: {s['secret']}   (app: add account > enter a setup key; required at every login)")
        print(f"  or open this link on the phone: {s['uri']}")
        print("  recovery codes (each works once if the phone is lost): " + "  ".join(s["recovery"]))
        print(f"Dashboard: http://{os.environ.get('OPERATOR_HOST', 'operator.localhost')}:8790/ (README \"Operator dashboard\")")
        return 0
    if len(argv) == 3 and argv[0] == "restore":
        from .core.config import load_env_file
        from .ops import restore
        load_env_file(ROOT / ".env")
        if not os.environ.get("BACKUP_KEY"):
            print("BACKUP_KEY missing in .env: the backups cannot be opened without it")
            return 2
        restore(argv[1], argv[2], os.environ["BACKUP_KEY"].encode())
        print(f"restored to {argv[2]} (check it, then replace the clinic's data/clinic.db while the server is stopped)")
        return 0
    with_slug = {"add-user": 4, "import-patients": 3, "purge": 2}   # the command's length with a clinic slug at the end
    argv, slug = (argv[:-1], argv[-1]) if argv and with_slug.get(argv[0]) == len(argv) else (argv, None)
    path, db = clinic_paths(slug)
    cfg = load_config(path)
    store = Store(db)
    if len(argv) == 3 and argv[0] == "add-user":
        username, role = argv[1], argv[2]
        if role not in ("owner", "manager", "hr", "reception"):
            print("role must be owner, manager, hr or reception")
            return 2
        pw = os.environ.get("NEW_USER_PASSWORD") or getpass.getpass("Password (12+ characters): ")
        problem = password_problem(pw, username)
        if problem:
            print(problem)
            return 2
        with store.tx() as c:
            c.execute("INSERT INTO admins(username, pw_hash, role, created_at) VALUES (?,?,?,?) ON CONFLICT(username) "
                      "DO UPDATE SET pw_hash=excluded.pw_hash, role=excluded.role, active=1, failed=0, locked_until=0",
                      (username, hash_password(pw), role, time.time()))
            store.audit(c, "cli", "user_added", None, {"user": username, "role": role})
        print(f"user {username} ({role}) saved")
        return 0
    if len(argv) == 2 and argv[0] == "import-patients":
        from .clinic_tools.patients import import_csv
        if cfg.demo_refusal():   # demo mode shows codes on screen: never with real files (README "Going live")
            print(cfg.demo_refusal())
            return 2
        data = open(argv[1], "rb").read()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1256", errors="replace")   # Arabic Excel saves CSV in Windows-1256
        report = import_csv(store, text, "cli")
        print(f"added {report['created']} patients")
        for e in report["errors"]:
            print(f"  line {e['line']}: {e['error']}")
        for w in report["warnings"]:
            print(f"  line {w['line']} (added): {w['warning']}")
        return 0 if not report["errors"] else 1
    if argv == ["purge"]:
        print("deleted", store.purge_old(cfg.limits["keep_conversations_days"]), "conversations")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
