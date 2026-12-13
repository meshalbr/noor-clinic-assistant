"""Staff login and accounts: password and two-step login (TOTP, recovery codes), the session cookie (HttpOnly,
SameSite=Strict) with its CSRF token, the roles' permissions (PERMS) and the users list. Every other staff route takes
`staff` (the session check) and `need` (the permission check) from app.state.staff_auth, set here.
"""

import json
import secrets
import time

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..knowledge.library import LABEL_AR, LABELS, ROLE_AR
from . import totp
from .security import check_password, hash_password, password_problem, token_hash

# while a role that must use two-step login has not set it up, only these work (plus GET of /api/staff/me)
SETUP_PATHS = {"/api/staff/me", "/api/staff/2fa/start", "/api/staff/2fa/confirm", "/api/staff/logout"}

# What each staff role may do. Customers have none of these.
PERMS = {
    "owner": {"overview", "reports", "conversations", "handoffs", "appointments", "settings", "documents", "upload", "users", "audit", "assistant",
              "desk", "inbox", "patients", "calendar"},
    "manager": {"overview", "reports", "conversations", "handoffs", "appointments", "settings", "documents", "upload", "assistant",
                "desk", "inbox", "patients", "calendar"},
    "hr": {"documents", "upload", "assistant"},
    "reception": {"overview", "handoffs", "appointments", "assistant", "desk", "inbox", "patients"},
}
# Which access labels each role may give to an uploaded file.
UPLOAD_LABELS = {"owner": set(LABELS), "manager": {"public", "staff", "management"}, "hr": {"staff", "hr"}}
SESSION_HOURS = 8
LOCK_AFTER, LOCK_SECONDS = 5, 900


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class SecondStep(BaseModel):
    ticket: str = Field(min_length=10, max_length=100)
    code: str = Field(min_length=6, max_length=12)


