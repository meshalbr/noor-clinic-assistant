"""Operator login: password, then the authenticator code (always required: the account is made with its key by
`python -m assistant.cli operator-init`), lockout after 5 wrong tries, an HttpOnly SameSite=Strict session cookie and a
CSRF token checked on every POST. Same building blocks as the clinic staff login (api/security.py, api/totp.py)."""

from __future__ import annotations

import json
import secrets
import time

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..api import totp
from ..api.security import check_password, hash_password, password_problem, token_hash
from ..api.staff_auth import LOCK_AFTER, LOCK_SECONDS
from ..tenants import strong_password

COOKIE, SESSION_HOURS = "op_sid", 4
LOCKED = "الحساب مقفل مؤقتًا بسبب محاولات خاطئة. حاول بعد 15 دقيقة."


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class SecondStep(BaseModel):
    ticket: str = Field(min_length=10, max_length=100)
    code: str = Field(min_length=6, max_length=12)


def init_operator(store, username: str, reset: bool = False) -> dict:
    """Creates the operator account (or replaces its password and key with reset). Returns what is printed ONCE:
    the password, the authenticator key and link, and the recovery codes. Nothing has a default."""
    with store.db() as c:
        if c.execute("SELECT 1 FROM operators WHERE username=?", (username,)).fetchone() and not reset:
            raise ValueError(f"operator {username} exists: use --reset to give it a new password and key")
    pw, secret, codes = strong_password(), totp.new_secret(), totp.recovery_codes()
    assert not password_problem(pw, username)
    with store.tx() as c:
        c.execute("INSERT INTO operators(username, pw_hash, totp_secret, recovery, created_at) VALUES (?,?,?,?,?) ON CONFLICT(username) "
                  "DO UPDATE SET pw_hash=excluded.pw_hash, totp_secret=excluded.totp_secret, totp_last=0, recovery=excluded.recovery, "
                  "failed=0, locked_until=0, active=1", (username, hash_password(pw), secret, json.dumps([totp.hash_code(x) for x in codes]), time.time()))
        c.execute("DELETE FROM op_sessions WHERE username=?", (username,))
        store.audit(c, "cli", "operator_reset" if reset else "operator_created", None, {"user": username})
    return {"password": pw, "secret": secret, "uri": totp.uri(secret, username, "Noor Operator"), "recovery": codes}


def register(app: FastAPI, store, limiter, client_key, secure: bool):
    """Adds the login routes; returns `operator(request)`, the session + CSRF check every other route uses."""

    def limit(request: Request):
        if not limiter.allow("oplogin:" + client_key(request), 10, 600):
            raise HTTPException(429, "طلبات كثيرة، انتظر شوي وحاول مرة ثانية.")

    def failed(c, a, event: str):
        n = a["failed"] + 1
        c.execute("UPDATE operators SET failed=?, locked_until=? WHERE username=?",
                  (n, time.time() + LOCK_SECONDS if n >= LOCK_AFTER else 0, a["username"]))
        store.audit(c, a["username"], event, None, {})

    @app.post("/api/operator/login")
    def login(body: Login, request: Request):
        limit(request)
        with store.db() as c:
            a = c.execute("SELECT * FROM operators WHERE username=?", (body.username,)).fetchone()
        if a and a["locked_until"] > time.time():
            raise HTTPException(429, LOCKED)
        ok = bool(a) and bool(a["active"]) and check_password(body.password, a["pw_hash"])
        if not a:
            check_password(body.password, hash_password("timing-equaliser-xx"))   # same time for unknown names
        if not ok:
            with store.tx() as c:   # committed before the error
                if a:
                    failed(c, a, "login_failed")
                else:
                    store.audit(c, body.username[:64], "login_failed", None, {})
            raise HTTPException(401, "اسم المستخدم أو كلمة المرور غير صحيحة")
        ticket = secrets.token_urlsafe(24)   # no session yet: the authenticator code is always the second step
        with store.tx() as c:
            c.execute("INSERT INTO op_tickets(ticket_hash, username, expires) VALUES (?,?,?)", (token_hash(ticket), a["username"], time.time() + 300))
        return {"need_2fa": True, "ticket": ticket}

    @app.post("/api/operator/login/2fa")
    def second_step(body: SecondStep, request: Request, response: Response):
        limit(request)
        with store.db() as c:
            t = c.execute("SELECT * FROM op_tickets WHERE ticket_hash=? AND expires>?", (token_hash(body.ticket), time.time())).fetchone()
            a = c.execute("SELECT * FROM operators WHERE username=?", (t["username"],)).fetchone() if t else None
        if not t or not a or not a["active"] or t["attempts"] >= 5:
            raise HTTPException(401, "انتهت مهلة الدخول. ابدأ من جديد.")
        if a["locked_until"] > time.time():
            raise HTTPException(429, LOCKED)
        step = totp.match(a["totp_secret"], body.code, a["totp_last"])
        rec = json.loads(a["recovery"] or "[]")
        used_recovery = step is None and totp.hash_code(body.code) in rec
        if step is None and not used_recovery:
            with store.tx() as c:
                c.execute("UPDATE op_tickets SET attempts=attempts+1 WHERE ticket_hash=?", (token_hash(body.ticket),))
                failed(c, a, "login_2fa_failed")
            raise HTTPException(401, "الرمز غير صحيح")
        tok, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with store.tx() as c:
            c.execute("DELETE FROM op_tickets WHERE ticket_hash=?", (token_hash(body.ticket),))
            if used_recovery:
                rec.remove(totp.hash_code(body.code))
                c.execute("UPDATE operators SET recovery=? WHERE username=?", (json.dumps(rec), a["username"]))
            else:
                c.execute("UPDATE operators SET totp_last=? WHERE username=?", (step, a["username"]))
            c.execute("UPDATE operators SET failed=0, locked_until=0 WHERE username=?", (a["username"],))
            c.execute("INSERT INTO op_sessions VALUES (?,?,?,?,?)", (token_hash(tok), a["username"], csrf, time.time(), time.time() + SESSION_HOURS * 3600))
            store.audit(c, a["username"], "login_recovery_code" if used_recovery else "login", None, {})
        response.set_cookie(COOKIE, tok, max_age=SESSION_HOURS * 3600, httponly=True, samesite="strict", secure=secure, path="/")
        return {"username": a["username"], "csrf": csrf}

    def operator(request: Request) -> dict:
        tok = request.cookies.get(COOKIE)
        with store.db() as c:
            s = c.execute("SELECT s.* FROM op_sessions s JOIN operators o ON o.username=s.username WHERE s.token_hash=? AND s.expires>? "
                          "AND o.active=1", (token_hash(tok or ""), time.time())).fetchone()
        if not tok or not s:
            raise HTTPException(401, "سجل دخول")
        if request.method != "GET" and not secrets.compare_digest(request.headers.get("x-csrf-token", ""), s["csrf"]):
            raise HTTPException(403, "csrf")
        return {"username": s["username"], "csrf": s["csrf"]}

    @app.post("/api/operator/logout")
    def logout(request: Request, response: Response):
        user = operator(request)
        with store.tx() as c:
            c.execute("DELETE FROM op_sessions WHERE token_hash=?", (token_hash(request.cookies.get(COOKIE, "")),))
            store.audit(c, user["username"], "logout", None, {})
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/operator/me")
    def me(request: Request):
        return operator(request)

    return operator
