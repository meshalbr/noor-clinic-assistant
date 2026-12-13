"""Web security pieces: password hashing, staff sessions, rate limits, security headers.

Lessons applied: McDonald's hiring bot was opened with the password 123456 on an admin account, and records
were reachable by counting ids. Here: no default account exists, passwords need 12+ characters and are stored
as scrypt hashes, logins lock after 5 failures, every id is random, and staff sessions are HttpOnly cookies with
a CSRF token on every change.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

SCRYPT = dict(n=2**14, r=8, p=1, dklen=32)
COMMON = {"123456789012", "password1234", "qwertyuiop12", "admin1234567", "123456123456", "passwordpassword"}


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, **SCRYPT)
    return f"scrypt${salt.hex()}${dk.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, salt, dk = stored.split("$")
    except ValueError:
        return False
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), **SCRYPT)
    return hmac.compare_digest(got.hex(), dk)


def password_problem(pw: str, username: str) -> str | None:
    if len(pw) < 12:
        return "كلمة المرور لازم تكون 12 حرف أو أكثر."
    if pw.lower() in COMMON or username.lower() in pw.lower() or len(set(pw)) < 6:
        return "كلمة المرور سهلة التخمين."
    return None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ip_hash(ip: str, salt: str) -> str:
    """IPs are kept only as salted hashes (enough to rate-limit, not enough to identify)."""
    return hashlib.sha256((salt + (ip or "")).encode()).hexdigest()[:16]


class RateLimiter:
    """Sliding-window counters in memory (one server process)."""

    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: str, limit: int, window: float) -> bool:
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self.hits) > 50000:  # keep memory bounded under attack
                for k in list(self.hits)[:10000]:
                    self.hits.pop(k, None)
            return True


def security_headers(frame_ancestors: list[str], https: bool) -> dict:
    fa = " ".join(frame_ancestors) if frame_ancestors else "'none'"
    h = {
        "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                    f"connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
                                    f"form-action 'self'; frame-ancestors {fa}"),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cache-Control": "no-store",
    }
    if not frame_ancestors:
        h["X-Frame-Options"] = "DENY"
    if https:
        h["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return h