class Code(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class NewUser(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=1, max_length=200)
    role: str


def register(app: FastAPI, d) -> None:
    cfg, store = d.cfg, d.store

    two_step_roles = set(cfg.security.get("staff_2fa_roles") or [])

    # ------------------------------------------------------------------------------------------ session + permission
    def staff(request: Request) -> dict:
        tok = request.cookies.get("sid")
        if not tok:
            raise HTTPException(401, "سجل دخول")
        with store.db() as c:
            s = c.execute("SELECT s.*, a.role, a.active, a.totp_secret FROM admin_sessions s JOIN admins a ON a.username=s.username "
                          "WHERE s.token_hash=? AND s.expires>?", (token_hash(tok), time.time())).fetchone()
        if not s or not s["active"]:
            raise HTTPException(401, "انتهت الجلسة")
        if request.method != "GET" and not secrets.compare_digest(request.headers.get("x-csrf-token", ""), s["csrf"]):
            raise HTTPException(403, "csrf")
        needs_setup = s["role"] in two_step_roles and not s["totp_secret"]
        if needs_setup and request.url.path not in SETUP_PATHS:
            raise HTTPException(403, "enroll_2fa")   # this role must turn on two-step login before anything else
        return {"username": s["username"], "role": s["role"], "csrf": s["csrf"], "needs_2fa_setup": needs_setup}

    def need(user: dict, perm: str):
        if perm not in PERMS.get(user["role"], set()):
            raise HTTPException(403, "ما عندك صلاحية لهذا")

    # ------------------------------------------------------------------------------------------ login / logout
    @app.post("/api/staff/login")
    def login(body: Login, request: Request, response: Response):
        d.limit("login:" + d.client(request), 10, 600)
        with store.db() as c:
            a = c.execute("SELECT * FROM admins WHERE username=?", (body.username,)).fetchone()
        if a and a["locked_until"] > time.time():
            raise HTTPException(429, "الحساب مقفل مؤقتًا بسبب محاولات خاطئة. حاول بعد 15 دقيقة.")
        ok = bool(a) and bool(a["active"]) and check_password(body.password, a["pw_hash"])
        if not a:
            check_password(body.password, hash_password("timing-equaliser-xx"))  # same time for unknown users
        if not ok:
            with store.tx() as c:   # committed BEFORE the error is raised (raising inside would roll it back)
                if a:
                    failed = a["failed"] + 1
                    c.execute("UPDATE admins SET failed=?, locked_until=? WHERE username=?",
                              (failed, time.time() + LOCK_SECONDS if failed >= LOCK_AFTER else 0, a["username"]))
                store.audit(c, body.username[:64], "login_failed", None, {})
            raise HTTPException(401, "اسم المستخدم أو كلمة المرور غير صحيحة")
        if a["totp_secret"]:
            # step 2 still to do: no session yet, only a 5-minute ticket for /api/staff/login/2fa
            ticket = secrets.token_urlsafe(24)
            with store.tx() as c:
                c.execute("INSERT INTO login_tickets(ticket_hash, username, expires) VALUES (?,?,?)",
                          (token_hash(ticket), a["username"], time.time() + 300))
            return {"need_2fa": True, "ticket": ticket}
        return new_session(a, response, "login")

    def new_session(a, response: Response, event: str) -> dict:
        tok, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with store.tx() as c:
            c.execute("UPDATE admins SET failed=0, locked_until=0 WHERE username=?", (a["username"],))
            c.execute("INSERT INTO admin_sessions VALUES (?,?,?,?,?)",
                      (token_hash(tok), a["username"], csrf, time.time(), time.time() + SESSION_HOURS * 3600))
            store.audit(c, a["username"], event, None, {})
        response.set_cookie("sid", tok, max_age=SESSION_HOURS * 3600, httponly=True, samesite="strict",
                            secure=cfg.security["https_only_cookies"], path="/")
        return {"username": a["username"], "role": a["role"], "csrf": csrf}

    @app.post("/api/staff/login/2fa")
    def login_second_step(body: SecondStep, request: Request, response: Response):
        d.limit("login:" + d.client(request), 10, 600)
        with store.db() as c:
            t = c.execute("SELECT * FROM login_tickets WHERE ticket_hash=? AND expires>?", (token_hash(body.ticket), time.time())).fetchone()
            a = c.execute("SELECT * FROM admins WHERE username=?", (t["username"],)).fetchone() if t else None
        if not t or not a or not a["active"] or t["attempts"] >= 5:
            raise HTTPException(401, "انتهت مهلة الدخول. ابدأ من جديد.")
        if a["locked_until"] > time.time():
            raise HTTPException(429, "الحساب مقفل مؤقتًا بسبب محاولات خاطئة. حاول بعد 15 دقيقة.")
        step = totp.match(a["totp_secret"], body.code, a["totp_last"])
        rec = json.loads(a["recovery"] or "[]")
        used_recovery = step is None and totp.hash_code(body.code) in rec
        if step is None and not used_recovery:
            with store.tx() as c:   # committed before the error (a raise inside would roll it back)
                c.execute("UPDATE login_tickets SET attempts=attempts+1 WHERE ticket_hash=?", (token_hash(body.ticket),))
                failed = a["failed"] + 1
                c.execute("UPDATE admins SET failed=?, locked_until=? WHERE username=?",
                          (failed, time.time() + LOCK_SECONDS if failed >= LOCK_AFTER else 0, a["username"]))
                store.audit(c, a["username"], "login_2fa_failed", None, {})
            raise HTTPException(401, "الرمز غير صحيح")
        with store.tx() as c:
            c.execute("DELETE FROM login_tickets WHERE ticket_hash=?", (token_hash(body.ticket),))
            if used_recovery:   # a recovery code works once
                rec.remove(totp.hash_code(body.code))
                c.execute("UPDATE admins SET recovery=? WHERE username=?", (json.dumps(rec), a["username"]))
            else:
                c.execute("UPDATE admins SET totp_last=? WHERE username=?", (step, a["username"]))
        return new_session(a, response, "login_recovery_code" if used_recovery else "login_2fa")

    @app.post("/api/staff/logout")
    def logout(request: Request, response: Response, user=Depends(staff)):
        with store.db() as c:
            c.execute("DELETE FROM admin_sessions WHERE token_hash=?", (token_hash(request.cookies.get("sid", "")),))
        response.delete_cookie("sid", path="/")
        return {"ok": True}

    @app.get("/api/staff/me")
    def me(user=Depends(staff)):
        return {**user, "role_ar": ROLE_AR.get(user["role"], user["role"]), "perms": sorted(PERMS.get(user["role"], set())),
                "upload_labels": sorted(UPLOAD_LABELS.get(user["role"], set())), "labels_ar": LABEL_AR}

    _accounts(app, cfg, store, staff, need)
    # other route groups (api/staff.py, clinic_settings.py, reception.py ...) use the same login, CSRF and role checks
    app.state.staff_auth = (staff, need)


def _accounts(app: FastAPI, cfg, store, staff, need) -> None:
    """Two-step login setup and the users list (permission "users" to add, disable or reset someone)."""
    @app.post("/api/staff/2fa/start")
    def two_step_start(user=Depends(staff)):
        secret = totp.new_secret()
        with store.db() as c:
            c.execute("UPDATE admins SET totp_pending=? WHERE username=?", (secret, user["username"]))
        return {"secret": secret, "uri": totp.uri(secret, user["username"], cfg.clinic["name"] or "Noor")}

    @app.post("/api/staff/2fa/confirm")
    def two_step_confirm(body: Code, user=Depends(staff)):
        with store.db() as c:
            pending = c.execute("SELECT totp_pending FROM admins WHERE username=?", (user["username"],)).fetchone()["totp_pending"]
        step = totp.match(pending, body.code) if pending else None
        if step is None:
            raise HTTPException(400, "الرمز غير صحيح. تأكد أن وقت الجوال مضبوط وجرّب الرمز الجديد.")
        codes = totp.recovery_codes()
        with store.tx() as c:
            c.execute("UPDATE admins SET totp_secret=?, totp_pending=NULL, totp_last=?, recovery=? WHERE username=?",
                      (pending, step, json.dumps([totp.hash_code(x) for x in codes]), user["username"]))
            store.audit(c, user["username"], "2fa_enabled", None, {})
        return {"ok": True, "recovery": codes}   # shown once; stored only as hashes

    @app.post("/api/staff/users/{username}/reset-2fa")
    def two_step_reset(username: str, user=Depends(staff)):
        need(user, "users")
        with store.tx() as c:
            n = c.execute("UPDATE admins SET totp_secret=NULL, totp_pending=NULL, totp_last=0, recovery=NULL WHERE username=?", (username,)).rowcount
            c.execute("DELETE FROM admin_sessions WHERE username=?", (username,))
            store.audit(c, user["username"], "2fa_reset", None, {"user": username})
        if not n:
            raise HTTPException(404, "المستخدم غير موجود")
        return {"ok": True}

    # ------------------------------------------------------------------------------------------ users
    @app.get("/api/staff/users")
    def users(user=Depends(staff)):
        need(user, "users")
        with store.db() as c:
            return [dict(r) | {"role_ar": ROLE_AR.get(r["role"], r["role"])} for r in
                    c.execute("SELECT username, role, active, created_at, totp_secret IS NOT NULL AS two_step FROM admins ORDER BY created_at")]

    @app.post("/api/staff/users")
    def add_user(body: NewUser, user=Depends(staff)):
        need(user, "users")
        if body.role not in PERMS:
            raise HTTPException(400, "دور غير معروف")
        problem = password_problem(body.password, body.username)
        if problem:
            raise HTTPException(400, problem)
        with store.db() as c:
            if c.execute("SELECT 1 FROM admins WHERE username=?", (body.username,)).fetchone():
                raise HTTPException(400, "الاسم مستخدم")
            c.execute("INSERT INTO admins(username, pw_hash, role, created_at) VALUES (?,?,?,?)",
                      (body.username, hash_password(body.password), body.role, time.time()))
            store.audit(c, user["username"], "user_added", None, {"user": body.username, "role": body.role})
        return {"ok": True}

    @app.post("/api/staff/users/{username}/disable")
    def disable_user(username: str, user=Depends(staff)):
        need(user, "users")
        if username == user["username"]:
            raise HTTPException(400, "ما تقدر توقف حسابك")
        with store.tx() as c:
            c.execute("UPDATE admins SET active=0 WHERE username=?", (username,))
            c.execute("DELETE FROM admin_sessions WHERE username=?", (username,))   # logged out everywhere at once
            store.audit(c, user["username"], "user_disabled", None, {"user": username})
        return {"ok": True}
