"""Two-step login for staff: 6-digit codes from an authenticator app (RFC 6238 TOTP: HMAC-SHA1, 30-second steps), and
one-time recovery codes for a lost phone. No extra package: the standard is a few lines of HMAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP, DIGITS = 30, 6


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, counter: int, digits: int = DIGITS) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** digits:0{digits}d}"


def match(secret: str, code: str, last_counter: int = 0, now: float | None = None, window: int = 1) -> int | None:
    """The time step the code belongs to (now ±1 step for clock drift), or None. A step at or before `last_counter`
    is refused: a code cannot be used twice."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != DIGITS:
        return None
    now_c = int((now if now is not None else time.time()) // STEP)
    for c in range(now_c - window, now_c + window + 1):
        if c > last_counter and hmac.compare_digest(code_at(secret, c), code):
            return c
    return None


def uri(secret: str, account: str, issuer: str) -> str:
    """otpauth:// link: tapping it on the phone opens the authenticator app with the key filled in."""
    label = quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&digits={DIGITS}&period={STEP}"


def recovery_codes(n: int = 8) -> list[str]:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(n)]


def hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()
